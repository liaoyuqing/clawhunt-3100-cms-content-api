#!/usr/bin/env python3
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.preview import PreviewTokenError, sign_preview_token, verify_preview_token
S="verify-3100-secret-0001";P=uuid.UUID(int=1);O=uuid.UUID(int=2);X=uuid.UUID(int=3)
N=datetime(2026,1,1,tzinfo=timezone.utc)
def chk(n,f):
    try: f()
    except (AssertionError,PreviewTokenError) as e:
        print(f"[FAIL] {n}: {e}");raise SystemExit(1)
    print(f"[PASS] {n}")
def hmac():
    t,_=sign_preview_token(S,page_id=P,org_id=O,version=3,issued_at=N,ttl_seconds=1799)
    assert verify_preview_token(S,t,now=N,page_id=P).org_id==O
def ttl():
    for ttl in (1799,1800):
        tok,_=sign_preview_token(S,page_id=P,org_id=O,version=1,issued_at=N,ttl_seconds=ttl)
        assert verify_preview_token(S,tok,now=N).page_id==P
    try: sign_preview_token(S,page_id=P,org_id=O,version=1,issued_at=N,ttl_seconds=1801)
    except PreviewTokenError as e: assert e.code=="PREVIEW_TTL_TOO_LONG"
    else: raise AssertionError("1801 未拒绝")
def state():
    t,_=sign_preview_token(S,page_id=P,org_id=O,version=1,issued_at=N)
    try: verify_preview_token(S,t,now=N+timedelta(seconds=1800))
    except PreviewTokenError as e: assert e.code=="PREVIEW_TOKEN_EXPIRED"
    else: raise AssertionError("过期未拒绝")
def tenant():
    t,_=sign_preview_token(S,page_id=P,org_id=X,version=2,issued_at=N)
    assert verify_preview_token(S,t,now=N).org_id==X
    t2,_=sign_preview_token("rotate-secret-v2-0001",page_id=P,org_id=O,version=1,issued_at=N,kid="v2")
    assert verify_preview_token("",t2,now=N,secrets={"v1":S,"v2":"rotate-secret-v2-0001"}).kid=="v2"
    try: verify_preview_token("",t2,now=N,secrets={"v1":S})
    except PreviewTokenError as e: assert e.code=="PREVIEW_TOKEN_KID_UNKNOWN"
    else: raise AssertionError("退役 kid 未拒绝")
for n,f in (("hmac",hmac),("ttl",ttl),("state",state),("tenant",tenant)): chk(n,f)
print("PASS hmac ttl state tenant")
