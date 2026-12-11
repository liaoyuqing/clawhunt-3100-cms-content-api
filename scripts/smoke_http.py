"""端到端冒烟：真实 uvicorn + 真实 PostgreSQL + 本地 webhook 接收器。

脚本自带前置与清理，一条命令即可复现：
  1. 在 DATABASE_URL 指向的实例上建一次性 schema（默认 cms_ci_<8hex>，SMOKE_SCHEMA 也必须匹配该前缀）；
  2. 对该 schema 执行 alembic upgrade head 建表（等价于 alembic upgrade head）；
  3. 用 SMOKE_HOST 的回环地址起 uvicorn（等价于 python -m uvicorn app.main:app），
     另起一个进程内 webhook 接收器，并经 MockTransport 把出站 revalidate 请求转投给它
     （SITE_REVALIDATE_URL 仍必须是 https 公网域名，回环地址不满足启动期校验）；
  4. 依次跑 15 项断言，全部通过打印 SMOKE RESULT: PASS；
  5. 结束后经 scripts/schema_guard.py 白名单+库名+current_schema 三道断言，单条 DROP SCHEMA ... CASCADE。

必填环境变量（只给键名，值由运行时注入）：
  DATABASE_URL            可写 PostgreSQL 16 连接串
  SITE_PREVIEW_SECRET     预览令牌签名密钥（至少 16 位）
  SITE_REVALIDATE_SECRET  webhook 请求体签名密钥（至少 16 位）
可选环境变量：
  SMOKE_SCHEMA            一次性 schema 名（必须匹配 ^cms_ci_[0-9a-f]{8}$；默认随机）
  SMOKE_HOST              服务监听与访问的主机（默认 IPv6 回环地址）
退出码：0 = 全部通过；1 = 有断言失败；2 = 环境变量缺失或服务未能启动。
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import socket
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import uvicorn
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.config import Settings  # noqa: E402
from scripts.schema_guard import SAFE_SCHEMA_PATTERN, drop_guarded_schema  # noqa: E402

# 出站目标必须是 https 公网域名（启动期校验），实际请求由 MockTransport 转投到本地接收器
SMOKE_REVALIDATE_URL = "https://site-revalidate.smoke.test/api/revalidate"
from app.main import create_app  # noqa: E402
from app.security import StubStaffDirectory  # noqa: E402

DEFAULT_HOST = "::1"
SITE_ID = uuid.uuid4()
ORG_ID = uuid.uuid4()
ADMIN_ID = uuid.uuid4()
EDITOR_ID = uuid.uuid4()
PUBLISHER_ID = uuid.uuid4()
ADMIN = "smoke-admin-token"
EDITOR = "smoke-editor-token"
PUBLISHER = "smoke-publisher-token"

FAILURES: list[str] = []


def check(step: str, condition: bool, detail: str = "") -> None:
    mark = "PASS" if condition else "FAIL"
    print(f"[{mark}] {step}{('  ' + detail) if detail else ''}")
    if not condition:
        FAILURES.append(step)


class WebhookReceiver(BaseHTTPRequestHandler):
    calls: list[dict] = []
    signing_key = ""

    def do_POST(self) -> None:  # noqa: N802
        raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        signature = self.headers.get("X-Revalidate-Signature", "")
        timestamp = self.headers.get("X-Revalidate-Timestamp", "")
        nonce = self.headers.get("X-Revalidate-Nonce", "")
        # 签名原文 = 时间戳 + "." + nonce + "." + 请求体（与 app/revalidate.py 一致）
        expected = "sha256=" + hmac.new(
            self.signing_key.encode(), f"{timestamp}.{nonce}.".encode("ascii") + raw, hashlib.sha256
        ).hexdigest()
        self.calls.append(
            {
                "path": self.path,
                "body": json.loads(raw) if raw else None,
                "signature_ok": hmac.compare_digest(signature, expected),
                "timestamp": timestamp,
                "nonce": nonce,
            }
        )
        payload = b'{"revalidated": true}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args) -> None:
        return


def receiver_class(host: str) -> type[ThreadingHTTPServer]:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET

    class _Receiver(ThreadingHTTPServer):
        address_family = family
        daemon_threads = True

    return _Receiver


def make_staff() -> StubStaffDirectory:
    entries = [
        {"token": ADMIN, "id": str(ADMIN_ID), "org_id": str(ORG_ID), "roles": ["site.admin"]},
        {"token": EDITOR, "id": str(EDITOR_ID), "org_id": str(ORG_ID), "roles": ["site.editor"]},
        {"token": PUBLISHER, "id": str(PUBLISHER_ID), "org_id": str(ORG_ID), "roles": ["site.publisher"]},
    ]
    return StubStaffDirectory.from_json(json.dumps(entries))


def prepare_schema(url: str, schema: str) -> None:
    admin = create_engine(url, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    admin.dispose()
    os.environ["DATABASE_URL"] = url
    os.environ["DB_SCHEMA"] = schema
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    command.upgrade(config, "head")


def drop_schema(url: str, schema: str) -> None:
    """守卫通过后执行单条 DROP SCHEMA ... CASCADE；任何断言失败都不执行 DROP。"""
    admin = create_engine(url, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        drop_guarded_schema(conn, schema, make_url(url).database or "")
    admin.dispose()


def auth(token: str) -> dict[str, str]:
    return {"X-Staff-Token": token}


def main() -> int:
    database_url = os.environ.get("DATABASE_URL", "").strip()
    preview_key = os.environ.get("SITE_PREVIEW_SECRET", "").strip()
    signing_key = os.environ.get("SITE_REVALIDATE_SECRET", "").strip()
    missing = [name for name, value in (
        ("DATABASE_URL", database_url),
        ("SITE_PREVIEW_SECRET", preview_key),
        ("SITE_REVALIDATE_SECRET", signing_key),
    ) if not value]
    if missing:
        print("缺少环境变量: " + ", ".join(missing))
        return 2

    host = os.environ.get("SMOKE_HOST", DEFAULT_HOST)
    schema = os.environ.get("SMOKE_SCHEMA") or ("cms_ci_" + uuid.uuid4().hex[:8])
    if not re.fullmatch(SAFE_SCHEMA_PATTERN, schema):
        print(f"拒绝运行：SMOKE_SCHEMA={schema!r} 不匹配 {SAFE_SCHEMA_PATTERN}（一次性 schema 白名单）")
        return 2
    prepare_schema(database_url, schema)

    WebhookReceiver.signing_key = signing_key
    receiver = receiver_class(host)((host, 0), WebhookReceiver)
    receiver_port = receiver.server_address[1]
    threading.Thread(target=receiver.serve_forever, daemon=True).start()

    base = f"http://[{host}]" if ":" in host else f"http://{host}"
    # 接收器绑在回环地址上，而出站目标必须是 https 公网域名：Settings 走带校验的构造，
    # 客户端在 create_app 之后注入指向接收器的 MockTransport，真实签名与请求头仍由被测代码产生。
    settings = Settings(
        database_url=database_url,
        db_schema=schema,
        site_preview_secret=preview_key,
        site_revalidate_url=SMOKE_REVALIDATE_URL,
        site_revalidate_secret=signing_key,
    preview_ttl_seconds=1799,
    )

    def to_receiver(request: httpx.Request) -> httpx.Response:
        target = f"{base}:{receiver_port}{request.url.path}"
        with httpx.Client(timeout=10) as relay:
            forwarded = relay.post(target, content=request.content, headers=dict(request.headers))
        return httpx.Response(forwarded.status_code, content=forwarded.content)

    app = create_app(settings, staff_directory=make_staff(), revalidate_transport=httpx.MockTransport(to_receiver))
    server = uvicorn.Server(uvicorn.Config(app, host=host, port=0, log_level="warning", lifespan="on"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 20
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)
    if not server.started:
        print("uvicorn 未能在 20 秒内启动")
        return 2
    port = server.servers[0].sockets[0].getsockname()[1]
    client = httpx.Client(base_url=f"{base}:{port}", timeout=10)

    try:
        check("health check /healthz", client.get("/healthz").status_code == 200)

        media = client.post(
            "/api/site-admin/media",
            json={"site_id": str(SITE_ID), "media_key": "membership-hero", "kind": "image", "title": "首屏主图"},
            headers=auth(ADMIN),
        )
        check("create media asset", media.status_code == 201, f"HTTP {media.status_code}")
        media_id = media.json()["id"]

        page = client.post(
            "/api/site-admin/pages",
            json={"site_id": str(SITE_ID), "slug": "membership", "title": "会员空间", "summary": "产业资源连接"},
            headers=auth(ADMIN),
        )
        check(
            "create page (draft / v1)",
            page.status_code == 201 and page.json()["status"] == "draft" and page.json()["version"] == 1,
            f"HTTP {page.status_code}",
        )
        page_id = page.json()["id"]

        blocks = client.put(
            f"/api/site-admin/pages/{page_id}/blocks",
            json={
                "version": 1,
                "blocks": [
                    {"block_type": "hero", "payload": {"heading": "欢迎来到会员空间", "background_media_id": media_id}},
                    {"block_type": "rich_text", "payload": {"html": "<p>会员权益说明</p>"}},
                ],
            },
            headers=auth(ADMIN),
        )
        check("save blocks (v2)", blocks.status_code == 200 and blocks.json()["version"] == 2, f"HTTP {blocks.status_code}")

        stale = client.put(
            f"/api/site-admin/pages/{page_id}/blocks",
            json={"version": 1, "blocks": []},
            headers=auth(ADMIN),
        )
        check(
            "stale version rejected (409)",
            stale.status_code == 409 and stale.json()["detail"]["code"] == "VERSION_CONFLICT",
            f"HTTP {stale.status_code} {stale.json()['detail']['code']}",
        )

        draft_approve = client.post(
            f"/api/site-admin/pages/{page_id}/approve",
            json={"version": 2},
            headers=auth(PUBLISHER),
        )
        check(
            "approve draft rejected (409)",
            draft_approve.status_code == 409 and draft_approve.json()["detail"]["code"] == "INVALID_STATE",
            f"HTTP {draft_approve.status_code} {draft_approve.json()['detail']['code']}",
        )

        submitted = client.post(
            f"/api/site-admin/pages/{page_id}/submit",
            json={"version": 2},
            headers=auth(EDITOR),
        )
        check("submit for review (in_review / v3)", submitted.status_code == 200 and submitted.json()["status"] == "in_review", f"HTTP {submitted.status_code}")

        approved = client.post(
            f"/api/site-admin/pages/{page_id}/approve",
            json={"version": 3},
            headers=auth(PUBLISHER),
        )
        approved_body = approved.json()
        check(
            "approve and publish (lock v4 / pub v1)",
            approved.status_code == 200
            and approved_body["page"]["status"] == "published"
            and approved_body["page"]["version"] == 4
            and approved_body["page"]["live_version"] == 1
            and approved_body["page"]["published_version"] == 1,
            f"HTTP {approved.status_code} lock={approved_body['page']['version']} live_version={approved_body['page']['live_version']}",
        )
        check(
            "webhook received page path",
            len(WebhookReceiver.calls) == 1
            and WebhookReceiver.calls[0]["body"]["paths"] == ["/pages/membership"]
            and WebhookReceiver.calls[0]["signature_ok"],
            f"paths={WebhookReceiver.calls[0]['body']['paths']} signature_ok={WebhookReceiver.calls[0]['signature_ok']}",
        )
        check(
            "webhook carries timestamp and nonce bound into signature",
            len(WebhookReceiver.calls[0]["timestamp"]) == 10
            and len(WebhookReceiver.calls[0]["nonce"]) == 32
            and WebhookReceiver.calls[0]["signature_ok"],
            f"ts={WebhookReceiver.calls[0]['timestamp']} nonce_len={len(WebhookReceiver.calls[0]['nonce'])}",
        )

        live = client.get(f"/api/site-pages/{SITE_ID}/membership")
        check(
            "live page readable",
            live.status_code == 200 and live.json()["title"] == "会员空间" and live.json()["version"] == 1,
            f"HTTP {live.status_code} version={live.json()['version']}",
        )

        token_response = client.post(
            f"/api/site-admin/pages/{page_id}/preview-token",
            json={},
            headers=auth(ADMIN),
        )
        token_body = token_response.json()
        preview = client.get(f"/api/site-preview/{page_id}?token={token_body['token']}")
        preview_body = preview.json() if preview.status_code == 200 else {}
        check(
            "preview token reads draft (no version key)",
            token_response.status_code == 200
            and preview.status_code == 200
            and preview_body.get("is_preview") is True
            and "version" not in preview_body,
            f"ttl={token_body['ttl_seconds']}s HTTP {preview.status_code} keys={sorted(preview_body)}",
        )

        rolled = client.post(
            f"/api/site-admin/pages/{page_id}/rollback/1",
            json={"version": 4},
            headers=auth(ADMIN),
        )
        after_live = client.get(f"/api/site-pages/{SITE_ID}/membership").json()
        check(
            "rollback creates draft, live unchanged",
            rolled.status_code == 200
            and rolled.json()["status"] == "draft"
            and rolled.json()["version"] == 5
            and rolled.json()["live_version"] == 1
            and rolled.json()["published_version"] == 1
            and after_live["version"] == 1,
            f"draft_lock={rolled.json()['version']} live_version={after_live['version']}",
        )

        republished = client.post(
            f"/api/site-admin/pages/{page_id}/submit",
            json={"version": 5},
            headers=auth(EDITOR),
        )
        client.post(
            f"/api/site-admin/pages/{page_id}/approve",
            json={"version": 6},
            headers=auth(PUBLISHER),
        )
        check(
            "republish triggers webhook again",
            republished.status_code == 200
            and len(WebhookReceiver.calls) == 2
            and WebhookReceiver.calls[1]["body"]["paths"] == ["/pages/membership"],
            f"calls={len(WebhookReceiver.calls)}",
        )

        revisions = client.get(f"/api/site-admin/pages/{page_id}/revisions", headers=auth(ADMIN))
        versions = [item["version"] for item in revisions.json()]
        check(
            "revisions list contains both publishes",
            revisions.status_code == 200 and sorted(versions) == [1, 2],
            f"versions={versions}",
        )
    finally:
        client.close()
        server.should_exit = True
        thread.join(timeout=10)
        receiver.shutdown()
        drop_schema(database_url, schema)

    if FAILURES:
        print(f"SMOKE RESULT: FAIL ({len(FAILURES)} 项)")
        return 1
    print("SMOKE RESULT: PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
