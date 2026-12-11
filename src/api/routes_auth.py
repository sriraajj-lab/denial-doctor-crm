"""Authentication, initial owner bootstrap, session login/logout, CSRF & employee user management."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel
from sqlalchemy import select

from src.crm.auth import (
    SESSION_COOKIE_NAME,
    authenticate_user,
    count_users,
    create_user,
    get_current_user_or_none,
    require_authenticated_user,
    require_owner_role,
    revoke_session,
    set_session_cookie,
)
from src.crm.tenancy import resolve_request_tenant
from src.db.schema import business_profiles, crm_users

router = APIRouter(prefix="/api", tags=["auth"])


class BootstrapRequest(BaseModel):
    email: str
    full_name: str
    password: str


class LoginRequest(BaseModel):
    email: str
    password: str


class CreateUserRequest(BaseModel):
    email: str
    full_name: str
    password: str
    role: str = "employee"
    allowed_tenants: list[str] | None = None


def _public_profile_banner(engine: Any, tenant_id: str) -> dict[str, Any]:
    with engine.connect() as conn:
        prof = conn.execute(
            select(
                business_profiles.c.tenant_id,
                business_profiles.c.subdomain,
                business_profiles.c.status,
                business_profiles.c.business_name,
            ).where(business_profiles.c.tenant_id == tenant_id)
        ).mappings().first()
    if not prof:
        return {
            "tenant_id": tenant_id,
            "subdomain": "",
            "status": "needs_business_info",
            "business_name": tenant_id,
            "needs_business_info_message": f"{tenant_id} needs business information before lead generation can begin.",
        }
    d = dict(prof)
    d["needs_business_info_message"] = (
        f"{d['business_name']} needs business information before lead generation can begin."
        if d["status"] != "active"
        else ""
    )
    return d


@router.get("/auth/me")
def auth_me(request: Request) -> dict[str, Any]:
    """Return host profile branding plus current session & CSRF token (never exposes secrets or leads)."""
    tenant_id, resolved_host = resolve_request_tenant(request)
    engine = request.app.state.engine
    needs_bootstrap = count_users(engine) == 0
    profile_banner = _public_profile_banner(engine, tenant_id)
    user = get_current_user_or_none(request)
    if not user:
        return {
            "authenticated": False,
            "needs_bootstrap": needs_bootstrap,
            "host": resolved_host,
            "profile": profile_banner,
            "user": None,
            "csrf_token": "",
        }
    allowed = user.get("allowed_tenants") or []
    if "*" not in allowed and tenant_id not in allowed:
        return {
            "authenticated": False,
            "needs_bootstrap": False,
            "host": resolved_host,
            "profile": profile_banner,
            "user": None,
            "csrf_token": "",
            "access_denied_reason": "Account is not assigned to this profile subdomain.",
        }
    return {
        "authenticated": True,
        "needs_bootstrap": False,
        "host": resolved_host,
        "profile": profile_banner,
        "user": {
            "id": user["id"],
            "email": user["email"],
            "full_name": user["full_name"],
            "role": user["role"],
            "allowed_tenants": allowed,
        },
        "csrf_token": user["csrf_token"],
    }


@router.post("/auth/bootstrap")
def auth_bootstrap(payload: BootstrapRequest, request: Request, response: Response) -> dict[str, Any]:
    """One-time strong-password owner registration when zero users exist."""
    tenant_id, resolved_host = resolve_request_tenant(request)
    engine = request.app.state.engine
    if count_users(engine) > 0:
        raise HTTPException(status_code=403, detail="Initial admin account already exists. Please sign in.")
    user_rec = create_user(
        engine,
        email=payload.email,
        full_name=payload.full_name,
        password=payload.password,
        role="owner",
        allowed_tenants=["denialsdoctor", "dharmasolutions"],
    )
    user_info, sess = authenticate_user(
        engine,
        email=user_rec["email"],
        password=payload.password,
        active_tenant=tenant_id,
        host=resolved_host,
        client_ip=request.client.host if request.client else "",
    )
    set_session_cookie(response, request, sess["session_id"], sess["expires_at"])
    return {
        "authenticated": True,
        "user": user_info,
        "csrf_token": sess["csrf_token"],
        "profile": _public_profile_banner(engine, tenant_id),
    }


@router.post("/auth/login")
def auth_login(payload: LoginRequest, request: Request, response: Response) -> dict[str, Any]:
    tenant_id, resolved_host = resolve_request_tenant(request)
    engine = request.app.state.engine
    user_info, sess = authenticate_user(
        engine,
        email=payload.email,
        password=payload.password,
        active_tenant=tenant_id,
        host=resolved_host,
        client_ip=request.client.host if request.client else "",
    )
    set_session_cookie(response, request, sess["session_id"], sess["expires_at"])
    return {
        "authenticated": True,
        "user": user_info,
        "csrf_token": sess["csrf_token"],
        "profile": _public_profile_banner(engine, tenant_id),
    }


@router.post("/auth/logout")
def auth_logout(request: Request, response: Response) -> dict[str, Any]:
    sid = (request.cookies.get(SESSION_COOKIE_NAME) or "").strip()
    revoke_session(request.app.state.engine, sid)
    response.delete_cookie(SESSION_COOKIE_NAME, path="/")
    return {"authenticated": False, "logged_out": True}


@router.get("/users")
def list_users(request: Request, current_user: dict[str, Any] = Depends(require_authenticated_user)) -> dict[str, Any]:
    require_owner_role(current_user)
    tenant_id, _ = resolve_request_tenant(request)
    engine = request.app.state.engine
    with engine.connect() as conn:
        rows = [
            {
                "id": int(r["id"]),
                "email": r["email"],
                "full_name": r["full_name"],
                "role": r["role"],
                "allowed_tenants": list(r.get("allowed_tenants_json") or []),
                "is_active": bool(r["is_active"]),
            }
            for r in conn.execute(select(crm_users).order_by(crm_users.c.id.asc())).mappings()
            if "*" in (r.get("allowed_tenants_json") or []) or tenant_id in (r.get("allowed_tenants_json") or [])
        ]
    return {"items": rows, "tenant_id": tenant_id}


@router.post("/users")
def create_employee_user(
    payload: CreateUserRequest,
    request: Request,
    current_user: dict[str, Any] = Depends(require_authenticated_user),
) -> dict[str, Any]:
    require_owner_role(current_user)
    tenant_id, _ = resolve_request_tenant(request)
    allowed = payload.allowed_tenants if payload.allowed_tenants is not None else [tenant_id]
    if tenant_id not in allowed and "*" not in allowed:
        allowed.append(tenant_id)
    # Only owners can assign multi-profile accounts
    if current_user.get("role") != "owner":
        allowed = [tenant_id]
    rec = create_user(
        request.app.state.engine,
        email=payload.email,
        full_name=payload.full_name,
        password=payload.password,
        role=payload.role,
        allowed_tenants=allowed,
    )
    return {"status": "created", "user": rec}
