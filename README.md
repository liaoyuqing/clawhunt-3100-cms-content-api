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
  services/workflow.py  状态机、版本快照、回滚、已发布快照
  services/deliveries.py 发布后 webhook 投递与重试
  models.py             SQLAlchemy 模型
  schemas.py            Pydantic 请求/响应模型与区块校验
  preview.py            预览令牌 HMAC 签发/校验、kid 轮换、TTL 与过期判定
  revalidate.py         webhook 客户端与签名
  security.py           员工身份与内容权限
migrations/             Alembic 迁移
scripts/export_openapi.py  导出 OpenAPI 文档到 docs/api/openapi.json
scripts/smoke_http.py      端到端冒烟：自建一次性 schema + alembic upgrade head + uvicorn + 本地 webhook 接收器，15 项断言
tests/                 pytest 套件（自建一次性 schema；test_acceptance.py 为 5 条验收快速回归，test_acceptance_offline.py 为 4 条完全离线验收）
```

## 环境变量

| 变量 | 必填 | 说明 |
| --- | --- | --- |
| `DATABASE_URL` | 是 | PostgreSQL 16 连接串，Alembic 与应用都只从这里读取 |
| `DB_SCHEMA` | 否 | 建表所在 schema；为空时用连接的默认 search_path |
| `SITE_PREVIEW_SECRET` | 是 | 预览令牌 HMAC 密钥；≥16 位随机串，缺失/空白/占位值即启动失败 |
| `PREVIEW_TTL_SECONDS` | 否 | 预览令牌默认有效期，默认 1799 秒；实现为 `ttl > 1800` 才拒绝，1800 秒（30 分钟整）允许 |
| `SITE_REVALIDATE_URL` | 是 | 官网前端接收重新生成请求的地址；必须是 https 公网域名，不得是 IP 字面量/内网主机，不得带 query 或 fragment |
| `PREVIEW_SECRETS` | 否 | kid→secret 的 JSON 对象（如 `{"v1":"...","v2":"..."}`）；未设置回落到 `SITE_PREVIEW_SECRET`/`v1`；空对象、重复 kid、短值、占位值都在启动期拒绝 |
| `PREVIEW_ACTIVE_KID` | 否 | 当前签发使用的 kid，默认 `v1`；映射非空时必须在 `PREVIEW_SECRETS` 中 |
| `SITE_REVALIDATE_SECRET` | 是 | webhook 请求体签名密钥；≥16 位随机串，缺失/空白/占位值即启动失败 |
| `REVALIDATE_TIMEOUT_SECONDS` | 否 | webhook 超时，默认 5 |
| `SITE_STAFF_STUB` | 否 | 员工目录桩数据（JSON 数组），生产由 S2-IAM 替换 |

`.env.example` 给出全部键名；仓库不提交 `.env`，也不保存任何真实凭据。

**所有 secret 只从环境变量读取，代码里没有任何默认值。** 缺失、空白、少于 16 位或占位值
（例如 `insecure-default-preview-secret`，包括 `PREVIEW_SECRETS` 映射里的每个值）都会在 `app/config.py::get_settings()` 的启动校验处
直接抛 `RuntimeError`，进程拒绝启动；不存在“忘记设置环境变量就落到可预测默认密钥”的路径。

## 安装与启动

```bash
python -m venv .venv
# POSIX
. .venv/bin/activate
# PowerShell
.venv\Scripts\Activate.ps1

python -m pip install -r requirements.txt
alembic upgrade head
python -m uvicorn app.main:create_app --factory --port 8080
```

上面的激活命令二选一；不想激活时直接调用虚拟环境里的解释器（POSIX 用 `.venv/bin/python`，
PowerShell 用 `.venv\Scripts\python.exe`），后续命令同理。数据库连接串用 `export DATABASE_URL=...`（POSIX）
或 `$env:DATABASE_URL = ...`（PowerShell）设置。容器内监听地址由启动参数决定，服务本身不写死任何地址。

### 数据库

迁移在 `migrations/versions/0001_content_management.py`，包含页面、区块、版本、媒体、webhook 投递五张表，
以及 `(site_id, slug)` 与 `(page_id, position)` 两个部分唯一索引（软删行不参与唯一约束）。

`DB_SCHEMA` 可把五张表建在独立 schema 里，便于多环境隔离；`alembic_version` 也落在同一 schema。

## 离线自检（不连库、不连网，30 秒内出结果）

状态机、乐观锁号、回滚目标、跨组织 404、权限矩阵、预览令牌窗口这些**判定规则**全部集中在
`app/policy.py`（纯函数模块：只吃普通值与 dataclass，不 import SQLAlchemy、不连库），
`app/services/workflow.py` 与 `app/api/site_admin.py` 的真库路径调用的也是它，所以下面两条命令
覆盖的就是线上跑的那套规则，不需要 PostgreSQL：

```bash
python -m pip install -r requirements.txt pytest httpx
python scripts/offline_selfcheck.py            # 进程内自检
python -m pytest tests/test_policy_offline.py tests/test_offline_selfcheck.py tests/test_config.py -q
```

预期输出（实测）：

```text
[PASS] preview token sign -> verify roundtrip (exp-iat=1799)
...
[PASS] workflow policy: preview window 1..1800s accepted, 1800.5s+ rejected
[offline-selfcheck] PASS 22 checks
OFFLINE_SELFCHECK_EXIT=0
...............................................................          [100%]
```

即 22 项自检全 PASS、退出码 0；三个离线测试文件共 88 条用例全绿、退出码 0。
只覆盖**判定逻辑**，端到端（真表、真事务、真 HTTP）仍要跑第 4–5 步的真库用例。

## 复现步骤（从零到全绿，每步含预期输出）

在仓库根目录按顺序执行；激活命令 POSIX 用 `. .venv/bin/activate`、PowerShell 用 `.venv\Scripts\Activate.ps1`，
不激活则每条命令前加 `.venv/bin/python`（POSIX）或 `.venv\Scripts\python.exe`（PowerShell）。
第 0–4 步也可一条命令跑完：`bash scripts/reproduce.sh <测试库> <主机> <端口> [用户名]`，或
`powershell -File scripts/reproduce.ps1 -Database <测试库> -HostName <主机> -Port <端口> [-User <用户名>]`
（PS 5.1 用 `powershell`，7+ 用 `pwsh`；口令读 `PGPASSWORD`，未设置时交互输入；任一步失败立即以退出码 1 中止，用法错退出码 2）。
脚本先查 `pg_database` 再建库，所以重复执行安全；机器上没有 `psql`/`createdb` 时第 0 步自动改用 psycopg 建库。

0. 建一个空数据库（测试与冒烟都用它，但**不碰** public schema）：
   `createdb -h <主机> -p <端口> -U <用户> <测试库>`，或等价地
   `psql -h <主机> -p <端口> -U <用户> -d postgres -c "CREATE DATABASE <测试库>"`；
   没装 PostgreSQL 客户端时用 Python 一条搞定（本项目依赖里已有 psycopg）：
   `python -c "import psycopg;psycopg.connect(host='<主机>',port=<端口>,user='<用户>',dbname='postgres',password=...,autocommit=True).execute('CREATE DATABASE <测试库>')"`。
   口令：POSIX `export PGPASSWORD=...` / PowerShell `$env:PGPASSWORD = "..."`。
   预期：命令退出码 0，查 `SELECT datname FROM pg_database` 能看到该库；重复执行会因库已存在而报错，脚本版会先查再建。
1. 安装依赖：`python -m pip install -r requirements-dev.txt`
   预期：`Successfully installed ...`，退出码 0。
2. 设置连接串：POSIX `export TEST_DATABASE_URL=postgresql+psycopg://<用户>@<主机>:<端口>/<测试库>`
   （PowerShell 等价写法 `$env:TEST_DATABASE_URL = "postgresql+psycopg://<用户>@<主机>:<端口>/<测试库>"`）；
   口令走 `PGPASSWORD`，不写进连接串。
3. 建表：`alembic upgrade head`（用第 2 步的连接串，写 `DATABASE_URL` 同值）
   预期：`Running upgrade  -> 0001_content_management ...`，退出码 0。测试套件与冒烟脚本也会各自对一次性 schema
   再跑一次 `alembic upgrade head`，所以这一步可重复执行、幂等。
4. 跑测试：`python -m pytest -q`
  预期：全绿（进度行 `[100%]`，当前 259 条），退出码 0。测试自己建一次性 schema（`cms_ci_<8位十六进制>`）并在结束时
  经 `scripts/schema_guard.py` 三道断言（schema 白名单 `^cms_ci_[0-9a-f]{8}$`、`current_database()` 与连接串库名一致、
  `current_schema()` 与目标一致）后执行**单条 `DROP SCHEMA ... CASCADE`**；任一断言失败立即抛错且不执行 DROP，
  public schema 与默认库表不受影响。
5. 跑冒烟：`python scripts/smoke_http.py`（前置见「端到端冒烟」）
   预期：15 行 `[PASS]` + `SMOKE RESULT: PASS`，退出码 0；失败时打印 `SMOKE RESULT: FAIL`，退出码 1。
   步骤名与响应摘要均为 ASCII（如 `[PASS] preview token reads published snapshot (no version key)  status=published`），便于在不同代码页的终端里对齐取证。
  冒烟同样自建 `cms_ci_<8hex>` schema，清理走同一守卫并只发一条 `DROP SCHEMA ... CASCADE`。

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
| GET | `/api/site-preview/{page_id}` | 预览页：只凭签名令牌（`X-Preview-Token` 头），TTL 内可重复读，只读已发布快照，按令牌内 org_id 隔离 |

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

- 每次成功写操作乐观锁号加一（API 字段名仍是 `version`，库里是 `page.lock_version`）；请求体里的
  `version` 与库中不一致返回 `409 VERSION_CONFLICT`，并回传 `current_version`，客户端据此合并后重试。
- 两类 409 用 `conflict_type` 区分，判定顺序固定为「跨组织 → 权限 → 状态 → 版本」
  （`app/policy.py::enforce`）：状态不允许报 `conflict_type="state"`，状态合法而版本不符才报
  `conflict_type="version"`。陈旧版本 + 非法状态同时成立时只报状态冲突，因为当前状态根本不允许该动作。
- 已发布页面不能直接改内容，必须 `rollback` 到目标版本生成新草稿，再走提交与审核。
- 线上内容 = `site_page_revision` 里 `live_version` 指向的那一行；`site_page` 只存指针，不存第二份副本（唯一事实来源）。
  `approve` 在一个事务里追加 revision 行并把 `live_version` 指向它，读取线上内容时按 `(page_id, live_version)` 回查该行。
  取不到那一行一律 `404 PAGE_NOT_PUBLISHED`。

### version 与 revision 的关系

| 概念 | 含义 | 推进时机 |
| --- | --- | --- |
| `page.lock_version`（请求/响应字段 `version`） | 乐观锁号，只做并发控制，可跳号 | 每次成功写 +1（新建=1；改标题/存区块/提交/驳回/审核通过/回滚/归档） |
| `page.published_version` | **已发布版本号**，连续不跳号，独占唯一 | 只在 `approve` 成功时 +1（首次发布=1） |
| `site_page_revision(version)` | **已发布**快照，`UNIQUE(page_id, version)`，`status='published'` | `approve` 时追加一行，版本号取 `published_version` |

- `rollback/{version}` 的 `version` 只按 `site_page_revision` 查：该表只存已发布版本，所以入参**只会命中已发布版本**，
  草稿（含被驳回、提交中的草稿）从不进入该表；命中不到一律 `404 REVISION_NOT_FOUND`，并回显
  `version` 与 `published_versions`（已发布版本列表，可能为空数组），绝不回退到草稿内容。
- `rollback` 的写入只有工作区：读该版本快照 → 替换区块 → `page.status = "draft"`、`lock_version + 1`；`published_version`
  与 `live_version` 都不动（仍指向旧 revision），因此审核通过前线上内容逐字段不变，也不消耗已发布号。
- 回滚后再发布只让 `published_version` +1（例：发布 v1..v4 → 回滚 v2 → 再发布得 v5，而不是跳到 v11）；
  `lock_version` 单调递增只反映写次数。
- `archive` 只把 `live_version` 置空，历史 revision 全部保留。
- `GET /pages/{id}/revisions` 只列已发布版本（倒序），`is_live=true` 标出当前线上那一行。

## 区块

`hero`、`rich_text`、`image_gallery`、`cta`、`faq`、`video` 六种，payload 由 Pydantic 按类型分别校验，
未声明的字段一律拒绝；`rich_text` 拒绝内联脚本与事件属性；`cta` 只接受站内相对路径或 https 地址。
保存区块时按 `background_media_id` / `media_ids` / `media_id` 与 `poster_media_id` 统计引用，
素材的 `usage_count` 随之增减且不低于 0。

## 预览令牌

格式为 `v1.` 前缀加两段 base64url（依次是 payload 与 HMAC-SHA256 签名），payload 为 JSON，含 7 个字段：
`v`（协议版本）、`pid`（页面 id）、`org`（页面归属组织，签发时写入并签名）、`iat`、`exp`、`kid`（密钥 id）。
`site_id` 不写入令牌，需要时由服务端从页面记录取（`app/api/public.py::read_preview_page` 用 `page.site_id` 组装响应）。
读取路由是**纯令牌鉴权**：不要求员工会话，只校验 HMAC 签名、不超过 1800 秒的有效期、`page_id` scope；令牌只经 `X-Preview-Token` 请求头传入，**不放进 URL**，避免 Referer 与访问日志泄漏；
SQL 查询固定为 `id = page_id AND org_id = claims.org_id AND deleted_at IS NULL`，命中不到一律 404。
内容只取当前 `published_version` 指向的已发布快照；令牌不绑定 version，页面重新发布后旧令牌仍读最新已发布内容，直到 exp；草稿/送审稿即使签发令牌也返回 `404 PAGE_NOT_PUBLISHED`，不泄露未发布内容。
同一令牌在 TTL 内可重复读取（只读、单页、绑定 org），不因单次使用失效；重放窗口 ≤30 分钟、对象仅为已发布版本，故不做一次性消费。限流边界：`INSERT ... ON CONFLICT DO UPDATE ... RETURNING hits` 在单行上原子，并发不丢计数；键为固定分钟窗口，跨边界突发最多放宽到 2 倍（相邻两桶各 60 次），已知且接受，不做滑动窗口。端点另有 DB 级分钟限流：`preview_access(page_id, minute_bucket, hits)` 原子 UPSERT，同一页面每分钟 >60 次返回 `429 PREVIEW_RATE_LIMITED`。
因此外部评审/客户持令牌即可读那一页的线上版本，猜别的 `page_id` 会被 scope 401，改 `org` 会被签名 401，
同一页面 id 但 org 不同的令牌在查询层 404。令牌只放行 GET（无写路由），本身不落库、不写日志。
签名为 HMAC-SHA256；默认密钥取 `SITE_PREVIEW_SECRET`，配置 `PREVIEW_SECRETS` 时按令牌的 `kid` 选密钥，`PREVIEW_ACTIVE_KID` 决定签发用哪一个，退役 kid 返回 `401 PREVIEW_SECRET_UNKNOWN`。有效期口径是**不超过 1800 秒**（允许小数秒，区间 (0, 1800]）：
用 `Decimal(str(value))` 精确比较，实现是 `ttl > 1800` 才拒绝——1800 秒本身（= 30 分钟整）允许，
默认值取 1799 秒；`1800` 放行，`1800.5`、`1801` 落入拒绝分支。

| `ttl_seconds` | 结果 |
| --- | --- |
| 0.5 / 0 / 负数 / 非数字（字符串、布尔、null） | `422 PREVIEW_TTL_INVALID` |
| 1 / 900 / 1799 / 1799.5 / 1799.99 / 1800（30 分钟整） | `200`，签发成功，`expires_at - issued_at` 等于请求值 |
| 1800.5 / 1800.9 / 1801 / 3600 | `400 PREVIEW_TTL_TOO_LONG`，不返回令牌，响应体带 `max_seconds: 1800` |

- 请求体可带 `ttl_seconds`（数字），缺省取 `PREVIEW_TTL_SECONDS`（默认 1799）；OpenAPI 里该字段声明了
  `minimum: 1`、`maximum: 1800`、`type: number`。
- 业务理由：预览给外部评审/客户看**已发布线上版本**（不是未发布草稿），够一轮评审即可，所以默认 1799 秒并在到期即失效；
  下界 1 秒与小数秒用于短时演示和「立即过期」的联调场景（例如验证 401 `PREVIEW_TOKEN_EXPIRED` 分支）。
- 编码窗口不超过 1800 秒：`iat` 向上取整、`exp = iat + floor(ttl)`，窗口 = floor(ttl) <= 1800；
  这样 `ttl=1799.99` 这类小数请求不会因取整被抬成 1801 秒窗口而遭自家校验端拒绝。
- 过期：`401 PREVIEW_TOKEN_EXPIRED`
- 格式或签名不对：`401 PREVIEW_TOKEN_INVALID`
- 令牌与页面不匹配：`401 PREVIEW_TOKEN_SCOPE_MISMATCH`
- **校验端四道时间判定 + 一道 scope**（`app/preview.py::verify_preview_token`，签名校验通过后按固定顺序执行）：

  | 顺序 | 判据 | 不满足时 |
  | --- | --- | --- |
  | 1 | `exp > iat` | `401 PREVIEW_TOKEN_INVALID` |
  | 2 | `exp - iat <= 1800s`（1800 秒整允许，1801s 起拒绝） | `401 PREVIEW_TTL_TOO_LONG` |
  | 3 | `iat <= now + 5s`（只容忍签发时刻超前，`CLOCK_SKEW_SECONDS = 5`） | `401 PREVIEW_TOKEN_NOT_YET_VALID` |
  | 4 | `now < exp`（绝对过期） | `401 PREVIEW_TOKEN_EXPIRED` |
  | 5 | 令牌 payload 的 `pid` == 本次请求的 `page_id`（scope 绑定） | `401 PREVIEW_TOKEN_SCOPE_MISMATCH` |

  有效期只由 `exp = iat + ttl` 决定：**不设「iat 落后即拒」**，`iat` 早只意味着剩余寿命变短
  （iat = now − 900s、ttl = 1799 → 仍有效，只剩 899s），避免误伤真实但未过期的令牌；只有 `iat` 超前 5s 以上才判尚未生效。
  第 3 道必须排在过期判定之前：`iat` 落在未来的令牌若先比 `exp`，会被误报成「已过期」而不是「尚未生效」。
  第 5 道在时间闸门之后执行：`verify_preview_token(..., page_id=<请求页面>)` 直接比对 claims 的 `pid`，
  公开预览路由 `GET /api/site-preview/{page_id}` 把路径参数传进来，跨页请求在取任何内容之前就被 401 拒绝；
  不传 `page_id` 的调用方只做签名与时间校验，路由层不会漏传。
  第 2、3 道都不看签发接口的 `ttl_seconds`，任何构建签出的令牌都过同一套闸门。用例：
  `test_token_signed_outside_api_over_thirty_minutes_is_rejected_at_verification`（手工签名 1801 / 3600 / 86400 均 401）、
  `test_exp_window_equal_to_1800_is_accepted_and_1801_rejected`（1800 放行、1801 拒绝）、
  `test_token_signed_outside_api_at_1799_seconds_is_accepted`（1799 秒 → 200）、
  `test_token_with_old_iat_but_unexpired_is_accepted`（iat = now − 900s、exp = now + 899s → 200 且剩余 899s）、
  `test_token_with_future_iat_is_rejected`（iat = now + 6s → `NOT_YET_VALID`；now + 5s 在容差内放行）、
  `test_token_exactly_at_expiry_is_rejected`（now == exp → `EXPIRED`）、
  `test_token_within_skew_is_accepted`（iat = now − 120s、exp = now + 1679s → 200）。

## 发布后重新生成

`approve` 成功后向 `SITE_REVALIDATE_URL` 发 `POST`，请求体只有 `{event, path, version, ts}` 四个键：`event` 固定 `revalidate_page`，`path` 是受影响页面路径（`/pages/{slug}`），`version` 是已发布版本号，`ts` 是签名用的 UTC 秒。**不带页面内容，也不带 site_id/org_id/page_id 等内部主键**。

出站安全边界（防 SSRF / 开放重定向 / 重放）：

- **启动期**：`SITE_REVALIDATE_URL` 经 `app/config.py::check_revalidate_url` 校验，不合规直接 `ValidationError` 启动失败，
  错误码带在消息里：`REVALIDATE_URL_NOT_HTTPS` / `REVALIDATE_URL_USERINFO` / `REVALIDATE_URL_IP_LITERAL` /
  `REVALIDATE_URL_QUERY` / `REVALIDATE_URL_FORBIDDEN_HOST`。约束是 https、必须带主机、无 `user:pass@`、
  不得是 IP 字面量（回环、私有网段、链路本地与云元数据地址都在这一档，IPv6 的 `::1`、唯一本地与链路本地前缀同理）、
  不得是回环主机名一类保留名、不得带 query 或 fragment。
- **发送期**：`RevalidateClient.send` 先复检 `self._url`，运行期被改成被禁值则直接返回
  `ok=False, error="revalidate target rejected: <错误码>"`，一个字节都不出网。
- **不跟随重定向**：`httpx.Client(follow_redirects=False)`，响应是 3xx 时记
  `ok=False, error="redirect rejected"` 并保留响应码。
- **防重放**：请求头带 `X-Revalidate-Timestamp`（UTC 秒）与 `X-Revalidate-Nonce`（uuid4 hex），
  签名原文为 `f"{timestamp}.{nonce}." + body`，再取 `sha256=` + HMAC-SHA256 十六进制摘要放进
  `X-Revalidate-Signature`；接收端 `app/replay.py` 给出可直接挂载的实现：时间戳必须落在
  `[now − 300, now + 5]`（超前容差 5 秒），验签通过后用 `NonceStore.consume` **一次性消费** nonce，
  300 秒内同 nonce 第二次到达返回 `409 REVALIDATE_NONCE_REPLAYED` 并记日志；生产可把 `NonceStore`
  换成 Redis `SET key NX EX 300` 实现同一接口。

- **幂等**：请求头带 `Idempotency-Key: sha256("path|version|ts")`（ts 取该版本的发布时间，重试稳定不变）。
  投递前先以该键 `INSERT ... ON CONFLICT (idempotency_key) DO NOTHING` 占位，未插入行（rowcount=0）说明
  同一 key 已成功投递过，直接返回 200 且 `revalidate.status="duplicate"`，**不再触发下游**；失败行的键置空，
  重试复用同一 key 重新投递。

投递结果写入 `site_revalidate_delivery`（状态、响应码、错误、尝试次数、幂等键）。webhook 失败不回滚发布，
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
{"detail": {"code": "VERSION_CONFLICT", "conflict_type": "version", "message": "页面已被他人修改", "current_version": 7, "expected_version": 3}}
```

请求体校验失败统一为 `422 VALIDATION_ERROR`，`detail.errors` 给出字段路径与原因。

## revalidate 签名格式

`X-Revalidate-Signature` 头值不编码、不改 base64，格式契约为：

- 固定前缀 `sha256=`（7 字符，含结尾那个 `=`），其后接 64 个小写十六进制字符；
- 总长 71；字符集只有 `0-9a-f` 和前缀里的那一个 `=`，不含 `+`、`/`、空格；
- 因此是 RFC 7230 的 token68，可直接作为 HTTP 头值逐字传输，无需 URL 编码。

签名原文 `f"{timestamp}.{nonce}.".encode("ascii") + body`，摘要 `hmac.new(secret, 原文, sha256).hexdigest()`。

真实示例（secret `revalidate-secret-0001`、timestamp `1765000000`、nonce `0123456789abcdef0123456789abcdef`、
body `{"event":"revalidate_page","path":"/pages/membership","version":3,"ts":1765000000}`）：

```text
sha256=56745dbc90b5d5c1ec849bd02b74c297396be6d322d8229f44a9f95d8045f7ea
```

服务端校验伪代码：

```python
expected = "sha256=" + hmac.new(secret, f"{ts}.{nonce}.".encode("ascii") + body, hashlib.sha256).hexdigest()
if not hmac.compare_digest(expected, request.headers["X-Revalidate-Signature"]):
    return 401
```

用例 `tests/test_revalidate.py::test_signature_header_is_token68_compatible` 断言正则 `^sha256=[0-9a-f]{64}$` 匹配、长度 71、无 `+/ ` 字符，并把它放进 httpx 请求头用 MockTransport 逐字读回比对。

## 错误码表

| HTTP | code | 触发场景 |
| --- | --- | --- |
| 401 | `UNAUTHENTICATED` | 缺少或无法识别的 `X-Staff-Token` |
| 401 | `PREVIEW_TOKEN_INVALID` | 预览令牌格式或签名不正确 |
| 401 | `PREVIEW_TOKEN_EXPIRED` | 预览令牌已过期 |
| 401 | `PREVIEW_TTL_TOO_LONG` | 令牌 `exp - iat > 1800s`：校验端拒绝任何有效期超过 30 分钟的令牌（1800 秒整允许） |
| 401 | `PREVIEW_TOKEN_NOT_YET_VALID` | 令牌 `iat` 晚于校验方当前时间 5 秒以上（时钟偏差容差外） |
| 401 | `PREVIEW_SECRET_UNKNOWN` | 令牌 `kid` 不在 `PREVIEW_SECRETS`/默认映射中（密钥已退役或配置缺失） |
| 403 | `PERMISSION_DENIED` | 角色缺少所需权限 |
| 401 | `PREVIEW_TOKEN_SCOPE_MISMATCH` | 令牌 payload 的 `pid` 与请求页面不一致：令牌只能读签发时绑定的那一个页面 |
| 404 | `PAGE_NOT_FOUND` | 页面不存在（或属于其他组织，按不存在处理） |
| 404 | `PAGE_NOT_PUBLISHED` | 页面没有已发布版本（草稿/送审稿），预览与线上读取均不泄露 |
| 404 | `REVISION_NOT_FOUND` | rollback 的目标 version 不是已发布版本（`detail.version` + `detail.published_versions`） |
| 409 | `VERSION_CONFLICT` | 乐观锁冲突（`detail.conflict_type="version"`）：请求体 `version` 与当前版本不一致，附 `current_version`、`expected_version` |
| 409 | `INVALID_STATE` | 状态机冲突（`detail.conflict_type="state"`）：版本一致但当前状态不允许该操作，如对 draft 直接 approve、重复重新生成，附 `current_status` |
| 429 | `PREVIEW_RATE_LIMITED` | 同一页面本分钟预览超过 60 次（DB 级限流，按页聚合，与令牌无关） |
| 409 | `SLUG_TAKEN` | 同站点内 slug 已被占用 |
| 422 | `MEDIA_NOT_FOUND` | 区块引用的素材不存在或不属于该站点 |
| 422 | `VALIDATION_ERROR` | 请求体字段不合法（`detail.errors`） |
| 422 | `REJECT_REASON_REQUIRED` | reject 未提供理由 |
| 422 | `PREVIEW_TTL_INVALID` | `ttl_seconds` 小于 1 秒或不是数字（允许小数秒） |
| 400 | `PREVIEW_TTL_TOO_LONG` | 签发端业务规则拒绝：`ttl_seconds > 1800`（1800 秒整允许，1801 起拒绝），附 `max_seconds=1800`；这是业务规则而非语法错误，422 留给 schema 校验 |

## 测试

```bash
python -m pip install -r requirements-dev.txt
# POSIX
export TEST_DATABASE_URL=postgresql+psycopg://...
# PowerShell
$env:TEST_DATABASE_URL = "postgresql+psycopg://..."
python -m pytest -q
```

套件在 `TEST_DATABASE_URL` 指向的实例上新建一次性 schema（`cms_ci_<8hex>`）、跑迁移、用例结束后经守卫执行单条
`DROP SCHEMA ... CASCADE`，不会碰默认 schema 的任何表。**绝不在生产 DSN 上跑**：必须显式设置 `TEST_DATABASE_URL`，
且清理目标必须匹配 `^cms_ci_[0-9a-f]{8}$`，否则 `tests/test_policy_offline.py::test_cleanup_guard_*` 与运行时守卫都会拒绝。
覆盖五条验收条款、状态机、区块校验、权限与 webhook 失败重试；其中预览令牌的有效期边界（1799/1800 放行、1801 拒绝）
与 5 秒超前容差、revalidate 的 nonce 一次性消费与 5 秒时间戳容差均有独立用例。

完全离线的验收回归（不连数据库、不出网，用 `dependency_overrides` 注入内存 FakeSession）：

```bash
python -m pytest -q tests/test_acceptance_offline.py
```

预期：`4 passed`，退出码 0。四个用例分别覆盖 draft 直接 approve 的 409、陈旧 version 的 409、TTL 1800/1801 边界、以及发布后 webhook 收到 `{event,path,version,ts}` 且签名可复算。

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
`alembic upgrade head`（对一次性 schema）、起 uvicorn、起本地 webhook 接收器、跑完 15 项断言后清理 schema，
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
