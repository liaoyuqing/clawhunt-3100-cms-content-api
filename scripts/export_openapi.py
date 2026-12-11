"""导出 OpenAPI 文档：python scripts/export_openapi.py（只构造应用，不连库、不读环境变量）。"""

from __future__ import annotations

import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.config import Settings  # noqa: E402
from app.main import create_app  # noqa: E402

# 导出只读路由表：固定一组非敏感配置，既不复用部署配置，也不连接数据库或出网。
EXPORT_SETTINGS = Settings(
    database_url="postgresql+psycopg://export@db.invalid:5432/cms",
    site_preview_secret="export-only-preview-secret-0001",
    site_revalidate_url="https://site-revalidate.example.test/api/revalidate",
    site_revalidate_secret="export-only-revalidate-secret-0001",
)


def main() -> int:
    spec = create_app(settings=EXPORT_SETTINGS).openapi()
    operations = sum(len(item) for item in spec["paths"].values())
    target = ROOT / "docs" / "api" / "openapi.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(spec, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"paths={len(spec['paths'])} operations={operations} file={target.relative_to(ROOT).as_posix()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
