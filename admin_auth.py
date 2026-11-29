"""Stateless HMAC-SHA256 admin session authentication + brute-force protection for Pizza Mahal."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from collections import defaultdict
from starlette.requests import Request

ADMIN_COOKIE_NAME = "pm_admin_session"
TOKEN_TTL_SECONDS = 60 * 60 * 12  # 12 hours
MAX_LOGIN_ATTEMPTS = 5
LOCKOUT_SECONDS = 15 * 60  # 15 minutes

_DEFAULT_SECRET = secrets.token_hex(32)
_FAILED_LOGINS: dict[str, list[float]] = defaultdict(list)


def get_admin_password() -> str:
    return os.getenv("PIZZA_MAHAL_ADMIN_PASSWORD", "PizzaMahal@2026")


def get_admin_route_path() -> str:
    raw = os.getenv("PIZZA_MAHAL_ADMIN_PATH", "/admin").strip()
    if not raw.startswith("/"):
        raw = "/" + raw
    return raw.rstrip("/") or "/admin"


def get_owner_key() -> str | None:
    val = os.getenv("PIZZA_MAHAL_OWNER_KEY", "").strip()
    return val or None


def _get_signing_key() -> bytes:
    secret = os.getenv("PIZZA_MAHAL_ADMIN_SECRET", _DEFAULT_SECRET)
    return secret.encode("utf-8")


def _client_ip(request: Request) -> str:
    xff = request.headers.get("x-forwarded-for")
    if xff:
        return xff.split(",")[0].strip()
    if request.client:
        return request.client.host
    return "unknown"


def is_rate_limited(request: Request) -> tuple[bool, int]:
    ip = _client_ip(request)
    now = time.time()
    recent = [ts for ts in _FAILED_LOGINS.get(ip, []) if now - ts < LOCKOUT_SECONDS]
    _FAILED_LOGINS[ip] = recent
    if len(recent) >= MAX_LOGIN_ATTEMPTS:
        retry_after = int(LOCKOUT_SECONDS - (now - recent[0]))
        return True, max(retry_after, 1)
    return False, 0


def record_failed_login(request: Request) -> None:
    ip = _client_ip(request)
    _FAILED_LOGINS[ip].append(time.time())


def clear_failed_logins(request: Request) -> None:
    _FAILED_LOGINS.pop(_client_ip(request), None)


def verify_password(candidate: str, owner_key: str = "") -> bool:
    expected = get_admin_password()
    pw_ok = hmac.compare_digest(candidate.encode("utf-8"), expected.encode("utf-8"))
    required_key = get_owner_key()
    if required_key:
        key_ok = hmac.compare_digest(owner_key.encode("utf-8"), required_key.encode("utf-8"))
        return pw_ok and key_ok
    return pw_ok


def create_session_token(username: str = "owner") -> str:
    payload = {
        "sub": username,
        "iat": int(time.time()),
        "exp": int(time.time()) + TOKEN_TTL_SECONDS,
    }
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    b64 = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    sig = hmac.new(_get_signing_key(), b64.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{b64}.{sig}"


def verify_session_token(token: str | None) -> dict | None:
    if not token or "." not in token:
        return None
    try:
        b64, sig = token.split(".", 1)
        expected_sig = hmac.new(
            _get_signing_key(), b64.encode("ascii"), hashlib.sha256
        ).hexdigest()
        if not hmac.compare_digest(sig, expected_sig):
            return None
        padded = b64 + "=" * (-len(b64) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded).decode("utf-8"))
        if int(payload.get("exp", 0)) < int(time.time()):
            return None
        return payload
    except Exception:
        return None


def extract_token(request: Request) -> str | None:
    auth_header = request.headers.get("authorization") or ""
    if auth_header.lower().startswith("bearer "):
        return auth_header[7:].strip()
    return request.cookies.get(ADMIN_COOKIE_NAME)


def is_authorized(request: Request) -> bool:
    return verify_session_token(extract_token(request)) is not None


def is_https_request(request: Request) -> bool:
    proto = request.headers.get("x-forwarded-proto", "")
    return proto.lower() == "https" or request.url.scheme == "https"
