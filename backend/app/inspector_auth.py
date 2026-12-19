"""Серверная защита кабинета инспектора (/regulator и закрытые маршруты API).

По умолчанию закрыто (fail-closed / deny-by-default): пока не заданы валидные
переменные окружения INSPECTOR_AUTH_USER и INSPECTOR_AUTH_PASSWORD_HASH (или
INSPECTOR_AUTH_PASSWORD), закрытые маршруты возвращают 403 Forbidden.
При заданных учётных данных требуется HTTP Basic Auth (RFC 7617).
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import os
import secrets

from fastapi import HTTPException, Request, Response

REALM = "FairPrice Inspector"
PBKDF2_PREFIX = "pbkdf2_sha256"
MIN_PBKDF2_ITERATIONS = 100_000
DEFAULT_PBKDF2_ITERATIONS = 600_000
VALID_ROLES = ("admin", "senior_inspector", "inspector", "analyst")

_UNAUTHENTICATED_HEADERS = {
    "WWW-Authenticate": f'Basic realm="{REALM}", charset="UTF-8"',
    "Cache-Control": "no-store",
}


def hash_password(
    password: str,
    *,
    iterations: int = DEFAULT_PBKDF2_ITERATIONS,
    salt: str | None = None,
) -> str:
    """Формирует PBKDF2-SHA256 хэш в формате pbkdf2_sha256$<iter>$<salt>$<hex>."""
    if not password:
        raise ValueError("Пароль не должен быть пустым")
    if iterations < MIN_PBKDF2_ITERATIONS:
        raise ValueError(f"Число итераций должно быть не меньше {MIN_PBKDF2_ITERATIONS}")
    salt_val = secrets.token_hex(16) if salt is None else salt
    if not salt_val or "$" in salt_val:
        raise ValueError("Некорректная соль")
    digest = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt_val.encode("utf-8"),
        iterations,
    ).hex()
    return f"{PBKDF2_PREFIX}${iterations}${salt_val}${digest}"


def _parse_pbkdf2(encoded: str) -> tuple[int, str, str] | None:
    parts = encoded.split("$")
    if len(parts) != 4:
        return None
    prefix, iter_s, salt, digest_hex = parts
    if prefix != PBKDF2_PREFIX or not iter_s.isdigit() or not salt:
        return None
    iterations = int(iter_s)
    if iterations < MIN_PBKDF2_ITERATIONS or len(digest_hex) != 64:
        return None
    try:
        bytes.fromhex(digest_hex)
    except ValueError:
        return None
    return iterations, salt, digest_hex.lower()


def _verify_pbkdf2(password: str, encoded: str) -> bool:
    parsed = _parse_pbkdf2(encoded)
    if parsed is None:
        return False
    iterations, salt, digest_hex = parsed
    computed = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt.encode("utf-8"),
        iterations,
    ).hex()
    return hmac.compare_digest(computed, digest_hex)


def _configured_credentials() -> tuple[str, str | None, str | None] | None:
    user = os.getenv("INSPECTOR_AUTH_USER", "").strip()
    if not user:
        return None
    pwd_hash = os.getenv("INSPECTOR_AUTH_PASSWORD_HASH", "").strip()
    if pwd_hash:
        # При невалидном формате хэша не откатываемся к открытому доступу или plaintext.
        return (user, pwd_hash, None) if _parse_pbkdf2(pwd_hash) is not None else None
    pwd_plain = os.getenv("INSPECTOR_AUTH_PASSWORD", "")
    if pwd_plain:
        return (user, None, pwd_plain)
    return None


def open_demo_enabled() -> bool:
    """Явное включение открытого демо-доступа (INSPECTOR_AUTH_DISABLED=1). По умолчанию доступ закрыт (deny-by-default)."""
    return os.getenv("INSPECTOR_AUTH_DISABLED", "").strip() == "1"


def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=401,
        detail="Avtorizatsiya talab qilinadi.",
        headers=_UNAUTHENTICATED_HEADERS,
    )


def _configured_users() -> list[tuple[str, str | None, str | None, str]]:
    """Поддерживает как одиночный логин (INSPECTOR_AUTH_USER), так и мультиролевой INSPECTOR_USERS_JSON."""
    users: list[tuple[str, str | None, str | None, str]] = []
    raw_json = os.getenv("INSPECTOR_USERS_JSON", "").strip()
    if raw_json:
        try:
            parsed = json.loads(raw_json)
        except ValueError:
            return []
        if isinstance(parsed, list):
            for entry in parsed:
                if not isinstance(entry, dict):
                    continue
                u = str(entry.get("user") or "").strip()
                role = str(entry.get("role") or "inspector").strip().lower()
                if not u or role not in VALID_ROLES:
                    continue
                ph = str(entry.get("password_hash") or "").strip()
                pp = str(entry.get("password") or "")
                if ph:
                    if _parse_pbkdf2(ph) is not None:
                        users.append((u, ph, None, role))
                elif pp:
                    users.append((u, None, pp, role))
    single = _configured_credentials()
    if single is not None:
        users.append((single[0], single[1], single[2], "inspector"))
    return users


def require_inspector_auth(request: Request, response: Response) -> str:
    """FastAPI-зависимость для /regulator и закрытых инспекторских API."""
    if open_demo_enabled():
        request.state.inspector_user = "demo"
        request.state.inspector_role = "admin"
        response.headers["Cache-Control"] = "private, no-store"
        return "demo"
    users = _configured_users()
    if not users:
        raise HTTPException(
            status_code=403,
            detail="Inspektor kabineti yopiq: serverda kirish sozlamalari kiritilmagan.",
            headers={"Cache-Control": "no-store"},
        )

    auth_header = request.headers.get("authorization") or ""
    scheme, sep, token = auth_header.partition(" ")
    token = token.strip()
    if not sep or scheme.lower() != "basic" or not token:
        raise _unauthorized()

    try:
        raw = base64.b64decode(token.encode("ascii"), validate=True)
        decoded = raw.decode("utf-8")
    except (binascii.Error, UnicodeDecodeError, UnicodeEncodeError):
        raise _unauthorized() from None

    provided_user, colon, provided_pass = decoded.partition(":")
    if not colon:
        raise _unauthorized()

    matched_user: str | None = None
    matched_role: str | None = None
    for expected_user, pwd_hash, pwd_plain, role in users:
        user_ok = hmac.compare_digest(provided_user.encode("utf-8"), expected_user.encode("utf-8"))
        if pwd_hash is not None:
            pass_ok = _verify_pbkdf2(provided_pass, pwd_hash)
        else:
            pass_ok = hmac.compare_digest(provided_pass.encode("utf-8"), (pwd_plain or "").encode("utf-8"))
        if user_ok and pass_ok:
            matched_user, matched_role = expected_user, role
            break

    if matched_user is None:
        raise _unauthorized()

    request.state.inspector_user = matched_user
    request.state.inspector_role = matched_role or "inspector"
    response.headers["Cache-Control"] = "private, no-store"
    return matched_user


def require_inspector_role(*allowed_roles: str):
    """Зависимость для действий с ограничением по ролям (RBAC)."""
    def _dep(request: Request, response: Response) -> str:
        user = require_inspector_auth(request, response)
        role = getattr(request.state, "inspector_role", "inspector")
        if role not in allowed_roles and role != "admin":
            raise HTTPException(403, f"Ruxsat yetarli emas ({role} roli ushbu amal uchun yopiq).")
        return user
    return _dep
