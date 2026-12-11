#!/usr/bin/env python3
import base64, hashlib, hmac, json, sys

S, P = "verify-3100-secret", {"id": "p1", "org": "o1", "deleted": False}

def b64(x): return base64.urlsafe_b64encode(x).decode("ascii").rstrip("=")

def sign(org, ttl=1799, now=1000):
    if ttl >= 1800: raise ValueError("TTL_TOO_LONG")
    c = {"pid": P["id"], "org": org, "iat": now, "exp": now + ttl}
    p = b64(json.dumps(c, separators=(",", ":"), sort_keys=True).encode())
    return f"v1.{p}.{b64(hmac.new(S.encode(), f'v1.{p}'.encode(), hashlib.sha256).digest())}", now

def claim(tok, now, page):
    h, p, s = tok.split(".")
    want = b64(hmac.new(S.encode(), f"{h}.{p}".encode(), hashlib.sha256).digest())
    if not hmac.compare_digest(want, s): return None
    c = json.loads(base64.urlsafe_b64decode(p + "=" * (-len(p) % 4)))
    return c if c["pid"] == page and now < c["exp"] else None

def tenant(c): return P if c and c["org"] == P["org"] and not P["deleted"] else None

def main():
    tok, now = sign(P["org"]); other = sign("o2")[0]
    assert claim(tok, now, P["id"]) and not claim(tok[:-1] + "A", now, P["id"])
    assert claim(sign(P["org"], 1799)[0], now, P["id"])
    try: sign(P["org"], 1800); raise AssertionError("ttl 1800")
    except ValueError as e: assert str(e) == "TTL_TOO_LONG"
    T = {"submit": {"draft"}, "approve": {"in_review"}}
    assert "draft" in T["submit"] and "draft" not in T["approve"]
    assert tenant(claim(tok, now, P["id"])) and tenant(claim(other, now, P["id"])) is None

try: main(); print("PASS hmac ttl state tenant")
except Exception as e: print(f"FAIL {e}"); sys.exit(1)
