"""Who may come in. One token opens the control room, the API and the MCP tools."""
import hashlib
import ipaddress
import math
import os
import secrets
import time

from fastapi import HTTPException, Request

WRONG_KEYS = 10               # Somebody who tries this many different keys ...
WAIT_SECONDS = 15 * 60        # ... has to wait this long.
LONG_ENOUGH = 32              # Nobody guesses a key of this length. So the right one always opens, also while others from there have to wait.
ADDRESSES = 2_000             # as many are remembered

_wrong: dict[str, dict[bytes, float]] = {}      # address -> hashes of the wrong keys that were tried from there, and when
refused = {"keys": 0, "since": time.time()}     # all wrong keys since the server started


def address(request: Request) -> str:
    """Where a request comes from. On Render all of them arrive through Cloudflare, which writes the real address into a header.
    Anywhere else, a stranger could write that header himself."""
    given = request.headers.get("CF-Connecting-IP") if os.environ.get("RENDER") else None
    try:
        ip = ipaddress.ip_address(given or (request.client.host if request.client else ""))
    except ValueError:
        return "unknown"
    return str(ip) if ip.version == 4 else str(ipaddress.ip_network((ip, 64), strict=False))     # one home has that many addresses


def let_in(request: Request, given: str, right: bool, missing: str = "This key is not correct.", **more) -> None:
    """Raises 401 when the key is wrong, and 429 when somebody tries one key after another."""
    place, now = address(request), time.monotonic()
    tried = {key: at for key, at in _wrong.get(place, {}).items() if now - at < WAIT_SECONDS}
    if right and (len(given) >= LONG_ENOUGH or len(tried) < WRONG_KEYS):
        return
    if not given:
        raise HTTPException(401, missing, **more)
    refused["keys"] += 1
    if len(tried) >= WRONG_KEYS:
        wait = math.ceil(WAIT_SECONDS - (now - max(tried.values())))
        raise HTTPException(429, f"Too many wrong keys from your address. Try again in {math.ceil(wait / 60)} minutes.", headers={"Retry-After": str(wait)})
    tried[hashlib.sha256(given.encode()).digest()] = now        # the same old key in a forgotten browser tab counts once
    _wrong.pop(place, None)
    while len(_wrong) >= ADDRESSES:
        del _wrong[next(iter(_wrong))]
    _wrong[place] = tried
    raise HTTPException(401, "This key is not correct.", **more)


def bearer(request: Request) -> str:
    kind, _, key = request.headers.get("Authorization", "").partition(" ")
    return key.strip() if kind.lower() == "bearer" else ""


def token_matches(token: str) -> bool:
    """Constant-time comparison with MCP_AUTH_TOKEN. False when the server has no token."""
    expected = os.environ.get("MCP_AUTH_TOKEN", "")
    return bool(expected) and secrets.compare_digest(token.encode("utf-8"), expected.encode("utf-8"))


async def verify_token(request: Request) -> str:
    """Only the header counts. Addresses end up in logs and in the history of browsers, so a token in the address opens nothing."""
    if not os.environ.get("MCP_AUTH_TOKEN"):
        raise HTTPException(401, "MCP_AUTH_TOKEN is not set on the server, so nobody can sign in.")
    token = bearer(request)
    let_in(request, token, token_matches(token), "Send the token in the header: Authorization: Bearer YOUR_TOKEN")
    return token
