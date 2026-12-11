"""Manual-first AI Sales CRM Orchestrator: Trigger -> Context -> Router -> Guardrails -> Approval."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any

from fastapi import HTTPException
from sqlalchemy import Engine, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from src.crm.tenancy import enforce_record_ownership
from src.db.schema import (
    DEFAULT_TENANT_ID,
    DHARMA_TENANT_ID,
    app_settings,
    approval_requests,
    business_profiles,
    document_claims,
    lead_events,
    leads,
    profile_documents,
    tool_registry,
)

# Value-based PHI detector reused from pipeline rules (never triggers on job duty keywords alone)
_PHI_VALUE_RES = (
    re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),
    re.compile(r"\b(?:mrn|patient\s*id|member\s*id)\s*[:=#-]?\s*[a-z]*\d{5,}\b", re.I),
    re.compile(r"\b(?:dob|date\s+of\s+birth)\s*[:=]\s*\d{1,2}[/-]\d{1,2}[/-]\d{2,4}\b", re.I),
)


class TriggerType(str, Enum):
    SCHEDULE = "schedule"
    UPLOAD = "upload"
    NEW_LEAD = "new_lead"
    NEW_REPLY_LOG = "new_reply_log"
    TASK_DUE = "task_due"
    REPORT_DUE = "report_due"


class ApprovalType(str, Enum):
    ICP_CHANGE = "icp_change"
    PAID_TOOL = "paid_tool"
    DELETE_LEAD = "delete_lead"
    ENABLE_AUTOMATION = "enable_automation"
    PROFILE_SETTING_CHANGE = "profile_setting_change"
    EXTERNAL_REPORT_SEND = "external_report_send"


@dataclass
class ProfileContext:
    tenant_id: str
    subdomain: str
    status: str
    business_name: str
    profile: dict[str, Any]
    approved_claims: list[dict[str, Any]] = field(default_factory=list)
    settings: dict[str, Any] = field(default_factory=dict)


def load_profile_context(engine: Engine, tenant_id: str) -> ProfileContext:
    """Load strictly tenant-scoped Business Profile, approved claims, and settings."""
    with engine.connect() as conn:
        prof = conn.execute(select(business_profiles).where(business_profiles.c.tenant_id == tenant_id)).mappings().first()
        if not prof:
            raise HTTPException(status_code=404, detail="Business profile not found.")
        claims = [
            dict(r)
            for r in conn.execute(
                select(document_claims)
                .where(document_claims.c.tenant_id == tenant_id, document_claims.c.approved.is_(True))
                .order_by(document_claims.c.id.asc())
            ).mappings()
        ]
        settings_rows = {
            r["key"]: r["value_json"]
            for r in conn.execute(select(app_settings).where(app_settings.c.tenant_id == tenant_id)).mappings()
        }
    p_dict = dict(prof)
    return ProfileContext(
        tenant_id=tenant_id,
        subdomain=p_dict.get("subdomain") or "",
        status=p_dict.get("status") or "needs_business_info",
        business_name=p_dict.get("business_name") or tenant_id,
        profile=p_dict,
        approved_claims=claims,
        settings=settings_rows,
    )


def route_model_selection(task_kind: str) -> dict[str, str]:
    """Router stage: assign cheap/free model to classification, stronger model to reports, adapters to enrichment/research."""
    fast_model = (os.getenv("MODEL_ID") or "deepseek-chat").strip()
    report_model = (os.getenv("REPORT_MODEL_ID") or fast_model).strip()
    kind = (task_kind or "").strip().lower()
    if kind in ("classification", "gate_classify", "claim_extract"):
        return {"route": "fast_llm", "model": fast_model, "provider": (os.getenv("MODEL_PROVIDER") or "groq").strip()}
    if kind in ("daily_report", "icp_synthesis", "owner_summary"):
        return {"route": "strong_llm", "model": report_model, "provider": (os.getenv("MODEL_PROVIDER") or "groq").strip()}
    if kind in ("enrichment",):
        return {"route": "source_adapter", "model": "npi_website_http"}
    if kind in ("research",):
        return {"route": "web_github_search", "model": "github_api_v3"}
    return {"route": "deterministic", "model": "rule_engine"}


# ---------------------------------------------------------------------------
# Guardrails (non-bypassable manual-CRM enforcement)
# ---------------------------------------------------------------------------


def guardrail_block_automatic_outreach(action_name: str = "outreach") -> None:
    """Guardrail: hard-block any automated email sending, calling, DMs, or auto-posting."""
    raise HTTPException(
        status_code=403,
        detail=(
            f"Blocked by guardrail (no_automatic_outreach): '{action_name}' cannot execute automatically. "
            "Employees send messages or place calls manually and log the outcome inside the CRM."
        ),
    )


def guardrail_require_profile_ready(ctx: ProfileContext) -> None:
    """Prevent lead generation on blank profiles such as unconfigured Dharma Solutions."""
    if ctx.status != "active":
        msg = (
            f"{ctx.business_name} needs business information before lead generation can begin."
            if ctx.business_name
            else "This business profile needs business information before lead generation can begin."
        )
        raise HTTPException(status_code=400, detail=msg)


def guardrail_no_phi(text: str) -> None:
    """Reject text containing real patient identifiers (SSN, MRN IDs, or DOB values)."""
    val = str(text or "")
    for pat in _PHI_VALUE_RES:
        if pat.search(val):
            raise HTTPException(
                status_code=422,
                detail="Blocked by guardrail (no_patient_data): text appears to contain protected patient data.",
            )


def guardrail_validate_lead_evidence(*, source: str, quote: str, source_url: str) -> tuple[bool, str]:
    """Guardrail: no fabricated leads. Returns (has_evidence, enrichment_status)."""
    has_src = bool((source or "").strip())
    has_ev = bool((quote or "").strip() or (source_url or "").strip())
    if not has_src or not has_ev:
        return False, "needs_research"
    return True, "ready"


def guardrail_no_guessed_email(*, email: str, verdict: str) -> None:
    """Guardrail: reject explicitly guessed/fabricated email addresses."""
    v = (verdict or "").strip().lower()
    if email.strip() and v in ("guessed", "fabricated", "pattern_guess"):
        raise HTTPException(
            status_code=422,
            detail="Blocked by guardrail (no_guessed_emails): only public or verified email addresses are permitted.",
        )


def guardrail_no_cross_profile_text(text: str, active_tenant: str) -> bool:
    """Return False if text references the opposite business profile's brand/domain."""
    low = (text or "").lower()
    if not low:
        return True
    if active_tenant == DEFAULT_TENANT_ID and ("dharmasolutions" in low or "dharma solutions" in low):
        return False
    if active_tenant == DHARMA_TENANT_ID and ("denialsdoctor" in low or "denials doctor" in low):
        return False
    return True


def run_trigger_pipeline(
    engine: Engine,
    *,
    trigger: TriggerType,
    tenant_id: str,
    task_kind: str,
    actor: str = "system",
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Execute standard Trigger -> Context -> Router -> Guardrails metadata check cleanly."""
    ctx = load_profile_context(engine, tenant_id)
    enforce_record_ownership(ctx.tenant_id, tenant_id)
    routing = route_model_selection(task_kind)
    return {
        "trigger": trigger.value,
        "tenant_id": ctx.tenant_id,
        "profile_status": ctx.status,
        "route": routing,
        "actor": actor,
        "guardrails": {
            "automatic_outreach": False,
            "fabricated_leads": False,
            "guessed_emails": False,
            "phi_allowed": False,
            "cross_profile_leakage": False,
        },
        "payload_keys": sorted((payload or {}).keys()),
    }


# ---------------------------------------------------------------------------
# Approval Requests Workflow
# ---------------------------------------------------------------------------


def create_approval_request(
    engine: Engine,
    *,
    tenant_id: str,
    request_type: str,
    title: str,
    summary: str,
    payload: dict[str, Any] | None,
    requested_by: str,
) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    with engine.begin() as conn:
        row = conn.execute(
            approval_requests.insert()
            .values(
                tenant_id=tenant_id,
                request_type=request_type,
                title=title.strip(),
                summary=summary.strip(),
                payload_json=payload or {},
                requested_by=requested_by.strip() or "system",
                status="pending",
                created_at=now,
            )
            .returning(*approval_requests.c)
        ).mappings().first()
    res = dict(row)
    res["created_at"] = res["created_at"].isoformat() if res.get("created_at") else None
    return res


def decide_approval_request(
    engine: Engine,
    *,
    tenant_id: str,
    approval_id: int,
    decision: str,
    reviewed_by: str,
) -> dict[str, Any]:
    dec = (decision or "").strip().lower()
    if dec not in ("approved", "rejected"):
        raise HTTPException(status_code=400, detail="Approval decision must be 'approved' or 'rejected'.")
    now = datetime.now(timezone.utc)

    with engine.begin() as conn:
        req = conn.execute(
            select(approval_requests).where(
                approval_requests.c.id == approval_id,
                approval_requests.c.tenant_id == tenant_id,
            )
        ).mappings().first()
        if not req:
            raise HTTPException(status_code=404, detail="Approval request not found for this profile.")
        req_d = dict(req)
        if req_d["status"] != "pending":
            raise HTTPException(status_code=400, detail=f"Request is already {req_d['status']}.")

        rtype = req_d["request_type"]
        payload = dict(req_d.get("payload_json") or {})

        if dec == "approved":
            if rtype == ApprovalType.ICP_CHANGE.value:
                claim_ids = [int(x) for x in (payload.get("claim_ids") or []) if str(x).isdigit()]
                if claim_ids:
                    conn.execute(
                        document_claims.update()
                        .where(document_claims.c.tenant_id == tenant_id, document_claims.c.id.in_(claim_ids))
                        .values(approved=True, approved_by=reviewed_by)
                    )
                if payload.get("icp_rules"):
                    prof = conn.execute(
                        select(business_profiles).where(business_profiles.c.tenant_id == tenant_id)
                    ).mappings().first()
                    merged = dict(prof["icp_rules_json"] or {}) if prof else {}
                    merged.update(payload["icp_rules"])
                    merged["automation_enabled"] = False
                    ver = int((prof or {}).get("icp_version") or 1) + 1
                    conn.execute(
                        business_profiles.update()
                        .where(business_profiles.c.tenant_id == tenant_id)
                        .values(icp_rules_json=merged, icp_version=ver, updated_at=now)
                    )
            elif rtype == ApprovalType.PAID_TOOL.value and payload.get("tool_id"):
                conn.execute(
                    tool_registry.update()
                    .where(tool_registry.c.tenant_id == tenant_id, tool_registry.c.id == int(payload["tool_id"]))
                    .values(approval_status="approved")
                )
            elif rtype == ApprovalType.DELETE_LEAD.value and payload.get("signal_id"):
                sid = str(payload["signal_id"])
                conn.execute(
                    leads.update()
                    .where(leads.c.tenant_id == tenant_id, leads.c.signal_id == sid)
                    .values(stage="excluded", eligibility_tier="E", eligibility_reason=payload.get("reason") or "owner_approved_removal", suppressed=True, updated_at=now)
                )
                conn.execute(
                    pg_insert(lead_events)
                    .values(
                        tenant_id=tenant_id,
                        signal_id=sid,
                        event_type="excluded",
                        event_at=now,
                        summary=f"Owner approved lead exclusion ({payload.get('reason') or 'removed'})",
                        details_json=payload,
                        event_key=f"appr_del:{sid}:{approval_id}",
                    )
                    .on_conflict_do_nothing(index_elements=["tenant_id", "event_key"])
                )
            elif rtype == ApprovalType.ENABLE_AUTOMATION.value:
                # Future safety gate: even if requested, automation stays disabled unless deployment explicitly permits it
                raise HTTPException(
                    status_code=403,
                    detail="Automatic outreach remains locked off during the manual-first CRM stage.",
                )
            elif rtype == ApprovalType.PROFILE_SETTING_CHANGE.value and payload.get("key"):
                conn.execute(
                    pg_insert(app_settings)
                    .values(tenant_id=tenant_id, key=str(payload["key"]), value_json=payload.get("value") or {}, updated_at=now)
                    .on_conflict_do_update(
                        index_elements=["tenant_id", "key"],
                        set_={"value_json": payload.get("value") or {}, "updated_at": now},
                    )
                )

        conn.execute(
            approval_requests.update()
            .where(approval_requests.c.id == approval_id)
            .values(status=dec, reviewed_by=reviewed_by, reviewed_at=now)
        )
        updated = conn.execute(select(approval_requests).where(approval_requests.c.id == approval_id)).mappings().first()

    out = dict(updated)
    for k in ("created_at", "reviewed_at"):
        if out.get(k):
            out[k] = out[k].isoformat()
    return out
