"""Authentication, salted PBKDF2 password hashing, HttpOnly cookie sessions, CSRF protection, and RBAC."""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import HTTPException, Request, Response
from sqlalchemy import Engine, delete, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from src.crm.tenancy import resolve_request_tenant
from src.db.schema import crm_sessions, crm_users, login_attempts

SESSION_COOKIE_NAME = "dd_crm_session"
CSRF_HEADER_NAME = "x-csrf-token"
PBKDF2_ITERS = 310_000
SESSION_TTL_HOURS = 24 * 7
MAX_LOGIN_FAILS = 5
LOCKOUT_MINUTES = 5

COMMON_WEAK_PASSWORDS = frozenset({
    "password", "password123", "12345678", "admin123", "changeme",
    "denialsdoctor", "dharmasolutions", "qwerty123", "letmein123",
})


def validate_password_strength(password: str) -> tuple[bool, str]:
    """Enforce strong admin/employee password rules (min 12 chars, mixed classes)."""
    pw = password or ""
    if len(pw) < 12:
        return False, "Password must be at least 12 characters long."
    if pw.lower().strip() in COMMON_WEAK_PASSWORDS:
        return False, "Password is too common; choose a stronger passphrase."
    has_upper = any(c.isupper() for c in pw)
    has_lower = any(c.islower() for c in pw)
    has_digit = any(c.isdigit() for c in pw)
    has_sym = any(not c.isalnum() for c in pw)
    classes = sum((has_upper, has_lower, has_digit, has_sym))
    if classes < 3:
        return False, "Password must include at least 3 of: uppercase letters, lowercase letters, digits, symbols."
    return True, "ok"


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERS)
    return (
        f"pbkdf2_sha256${PBKDF2_ITERS}$"
        f"{base64.b64encode(salt).decode('ascii')}$"
        f"{base64.b64encode(digest).decode('ascii')}"
    )


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        alg, iters_s, salt_b64, digest_b64 = (stored_hash or "").split("$", 3)
        if alg != "pbkdf2_sha256":
            return False
        iters = int(iters_s)
        salt = base64.b64decode(salt_b64.encode("ascii"))
        expected = base64.b64decode(digest_b64.encode("ascii"))
        calc = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iters)
        return hmac.compare_digest(calc, expected)
    except Exception:
        return False


def count_users(engine: Engine) -> int:
    with engine.connect() as conn:
        return int(conn.execute(select(func.count()).select_from(crm_users)).scalar() or 0)


def create_user(
    engine: Engine,
    *,
    email: str,
    full_name: str,
    password: str,
    role: str = "employee",
    allowed_tenants: list[str] | None = None,
) -> dict[str, Any]:
    clean_email = (email or "").strip().lower()
    if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", clean_email):
        raise HTTPException(status_code=400, detail="Valid email address is required.")
    ok, msg = validate_password_strength(password)
    if not ok:
        raise HTTPException(status_code=400, detail=msg)
    clean_role = (role or "employee").strip().lower()
    if clean_role not in ("owner", "manager", "employee"):
        raise HTTPException(status_code=400, detail="Role must be owner, manager, or employee.")

    tenants_list = allowed_tenants if allowed_tenants is not None else (
        ["denialsdoctor", "dharmasolutions"] if clean_role == "owner" else ["denialsdoctor"]
    )
    pw_hash = hash_password(password)
    with engine.begin() as conn:
        existing = conn.execute(select(crm_users.c.id).where(crm_users.c.email == clean_email)).scalar_one_or_none()
        if existing is not None:
            raise HTTPException(status_code=409, detail="An account with this email already exists.")
        row = conn.execute(
            crm_users.insert()
            .values(
                email=clean_email,
                full_name=(full_name or clean_email.split("@")[0]).strip(),
                role=clean_role,
                allowed_tenants_json=tenants_list,
                password_hash=pw_hash,
                is_active=True,
            )
            .returning(crm_users.c.id, crm_users.c.email, crm_users.c.full_name, crm_users.c.role, crm_users.c.allowed_tenants_json)
        ).mappings().first()
    return dict(row)


def _check_rate_limit(engine: Engine, key: str, now: datetime) -> None:
    with engine.connect() as conn:
        row = conn.execute(select(login_attempts).where(login_attempts.c.attempt_key == key)).mappings().first()
    if not row:
        return
    locked_until = row.get("locked_until")
    if locked_until and locked_until > now:
        mins = max(1, int((locked_until - now).total_seconds() // 60) + 1)
        raise HTTPException(status_code=429, detail=f"Too many failed login attempts. Try again in {mins} minute(s).")


def _record_login_failure(engine: Engine, key: str, now: datetime) -> None:
    with engine.begin() as conn:
        row = conn.execute(select(login_attempts).where(login_attempts.c.attempt_key == key)).mappings().first()
        if not row or (now - row["window_started_at"]).total_seconds() > 900:
            conn.execute(
                pg_insert(login_attempts)
                .values(attempt_key=key, fail_count=1, window_started_at=now, locked_until=None)
                .on_conflict_do_update(
                    index_elements=["attempt_key"],
                    set_={"fail_count": 1, "window_started_at": now, "locked_until": None},
                )
            )
            return
        new_cnt = int(row["fail_count"] or 0) + 1
        lock_dt = (now + timedelta(minutes=LOCKOUT_MINUTES)) if new_cnt >= MAX_LOGIN_FAILS else None
        conn.execute(
            login_attempts.update()
            .where(login_attempts.c.attempt_key == key)
            .values(fail_count=new_cnt, locked_until=lock_dt)
        )


def _clear_login_failures(engine: Engine, key: str) -> None:
    with engine.begin() as conn:
        conn.execute(delete(login_attempts).where(login_attempts.c.attempt_key == key))


def authenticate_user(
    engine: Engine,
    *,
    email: str,
    password: str,
    active_tenant: str,
    host: str,
    client_ip: str = "",
) -> tuple[dict[str, Any], dict[str, Any]]:
    clean_email = (email or "").strip().lower()
    now = datetime.now(timezone.utc)
    rate_key = f"{clean_email}|{client_ip}"
    _check_rate_limit(engine, rate_key, now)

    with engine.connect() as conn:
        user = conn.execute(select(crm_users).where(crm_users.c.email == clean_email)).mappings().first()
    if not user or not user["is_active"] or not verify_password(password, user["password_hash"]):
        _record_login_failure(engine, rate_key, now)
        raise HTTPException(status_code=401, detail="Invalid email or password.")

    allowed = list(user.get("allowed_tenants_json") or [])
    if "*" not in allowed and active_tenant not in allowed:
        raise HTTPException(
            status_code=403,
            detail="Your account does not have permission for this business profile subdomain.",
        )

    _clear_login_failures(engine, rate_key)
    sid = secrets.token_urlsafe(32)
    csrf = secrets.token_urlsafe(24)
    exp = now + timedelta(hours=SESSION_TTL_HOURS)

    with engine.begin() as conn:
        conn.execute(
            crm_sessions.insert().values(
                session_id=sid,
                user_id=user["id"],
                csrf_token=csrf,
                issued_host=host,
                expires_at=exp,
            )
        )
        conn.execute(crm_users.update().where(crm_users.c.id == user["id"]).values(last_login_at=now))

    user_info = {
        "id": int(user["id"]),
        "email": user["email"],
        "full_name": user["full_name"],
        "role": user["role"],
        "allowed_tenants": allowed,
    }
    session_info = {"session_id": sid, "csrf_token": csrf, "expires_at": exp}
    return user_info, session_info


def set_session_cookie(response: Response, request: Request, session_id: str, expires_at: datetime) -> None:
    proto = (request.headers.get("x-forwarded-proto") or request.url.scheme or "http").lower()
    force_https = (os.getenv("FORCE_HTTPS_COOKIES") or "false").strip().lower() == "true"
    is_secure = proto == "https" or force_https
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=session_id,
        httponly=True,
        samesite="lax",
        secure=is_secure,
        path="/",
        expires=expires_at,
    )


def revoke_session(engine: Engine, session_id: str) -> None:
    if not session_id:
        return
    with engine.begin() as conn:
        conn.execute(delete(crm_sessions).where(crm_sessions.c.session_id == session_id))


def get_current_user_or_none(request: Request) -> dict[str, Any] | None:
    engine = request.app.state.engine
    sid = (request.cookies.get(SESSION_COOKIE_NAME) or "").strip()
    if not sid:
        return None
    now = datetime.now(timezone.utc)
    with engine.connect() as conn:
        sess = conn.execute(select(crm_sessions).where(crm_sessions.c.session_id == sid)).mappings().first()
        if not sess or sess["expires_at"] <= now:
            return None
        user = conn.execute(select(crm_users).where(crm_users.c.id == sess["user_id"])).mappings().first()
    if not user or not user["is_active"]:
        return None

    return {
        "id": int(user["id"]),
        "email": user["email"],
        "full_name": user["full_name"],
        "role": user["role"],
        "allowed_tenants": list(user.get("allowed_tenants_json") or []),
        "csrf_token": sess["csrf_token"],
        "session_id": sid,
        "issued_host": sess.get("issued_host") or "",
    }


def require_authenticated_user(request: Request, *, check_csrf: bool = True) -> dict[str, Any]:
    """Enforce session login, host profile permission, and CSRF token on mutations."""
    tenant_id, _host = resolve_request_tenant(request)
    user = get_current_user_or_none(request)
    if not user:
        raise HTTPException(status_code=401, detail="Login required to view CRM data.")

    allowed = user.get("allowed_tenants") or []
    if "*" not in allowed and tenant_id not in allowed:
        raise HTTPException(
            status_code=403,
            detail="Your account is not permitted to access this business profile.",
        )

    if check_csrf and request.method.upper() in ("POST", "PUT", "PATCH", "DELETE"):
        hdr_csrf = (request.headers.get(CSRF_HEADER_NAME) or "").strip()
        if not hdr_csrf or not hmac.compare_digest(hdr_csrf, user["csrf_token"]):
            raise HTTPException(status_code=403, detail="Invalid or missing CSRF security token.")
    return user


def require_owner_role(user: dict[str, Any]) -> None:
    if (user.get("role") or "").lower() not in ("owner", "manager"):
        raise HTTPException(status_code=403, detail="Owner or manager approval permission required.")
