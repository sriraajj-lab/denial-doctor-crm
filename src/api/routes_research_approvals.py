"""Research Agent, Tool Intelligence Registry, Approvals Queue & Hosting/Subdomain Diagnostics."""
from __future__ import annotations

import os
from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from sqlalchemy import select

from src.api.helpers import get_tenant_id
from src.crm.auth import require_authenticated_user, require_owner_role
from src.crm.orchestrator import decide_approval_request
from src.crm.research import RESEARCH_CATEGORIES, add_tool_registry_item, run_research_discovery
from src.db.schema import approval_requests, business_profiles, tool_registry

router = APIRouter(prefix="/api", tags=["research_and_approvals"])


class DiscoverRequest(BaseModel):
    query: str = "lead enrichment OR email verifier"
    category: str = "github_repos"
    allow_live_github: bool = False


class AddToolRequest(BaseModel):
    name: str
    category: str = "apis"
    source_url: str = ""
    classification: str = "test_later"
    gap_filled: str = ""
    duplicates_current: str = ""
    setup_cost: str = "$0"
    monthly_cost: str = "$0"
    maintenance_risk: str = "medium"
    compliance_risk: str = "low"
    expected_improvement: str = ""
    notes: str = ""


class DecideApprovalBody(BaseModel):
    decision: str  # approved | rejected


@router.get("/research/tools")
def list_tools_and_categories(
    request: Request,
    current_user: dict[str, Any] = Depends(require_authenticated_user),
) -> dict[str, Any]:
    tid = get_tenant_id(request)
    with request.app.state.engine.connect() as conn:
        rows = [
            dict(r)
            for r in conn.execute(
                select(tool_registry).where(tool_registry.c.tenant_id == tid).order_by(tool_registry.c.id.desc())
            ).mappings()
        ]
    for r in rows:
        if r.get("created_at"):
            r["created_at"] = r["created_at"].isoformat()
    return {
        "tenant_id": tid,
        "categories": list(RESEARCH_CATEGORIES),
        "total": len(rows),
        "items": rows,
    }


@router.post("/research/discover")
def discover_tools(
    payload: DiscoverRequest,
    request: Request,
    current_user: dict[str, Any] = Depends(require_authenticated_user),
) -> dict[str, Any]:
    tid = get_tenant_id(request)
    items = run_research_discovery(
        request.app.state.engine,
        tenant_id=tid,
        query=payload.query,
        category=payload.category,
        allow_live_github=payload.allow_live_github,
    )
    return {"status": "completed", "new_candidates": len(items), "items": items}


@router.post("/research/tools")
def add_tool_entry(
    payload: AddToolRequest,
    request: Request,
    current_user: dict[str, Any] = Depends(require_authenticated_user),
) -> dict[str, Any]:
    tid = get_tenant_id(request)
    item = add_tool_registry_item(
        request.app.state.engine,
        tenant_id=tid,
        payload=payload.model_dump(),
        requested_by=current_user.get("full_name") or current_user["email"],
    )
    return {"status": "added", "tool": item}


@router.get("/approvals")
def list_approvals(
    request: Request,
    status: str = "all",
    current_user: dict[str, Any] = Depends(require_authenticated_user),
) -> dict[str, Any]:
    tid = get_tenant_id(request)
    with request.app.state.engine.connect() as conn:
        q = select(approval_requests).where(approval_requests.c.tenant_id == tid).order_by(approval_requests.c.created_at.desc())
        if status in ("pending", "approved", "rejected"):
            q = q.where(approval_requests.c.status == status)
        rows = [dict(r) for r in conn.execute(q).mappings()]
    for r in rows:
        for dk in ("created_at", "reviewed_at"):
            if r.get(dk):
                r[dk] = r[dk].isoformat()
    return {"tenant_id": tid, "total": len(rows), "items": rows}


@router.post("/approvals/{approval_id}/decide")
def decide_approval(
    approval_id: int,
    payload: DecideApprovalBody,
    request: Request,
    current_user: dict[str, Any] = Depends(require_authenticated_user),
) -> dict[str, Any]:
    require_owner_role(current_user)
    tid = get_tenant_id(request)
    row = decide_approval_request(
        request.app.state.engine,
        tenant_id=tid,
        approval_id=approval_id,
        decision=payload.decision,
        reviewed_by=current_user.get("full_name") or current_user["email"],
    )
    return {"status": row["status"], "approval": row}


@router.get("/hosting")
def get_hosting_status(
    request: Request,
    current_user: dict[str, Any] = Depends(require_authenticated_user),
) -> dict[str, Any]:
    """Deployment / Hosting Settings view: host isolation rules, DNS targets & automation locks."""
    tid = get_tenant_id(request)
    with request.app.state.engine.connect() as conn:
        prof = conn.execute(select(business_profiles).where(business_profiles.c.tenant_id == tid)).mappings().first()
    bound_sub = (prof or {}).get("subdomain") or f"crm.{tid}.com"
    vps_target = (os.getenv("CRM_VPS_PUBLIC_IP") or "").strip() or "Server IP pending VPS provisioning"
    return {
        "active_profile": tid,
        "bound_subdomain": bound_sub,
        "security_posture": {
            "https_only_production": True,
            "login_required": True,
            "csrf_protection": True,
            "host_isolation_enforced_server_side": True,
            "cross_profile_query_param_blocked": True,
            "automation_locked_off": True,
            "strict_host_routing_env": (os.getenv("STRICT_HOST_ROUTING") or "false").strip().lower() == "true",
        },
        "storage_isolation": {
            "documents_dir": f"data/profiles/{tid}/documents",
            "logs_dir": f"data/profiles/{tid}/logs",
            "reports_dir": f"data/profiles/{tid}/reports",
        },
        "dns_records_needed": [
            {"host": bound_sub, "type": "A or CNAME", "target": vps_target, "status": "Pending owner DNS approval"},
        ],
    }
