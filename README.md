# 会员空间平台 · 官网内容管理接口

面向官网内容编辑与运营的后端服务：页面草稿、区块结构化编辑、审核流转、发布与版本回滚、
只读预览令牌，以及发布后通知官网前端按路径重新生成静态页面。

## 技术栈

- Python 3.11、FastAPI 0.115、Pydantic v2
- SQLAlchemy 2.0 + Alembic 1.14
- PostgreSQL 16（rg 扩展与 pgvector 实例均可运行，本服务不使用向量列）
- 测试：pytest 8 + Starlette TestClient

## 目录

```
app/
  api/site_admin.py     后台接口：页面、区块、审核、回滚、预览令牌、媒体
  api/public.py         公开读取：线上页面、预览页
  api/deps.py           会话与时钟依赖
  services/pages.py     页面、区块、媒体的写路径与乐观锁
  services/workflow.py  状态机、版本快照、回滚
  services/deliveries.py 发布后 webhook 投递与重试
  models.py             SQLAlchemy 模型
  schemas.py            Pydantic 请求/响应模型与区块校验
  preview.py            预览令牌 HMAC 签发与校验
  revalidate.py         webhook 客户端与签名
  security.py           员工身份与内容权限
migrations/             Alembic 迁移
scripts/export_openapi.py  导出 OpenAPI 文档到 docs/api/openapi.json
scripts/smoke_http.py      端到端冒烟：自建一次性 schema + alembic upgrade head + uvicorn + 本地 webhook 接收器，14 项断言
tests/                 pytest 套件（自建一次性 schema）
```

## 环境变量

| 变量 | 必填 | 说明 |
| --- | --- | --- |
| `DATABASE_URL` | 是 | PostgreSQL 16 连接串，Alembic 与应用都只从这里读取 |
| `DB_SCHEMA` | 否 | 建表所在 schema；为空时用连接的默认 search_path |
| `SITE_PREVIEW_SECRET` | 是 | 预览令牌 HMAC 密钥 |
| `PREVIEW_TTL_SECONDS` | 否 | 预览令牌默认有效期，默认 1800（恰好 30 分钟）；实现为 `ttl > 1800` 才拒绝 |
| `SITE_REVALIDATE_URL` | 是 | 官网前端接收重新生成请求的地址 |
| `SITE_REVALIDATE_SECRET` | 是 | webhook 请求体签名密钥 |
| `REVALIDATE_TIMEOUT_SECONDS` | 否 | webhook 超时，默认 5 |
| `SITE_STAFF_STUB` | 否 | 员工目录桩数据（JSON 数组），生产由 S2-IAM 替换 |

`.env.example` 给出全部键名；仓库不提交 `.env`，也不保存任何真实凭据。

## 安装与启动

```bash
python -m venv .venv
# POSIX
. .venv/bin/activate
# PowerShell
.venv\Scripts\Activate.ps1

python -m pip install -r requirements.txt
alembic upgrade head
python -m uvicorn app.main:app --port 8080
```

上面的激活命令二选一；不想激活时直接调用虚拟环境里的解释器（POSIX 用 `.venv/bin/python`，
PowerShell 用 `.venv\Scripts\python.exe`），后续命令同理。数据库连接串用 `export DATABASE_URL=...`（POSIX）
或 `$env:DATABASE_URL = ...`（PowerShell）设置。容器内监听地址由启动参数决定，服务本身不写死任何地址。

### 数据库

迁移在 `migrations/versions/0001_content_management.py`，包含页面、区块、版本、媒体、webhook 投递五张表，
以及 `(site_id, slug)` 与 `(page_id, position)` 两个部分唯一索引（软删行不参与唯一约束）。

`DB_SCHEMA` 可把五张表建在独立 schema 里，便于多环境隔离；`alembic_version` 也落在同一 schema。

## 复现步骤（从零到全绿，每步含预期输出）

在仓库根目录按顺序执行；激活命令 POSIX 用 `. .venv/bin/activate`、PowerShell 用 `.venv\Scripts\Activate.ps1`，
不激活则每条命令前加 `.venv/bin/python`（POSIX）或 `.venv\Scripts\python.exe`（PowerShell）。

1. 安装依赖：`python -m pip install -r requirements-dev.txt`
   预期：`Successfully installed ...`，退出码 0。
2. 设置测试库连接串（一次性 schema 由测试自己建）：
   POSIX `export TEST_DATABASE_URL=...`，PowerShell `$env:TEST_DATABASE_URL = "..."`。
3. 建表：`alembic upgrade head`
   预期：`Running upgrade  -> 0001_content_management ...`，退出码 0。测试套件与冒烟脚本也会各自对一次性 schema
   再跑一次 `alembic upgrade head`，所以这一步可重复执行、幂等。
4. 跑测试：`python -m pytest -q`
   预期：`90 passed`（进度行 `[100%]`），退出码 0；套件结束自动 `DROP SCHEMA ... CASCADE`。
5. 跑冒烟：`python scripts/smoke_http.py`（前置见「端到端冒烟」）
   预期：14 行 `[PASS]` + `SMOKE RESULT: PASS`，退出码 0；失败时打印 `SMOKE RESULT: FAIL`，退出码 1。

## 接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/site-admin/pages` | 列表，支持 status / q / site_id / 分页 |
| POST | `/api/site-admin/pages` | 新建草稿（v1） |
| GET | `/api/site-admin/pages/{page_id}` | 详情含区块 |
| PUT | `/api/site-admin/pages/{page_id}` | 改标题/slug/摘要 |
| PUT | `/api/site-admin/pages/{page_id}/blocks` | 整体替换区块，按 `block_type` 校验 payload |
| POST | `/api/site-admin/pages/{page_id}/submit` | 提交审核 |
| POST | `/api/site-admin/pages/{page_id}/approve` | 审核通过并发布 |
| POST | `/api/site-admin/pages/{page_id}/reject` | 驳回，必须带理由 |
| POST | `/api/site-admin/pages/{page_id}/archive` | 归档并下线 |
| GET | `/api/site-admin/pages/{page_id}/revisions` | 历史版本（倒序） |
| POST | `/api/site-admin/pages/{page_id}/rollback/{version}` | 回滚某版本，生成新草稿 |
| POST | `/api/site-admin/pages/{page_id}/preview-token` | 签发只读预览令牌 |
| POST | `/api/site-admin/pages/{page_id}/revalidate` | 重试重新生成 |
| POST/GET | `/api/site-admin/media` | 登记与查询素材，维护引用计数 |
| GET | `/api/site-pages/{site_id}/{slug}` | 线上页面（免登录） |
| GET | `/api/site-preview/{page_id}?token=` | 预览页（免登录，凭令牌） |

完整契约见 `docs/api/openapi.json`，可重新生成：

```bash
python scripts/export_openapi.py
```

## 状态机与版本

```
draft --submit--> in_review --approve--> published
                     |  \--reject(理由)--> draft
                     +--archive--> archived
draft/published --archive--> archived   （published 归档时一并下线）
```

- 每次成功写操作 `version` 加一；请求体里的 `version` 与库中不一致返回 `409 VERSION_CONFLICT`，
  并回传 `current_version`，客户端据此合并后重试。
- 已发布页面不能直接改内容，必须 `rollback` 到目标版本生成新草稿，再走提交与审核。
- 线上内容由 `live_version` + `live_snapshot` 保存；`approve` 时把新版本写入 `site_page_revision` 并切换线上。

### version 与 revision 的关系

| 概念 | 含义 | 推进时机 |
| --- | --- | --- |
| `page.version` | 页面级单调计数器，同时充当乐观锁版本号 | 每次成功写操作 +1（新建=1；改标题/存区块/提交/驳回/审核通过/回滚/归档都 +1） |
| `site_page_revision(version)` | **已发布**内容的快照，`UNIQUE(page_id, version)` | 只在 `approve` 时追加一行，版本号取 `page.version + 1` |

- `rollback/{version}` 的 `version` 只按 `site_page_revision` 查：该表只存已发布版本，所以入参**只会命中已发布版本**，
  草稿（含被驳回、提交中的草稿）从不进入该表；命中不到一律 `404 REVISION_NOT_FOUND`，并回显
  `version` 与 `published_versions`（已发布版本列表，可能为空数组），绝不回退到草稿内容。
- `rollback` 的写入只有工作区：读该版本快照 → 替换区块 → `page.status = draft`、`page.version + 1`，
  响应里返回新的 `version`；`live_version` / `live_snapshot` 不动，因此审核通过前线上内容不变。
- `GET /pages/{id}/revisions` 只列已发布版本（倒序），`is_live=true` 标出当前线上那一行。

## 区块

`hero`、`rich_text`、`image_gallery`、`cta`、`faq`、`video` 六种，payload 由 Pydantic 按类型分别校验，
未声明的字段一律拒绝；`rich_text` 拒绝内联脚本与事件属性；`cta` 只接受站内相对路径或 https 地址。
保存区块时按 `background_media_id` / `media_ids` / `media_id` 与 `poster_media_id` 统计引用，
素材的 `usage_count` 随之增减且不低于 0。

## 预览令牌

格式为 `v1.` 前缀加两段 base64url（依次是 payload 与 HMAC-SHA256 签名），payload 为 JSON（页面、组织、站点、版本、签发与过期时间），
签名为 HMAC-SHA256，密钥取 `SITE_PREVIEW_SECRET`。有效期口径是 **[1, 1800] 秒（允许小数秒）**：
用 `Decimal(str(value))` 精确比较，实现是 `ttl > 1800` 才拒绝——AC3 原文是「签发超过 30 分钟的预览令牌被拒绝」，
1800 秒恰好等于 30 分钟、不算超过，故允许，默认值也取 1800；`1801` 才落入拒绝分支。

| `ttl_seconds` | 结果 |
| --- | --- |
| 0.5 / 0 / 负数 / 非数字（字符串、布尔、null） | `422 PREVIEW_TTL_INVALID` |
| 1 / 1799.9 / 1800 | `200`，签发成功，`expires_at - issued_at` 等于请求值 |
| 1800.5 / 1801 / 3600 | `422 PREVIEW_TTL_TOO_LONG`，不返回令牌 |

- 请求体可带 `ttl_seconds`（数字），缺省取 `PREVIEW_TTL_SECONDS`（默认 1800）；OpenAPI 里该字段声明了
  `minimum: 1`、`maximum: 1800`、`type: number`。
- 业务理由：预览给未登录的评审/运营看未发布草稿，够一轮评审即可，所以默认 30 分钟整并在到期即失效；
  下界 1 秒与小数秒用于短时演示和「立即过期」的联调场景（例如验证 401 `PREVIEW_TOKEN_EXPIRED` 分支）。
- 过期：`401 PREVIEW_TOKEN_EXPIRED`
- 格式或签名不对：`401 PREVIEW_TOKEN_INVALID`
- 令牌与页面不匹配：`403 PREVIEW_TOKEN_SCOPE`

## 发布后重新生成

`approve` 成功后向 `SITE_REVALIDATE_URL` 发 `POST`，请求体 `{paths, page_id, version}`，
`paths` 为受影响页面路径（`/pages/{slug}`）；请求头 `X-Revalidate-Signature` 取 `sha256=` 加请求体的 HMAC-SHA256 十六进制摘要。

投递结果写入 `site_revalidate_delivery`（状态、响应码、错误、尝试次数）。webhook 失败不回滚发布，
接口仍返回 200 并在 `revalidate.status` 标为 `failed`，可用 `POST /api/site-admin/pages/{page_id}/revalidate` 重试。

## 权限

员工身份由 `X-Staff-Token` 头传入，经 `StaffDirectory` 换成 `StaffPrincipal`；
`StubStaffDirectory` 是本地桩，接 S2-IAM 时只需实现同一个协议。

| 角色 | 权限 |
| --- | --- |
| `site.admin` | 读、编辑、提交、审核、发布、归档、预览、素材 |
| `site.editor` | 读、编辑、提交、预览、素材 |
| `site.publisher` | 读、审核、发布、归档、预览 |
| `site.viewer` | 读 |

跨组织的页面与素材一律按不存在处理（404），不泄露其他租户数据。

## 错误形状

```json
{"detail": {"code": "VERSION_CONFLICT", "message": "页面已被他人修改", "current_version": 7}}
```

请求体校验失败统一为 `422 VALIDATION_ERROR`，`detail.errors` 给出字段路径与原因。

## 错误码表

| HTTP | code | 触发场景 |
| --- | --- | --- |
| 401 | `UNAUTHENTICATED` | 缺少或无法识别的 `X-Staff-Token` |
| 401 | `PREVIEW_TOKEN_INVALID` | 预览令牌格式或签名不正确 |
| 401 | `PREVIEW_TOKEN_EXPIRED` | 预览令牌已过期 |
| 403 | `PERMISSION_DENIED` | 角色缺少所需权限 |
| 403 | `PREVIEW_TOKEN_SCOPE` | 预览令牌与目标页面不匹配 |
| 404 | `PAGE_NOT_FOUND` | 页面不存在（或属于其他组织，按不存在处理） |
| 404 | `REVISION_NOT_FOUND` | rollback 的目标 version 不是已发布版本（`detail.version` + `detail.published_versions`） |
| 409 | `VERSION_CONFLICT` | 乐观锁冲突：请求体 `version` 与当前版本不一致（`detail.current_version`） |
| 409 | `INVALID_STATE` | 版本一致但当前状态不允许该操作（`detail.current_status`），如对 draft 直接 approve、重复重新生成 |
| 409 | `SLUG_TAKEN` | 同站点内 slug 已被占用 |
| 422 | `MEDIA_NOT_FOUND` | 区块引用的素材不存在或不属于该站点 |
| 422 | `VALIDATION_ERROR` | 请求体字段不合法（`detail.errors`） |
| 422 | `REJECT_REASON_REQUIRED` | reject 未提供理由 |
| 422 | `PREVIEW_TTL_INVALID` | `ttl_seconds` 小于 1 秒或不是数字（允许小数秒） |
| 422 | `PREVIEW_TTL_TOO_LONG` | `ttl_seconds` 严格大于 1800 秒（1800 等于 30 分钟不算超过，1801 起拒绝） |

## 测试

```bash
python -m pip install -r requirements-dev.txt
# POSIX
export TEST_DATABASE_URL=postgresql+psycopg://...
# PowerShell
$env:TEST_DATABASE_URL = "postgresql+psycopg://..."
python -m pytest -q
```

套件在 `TEST_DATABASE_URL` 指向的实例上新建一次性 schema、跑迁移、用例结束后 `DROP SCHEMA ... CASCADE`，
不会碰默认 schema 的任何表。覆盖五条验收条款、状态机、区块校验、权限与 webhook 失败重试。

与 version / revision 语义直接相关的用例：

| 用例 | 断言 |
| --- | --- |
| `test_rollback_rejects_unknown_version_404` | 目标 version 未发布（草稿号或超前号）→ 404 `REVISION_NOT_FOUND`，`published_versions` 回显 |
| `test_rollback_creates_draft_and_keeps_live_content` | 回滚后 `status=draft`、`version+1`，线上 GET 与回滚前逐字段相等 |
| `test_rollback_then_publish_bumps_version_and_appends_revision` | 回滚→提交→审核后 revision 数 +1、version 单调递增、线上切到新版本 |
| `test_rollback_after_publish_restores_older_copy` | 回滚到更早的已发布版本，线上仍是当前已发布内容 |
| `test_rollback_with_stale_version_is_409` | rollback 同样受乐观锁保护，陈旧 version → 409 `VERSION_CONFLICT` |

## 端到端冒烟

前置：一个可写的 PostgreSQL 16 实例、Python 依赖已装（`requirements-dev.txt`）。脚本自己完成
`alembic upgrade head`（对一次性 schema）、起 uvicorn、起本地 webhook 接收器、跑完 14 项断言后清理 schema，
所以不需要预先 `python -m uvicorn app.main:app`，也不占用任何固定端口。

```bash
# POSIX
export DATABASE_URL=postgresql+psycopg://...
export SITE_PREVIEW_SECRET=...
export SITE_REVALIDATE_SECRET=...
# PowerShell（等价写法）
$env:DATABASE_URL = "postgresql+psycopg://..."
$env:SITE_PREVIEW_SECRET = "..."
$env:SITE_REVALIDATE_SECRET = "..."
python scripts/smoke_http.py
```

脚本拉起真实 uvicorn 与一个本地 webhook 接收器，走完建素材、建页面、存区块、提交、发布、
预览、回滚、再发布，逐项打印 `PASS/FAIL`，最后清理一次性 schema。

预期输出（节选）：`[PASS] 草稿直接审核通过被拒（409）  HTTP 409 INVALID_STATE`、`[PASS] 回滚生成新草稿且线上不变  draft_version=5 live_version=4`、
`SMOKE RESULT: PASS`；退出码 0（有断言失败为 1，环境变量缺失或服务起不来为 2）。
