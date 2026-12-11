"""Business Profile, Document Library, Traceable Claims, Website Parser & Document ICP endpoints."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from src.api.helpers import get_tenant_id
from src.crm.auth import require_authenticated_user, require_owner_role
from src.crm.documents import (
    analyze_business_website,
    list_profile_documents,
    propose_icp_from_docs,
    save_profile_document,
)
from src.db.schema import app_settings, business_profiles, document_claims, tenants

router = APIRouter(prefix="/api", tags=["profile_and_docs"])


class ProfilePatchRequest(BaseModel):
    business_name: str | None = None
    website_url: str | None = None
    offer: str | None = None
    services: str | None = None
    target_customers: str | None = None
    buyer_titles: str | None = None
    geography: str | None = None
    industries: str | None = None
    exclusions: str | None = None
    proof_case_studies: str | None = None
    pricing_model: str | None = None
    tone: str | None = None
    compliance_notes: str | None = None
    outreach_angles: str | None = None
    owner_notes: str | None = None
    logo_url: str | None = None


class AnalyzeWebsiteRequest(BaseModel):
    website_url: str


@router.get("/profile")
def get_business_profile(
    request: Request,
    current_user: dict[str, Any] = Depends(require_authenticated_user),
) -> dict[str, Any]:
    """Return full strictly scoped Business Profile with all 15 fields & status banner."""
    engine = request.app.state.engine
    tid = get_tenant_id(request)
    with engine.connect() as conn:
        row = conn.execute(select(business_profiles).where(business_profiles.c.tenant_id == tid)).mappings().first()
    if not row:
        raise HTTPException(status_code=404, detail="Business profile not found.")
    d = dict(row)
    if d.get("updated_at"):
        d["updated_at"] = d["updated_at"].isoformat()
    d["needs_business_info_message"] = (
        f"{d['business_name']} needs business information before lead generation can begin."
        if d.get("status") != "active"
        else ""
    )
    return {"profile": d, "automation_enabled": False}


@router.patch("/profile")
def update_business_profile(
    payload: ProfilePatchRequest,
    request: Request,
    current_user: dict[str, Any] = Depends(require_authenticated_user),
) -> dict[str, Any]:
    """Save profile fields; automatically marks profile active once core business info is populated."""
    require_owner_role(current_user)
    engine = request.app.state.engine
    tid = get_tenant_id(request)
    now = datetime.now(timezone.utc)

    updates = {k: v.strip() for k, v in payload.model_dump(exclude_none=True).items()}
    with engine.begin() as conn:
        existing = conn.execute(select(business_profiles).where(business_profiles.c.tenant_id == tid)).mappings().first()
        if not existing:
            raise HTTPException(status_code=404, detail="Business profile not found.")
        merged = {**dict(existing), **updates}
        has_core = bool(
            (merged.get("business_name") or "").strip()
            and (merged.get("offer") or "").strip()
            and (merged.get("services") or "").strip()
            and (merged.get("target_customers") or "").strip()
        )
        new_status = "active" if has_core else "needs_business_info"
        updates["status"] = new_status
        updates["updated_at"] = now
        conn.execute(business_profiles.update().where(business_profiles.c.tenant_id == tid).values(**updates))
        conn.execute(tenants.update().where(tenants.c.tenant_id == tid).values(status=new_status, name=merged.get("business_name") or tid))
        if has_core:
            conn.execute(
                pg_insert(app_settings)
                .values(tenant_id=tid, key="global_paused", value_json={"paused": False, "reason": ""}, updated_at=now)
                .on_conflict_do_update(
                    index_elements=["tenant_id", "key"],
                    set_={"value_json": {"paused": False, "reason": ""}, "updated_at": now},
                )
            )
    return get_business_profile(request, current_user)


@router.post("/profile/analyze-website")
def parse_website_for_profile(
    payload: AnalyzeWebsiteRequest,
    request: Request,
    current_user: dict[str, Any] = Depends(require_authenticated_user),
) -> dict[str, Any]:
    _ = get_tenant_id(request)
    return analyze_business_website(payload.website_url)


@router.post("/profile/propose-icp")
def create_icp_proposal(
    request: Request,
    current_user: dict[str, Any] = Depends(require_authenticated_user),
) -> dict[str, Any]:
    tid = get_tenant_id(request)
    req_row = propose_icp_from_docs(
        request.app.state.engine,
        tenant_id=tid,
        requested_by=current_user.get("full_name") or current_user.get("email") or "operator",
    )
    return {"status": "approval_queued", "approval": req_row}


@router.get("/documents")
def api_list_documents(
    request: Request,
    current_user: dict[str, Any] = Depends(require_authenticated_user),
) -> dict[str, Any]:
    tid = get_tenant_id(request)
    items = list_profile_documents(request.app.state.engine, tid)
    return {"tenant_id": tid, "total": len(items), "items": items}


@router.post("/documents/upload")
async def api_upload_document(
    request: Request,
    file: UploadFile = File(...),
    doc_category: str = Form(default="other"),
    notes: str = Form(default=""),
    current_user: dict[str, Any] = Depends(require_authenticated_user),
) -> dict[str, Any]:
    tid = get_tenant_id(request)
    raw_bytes = await file.read()
    doc = save_profile_document(
        request.app.state.engine,
        tenant_id=tid,
        filename=file.filename or "document.txt",
        content=raw_bytes,
        doc_category=doc_category,
        mime_type=file.content_type or "application/octet-stream",
        uploaded_by=current_user.get("full_name") or current_user.get("email") or "operator",
        notes=notes,
        base_data_dir=getattr(request.app.state, "data_dir", None),
    )
    return {"status": "uploaded", "document": doc}


@router.post("/documents/claims/{claim_id}/approve")
def api_approve_claim(
    claim_id: int,
    request: Request,
    current_user: dict[str, Any] = Depends(require_authenticated_user),
) -> dict[str, Any]:
    require_owner_role(current_user)
    tid = get_tenant_id(request)
    approver = current_user.get("full_name") or current_user.get("email") or "owner"
    with request.app.state.engine.begin() as conn:
        row = conn.execute(
            select(document_claims).where(document_claims.c.id == claim_id, document_claims.c.tenant_id == tid)
        ).mappings().first()
        if not row:
            raise HTTPException(status_code=404, detail="Claim not found in this profile.")
        conn.execute(
            document_claims.update()
            .where(document_claims.c.id == claim_id, document_claims.c.tenant_id == tid)
            .values(approved=True, approved_by=approver)
        )
    return {"status": "approved", "claim_id": claim_id, "approved_by": approver}
