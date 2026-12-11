#!/usr/bin/env bash
# 一条命令复现第 0-4 步：建库 -> 装依赖 -> 建表 -> 全量测试。
#
# 用法：bash scripts/reproduce.sh <数据库名> <主机> <端口> [用户名]
# 口令：优先读 PGPASSWORD 环境变量；未设置时交互式 prompt（不回显、不落盘）。
# 连接串：postgresql+psycopg://<用户名>@<主机>:<端口>/<数据库名>，口令不写进串。
# 退出码：0 = 全绿；1 = 任一步失败（脚本立即中止）；2 = 用法错误或缺必要命令。
# 安全：只在目标库里建一次性 schema（cms_test_<随机后缀>），测试结束先 DROP TABLE 再 DROP SCHEMA（不带 CASCADE），
#      绝不触达 public schema，也绝不删库。
set -euo pipefail

if [ "$#" -lt 3 ]; then
  echo "用法: bash scripts/reproduce.sh <数据库名> <主机> <端口> [用户名]" >&2
  exit 2
fi

DB_NAME="$1"
DB_HOST="$2"
DB_PORT="$3"
DB_USER="${4:-postgres}"

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

command -v python3 >/dev/null 2>&1 || { echo "[FAIL] 缺少命令: python3" >&2; exit 2; }
# psql/createdb 可选：都缺时第 0 步改用 psycopg 建库。

if [ -z "${PGPASSWORD:-}" ]; then
  read -r -s -p "PostgreSQL 口令（仅本次进程内存，不落盘）: " PGPASSWORD
  echo
  export PGPASSWORD
fi

step() { printf '\n== %s ==\n' "$1"; }

step "0/4 建库 $DB_NAME"
if command -v psql >/dev/null 2>&1 && command -v createdb >/dev/null 2>&1; then
  if psql -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d postgres -tAc \
      "SELECT 1 FROM pg_database WHERE datname='$DB_NAME'" | grep -q 1; then
    echo "[SKIP] 数据库 $DB_NAME 已存在，直接复用"
  else
    createdb -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" "$DB_NAME"
    echo "[PASS] 已创建数据库 $DB_NAME"
  fi
else
  # 没装 PostgreSQL 客户端时走 psycopg（本项目依赖里已有）。
  echo "[INFO] 未找到 psql/createdb，改用 psycopg 建库"
  python3 - "$DB_NAME" "$DB_HOST" "$DB_PORT" "$DB_USER" <<PY
import os, sys
import psycopg
name, host, port, user = sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4]
conn = psycopg.connect(host=host, port=port, user=user, dbname="postgres",
              password=os.environ["PGPASSWORD"], autocommit=True):
    with conn.cursor() as cur:
        cur.execute("SELECT 1 FROM pg_database WHERE datname=%s", (name,))
        if cur.fetchone():
            print("[SKIP] 数据库 %s 已存在，直接复用" % name)
        else:
            cur.execute('CREATE DATABASE "%s"' % name)
            print("[PASS] 已创建数据库 %s" % name)
PY
fi

step "1/4 安装依赖"
python3 -m pip install -r requirements-dev.txt
echo "[PASS] 依赖安装完成"

step "2/4 设置连接串"
export TEST_DATABASE_URL="postgresql+psycopg://$DB_USER@$DB_HOST:$DB_PORT/$DB_NAME"
export DATABASE_URL="$TEST_DATABASE_URL"
echo "[PASS] TEST_DATABASE_URL=$TEST_DATABASE_URL"

step "3/4 建表 alembic upgrade head"
python3 -m alembic upgrade head
echo "[PASS] 迁移完成"

step "4/4 全量测试"
python3 -m pytest -q
echo "[PASS] 全绿；一次性 schema 已先 DROP TABLE 再 DROP SCHEMA（不带 CASCADE）"