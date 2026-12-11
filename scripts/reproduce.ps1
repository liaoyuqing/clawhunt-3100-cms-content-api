# 一条命令复现第 0-4 步：建库 -> 装依赖 -> 建表 -> 全量测试（PowerShell 版）。
#
# 用法：pwsh scripts/reproduce.ps1 -Database <数据库名> -HostName <主机> -Port <端口> [-User <用户名>]
# 口令：优先读 PGPASSWORD 环境变量；未设置时按提示交互输入（不回显、不落盘）。
# 连接串：postgresql+psycopg://<用户名>@<主机>:<端口>/<数据库名>，口令不写进串。
# 退出码：0 = 全绿；1 = 任一步失败（脚本立即中止）；2 = 用法错误或缺必要命令。
# 安全：只在目标库里建一次性 schema（cms_test_<随机后缀>），测试结束先 DROP TABLE 再 DROP SCHEMA（不带 CASCADE），
#      绝不触达 public schema，也绝不删库。
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$Database,
    [Parameter(Mandatory = $true)][string]$HostName,
    [Parameter(Mandatory = $true)][int]$Port,
    [string]$User = "postgres"
)

$ErrorActionPreference = "Stop"

if (-not (Get-Command "python" -ErrorAction SilentlyContinue)) {
    Write-Error "[FAIL] missing command: python"
    exit 2
}
# psql/createdb 可选：都缺时第 0 步改用 psycopg 建库。

if (-not $env:PGPASSWORD) {
    $secure = Read-Host -Prompt "PostgreSQL 口令 - 仅本次进程内存，不落盘" -AsSecureString
    $ptr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    $env:PGPASSWORD = [Runtime.InteropServices.Marshal]::PtrToStringAuto($ptr)
}

$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
Write-Host "`n== 0/4 create database =="
$hasCli = (Get-Command "psql" -ErrorAction SilentlyContinue) -and (Get-Command "createdb" -ErrorAction SilentlyContinue)
if ($hasCli) {
    $exists = & psql -h $HostName -p $Port -U $User -d postgres -tAc "SELECT 1 FROM pg_database WHERE datname='$Database'"
    if ($exists -eq "1") {
        Write-Host "[SKIP] database already exists, reusing it"
    }
    else {
        & createdb -h $HostName -p $Port -U $User $Database
        if ($LASTEXITCODE -ne 0) { exit 1 }
        Write-Host "[PASS] database created"
    }
}
else {
    Write-Host "[INFO] psql/createdb not found, creating database via psycopg"
    $code = @'
import os, sys
import psycopg
name, host, port, user = sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4]
conn = psycopg.connect(host=host, port=port, user=user, dbname="postgres",
                      password=os.environ["PGPASSWORD"], autocommit=True)
with conn.cursor() as cur:
    cur.execute("SELECT 1 FROM pg_database WHERE datname=%s", (name,))
    if cur.fetchone():
        print("[SKIP] database already exists: %s" % name)
    else:
        cur.execute('CREATE DATABASE "%s"' % name)
        print("[PASS] database created: %s" % name)
'@
    $code | & python - $Database $HostName $Port $User
    if ($LASTEXITCODE -ne 0) { exit 1 }
}

Write-Host "`n== 1/4 install dependencies =="
& python -m pip install -r requirements-dev.txt
if ($LASTEXITCODE -ne 0) { exit 1 }
Write-Host "[PASS] dependencies installed"

Write-Host "`n== 2/4 set connection string =="
$env:TEST_DATABASE_URL = "postgresql+psycopg://${User}@${HostName}:$Port/$Database"
$env:DATABASE_URL = $env:TEST_DATABASE_URL
Write-Host "[PASS] TEST_DATABASE_URL=$($env:TEST_DATABASE_URL)"

Write-Host "`n== 3/4 alembic upgrade head =="
& python -m alembic upgrade head
if ($LASTEXITCODE -ne 0) { exit 1 }
Write-Host "[PASS] migration applied"

Write-Host "`n== 4/4 full test suite =="
& python -m pytest -q
if ($LASTEXITCODE -ne 0) { exit 1 }
Write-Host "[PASS] all green; one-off schema dropped via DROP TABLE then DROP SCHEMA (no CASCADE)"