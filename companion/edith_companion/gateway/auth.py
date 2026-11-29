"""Companion tokens and request checks (L30, review SAF-7).

- `new_token()`: a random URL-safe token. Every `edith up` run makes one unless `--token` is
  given; the supervisor prints it in the banner and the companion writes it to
  `runs/<ts>/token` (mode 600, `write_token`), so local tools can read it.
- `token_ok(given, expected)`: constant-time compare; an empty token never matches.
- `bearer(request)`: the token of an `Authorization: Bearer <token>` header.
- `is_loopback(request)`: the peer is 127.0.0.0/8 or ::1.
- The WebSocket refuses any request with an `Origin` header (only browsers send one; the
  glasses, the emulator and the Python clients never do), so a web page cannot reach it.
"""

from __future__ import annotations

import hmac
import ipaddress
import os
import secrets
from pathlib import Path

from aiohttp import web

__all__ = ["new_token", "write_token", "token_ok", "bearer", "is_loopback", "TOKEN_FILE"]

TOKEN_FILE = "token"


def new_token() -> str:
    return secrets.token_urlsafe(18)


def write_token(run_dir: str | Path, token: str) -> Path:
    """Write `token` to `<run_dir>/token`, readable by the owner only (mode 600)."""
    d = Path(run_dir)
    d.mkdir(parents=True, exist_ok=True)
    path = d / TOKEN_FILE
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(token + "\n")
    os.chmod(path, 0o600)
    return path


def token_ok(given: str | None, expected: str | None) -> bool:
    if not given or not expected:
        return False
    return hmac.compare_digest(given.encode(), expected.encode())


def bearer(request: web.BaseRequest) -> str | None:
    h = request.headers.get("Authorization", "")
    scheme, _, tok = h.partition(" ")
    return tok.strip() or None if scheme.lower() == "bearer" else None


def is_loopback(request: web.BaseRequest) -> bool:
    try:
        return ipaddress.ip_address((request.remote or "").split("%")[0]).is_loopback
    except ValueError:
        return False
