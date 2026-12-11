"""Manual Outreach Workspace, Manual Email/Call/Social Logging, Manual Lead Creation & Automation Lock."""
from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from src.api.helpers import get_tenant_id, maybe_sync_csv, record_lead_event, smart_display_text
from src.common import compute_signal_strength
from src.crm.auth import require_authenticated_user
from src.crm.orchestrator import (
    guardrail_block_automatic_outreach,
    guardrail_no_guessed_email,
    guardrail_no_phi,
    guardrail_validate_lead_evidence,
)
from src.crm.quality import (
    inspect_post_log_quality,
    should_create_opportunity_from_call,
    should_create_opportunity_from_email,
    should_create_opportunity_from_social,
    validate_positive_reply_next_step,
    validate_task_closure,
)
from src.db.schema import (
    business_profiles,
    leads,
    manual_call_logs,
    manual_email_logs,
    manual_social_logs,
    opportunities,
    outreach_tasks,
)

router = APIRouter(prefix="/api", tags=["workspace"])

TASK_TABS = ("email", "call", "social", "research", "follow_up", "owner_review")


class ManualLeadCreateRequest(BaseModel):
    organisation: str
    website: str = ""
    location: str = ""
    city: str = ""
    state: str = ""
    specialty: str = ""
    source: str = ""
    source_url: str = ""
    signal_type: str = "MANUAL-SIGNAL"
    signal_date: str = ""
    quote: str = ""
    why_matches_icp: str = ""
    fit_score: int = 70
    phone: str = ""
    email: str = ""
    email_verdict: str = "unknown"
    contact_name: str = ""
    contact_title: str = ""
    social_profiles: dict[str, str] | None = None
    company_size: str = ""
    location_confidence: str = "medium"
    notes: str = ""
    assigned_employee: str = ""


class LeadEnrichmentPatchRequest(BaseModel):
    website: str | None = None
    phone: str | None = None
    email: str | None = None
    email_verdict: str | None = None
    contact_name: str | None = None
    contact_title: str | None = None
    social_profiles_json: dict[str, str] | None = None
    company_size: str | None = None
    location_confidence: str | None = None
    lead_notes: str | None = None
    source_evidence_extra: str | None = None
    icp_match_reason: str | None = None
    assigned_employee: str | None = None
    enrichment_status: str | None = None
    contactability_score: int | None = None
    next_action: str | None = None


class CreateTaskRequest(BaseModel):
    signal_id: str
    task_type: str = "call"
    why_now: str = ""
    suggested_action: str = ""
    script_draft: str = ""
    assigned_to: str = ""
    due_at: str = ""
    priority: str = "medium"


class CompleteTaskRequest(BaseModel):
    outcome: str = ""


class LogEmailRequest(BaseModel):
    signal_id: str
    contact_name: str = ""
    contact_email: str = ""
    email_type: str = "first_email"
    subject: str = ""
    message_or_template: str = ""
    sent_by: str = ""
    sent_at: str = ""
    outcome: str = "sent"
    reply_text: str = ""
    sentiment: str = ""
    next_step: str = ""


class LogCallRequest(BaseModel):
    signal_id: str
    number_called: str = ""
    called_by: str = ""
    called_at: str = ""
    outcome: str
    contact_name: str = ""
    contact_role: str = ""
    notes: str = ""
    callback_date: str = ""
    owner_takeover_needed: bool = False


class LogSocialRequest(BaseModel):
    signal_id: str
    platform: str = "LinkedIn"
    profile_url: str = ""
    action: str = "viewed_profile"
    message_or_template: str = ""
    done_by: str = ""
    action_at: str = ""
    outcome: str = "no_response"
    reply_text: str = ""
    next_step: str = ""


def _upsert_opportunity(
    conn: Any,
    *,
    tenant_id: str,
    lead_row: dict[str, Any],
    source_channel: str,
    trigger_type: str,
    evidence_text: str,
    contact_name: str,
    contact_role: str,
    contact_email: str,
    contact_phone: str,
    owner_action_needed: str,
    due_date: str,
) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    existing = conn.execute(
        select(opportunities).where(
            opportunities.c.tenant_id == tenant_id,
            opportunities.c.signal_id == lead_row["signal_id"],
            opportunities.c.stage.notin_(("won", "lost")),
        )
    ).mappings().first()
    if existing:
        conn.execute(
            opportunities.update()
            .where(opportunities.c.id == existing["id"])
            .values(
                trigger_type=trigger_type,
                evidence_text=evidence_text or existing["evidence_text"],
                contact_name=contact_name or existing["contact_name"],
                contact_role=contact_role or existing["contact_role"],
                contact_email=contact_email or existing["contact_email"],
                contact_phone=contact_phone or existing["contact_phone"],
                owner_action_needed=owner_action_needed or existing["owner_action_needed"],
                updated_at=now,
            )
        )
        row = conn.execute(select(opportunities).where(opportunities.c.id == existing["id"])).mappings().first()
    else:
        row = conn.execute(
            opportunities.insert()
            .values(
                tenant_id=tenant_id,
                signal_id=lead_row["signal_id"],
                lead_name=smart_display_text(lead_row.get("organisation") or lead_row["signal_id"]),
                contact_name=contact_name or lead_row.get("contact_name") or "",
                contact_role=contact_role or lead_row.get("contact_title") or "",
                contact_email=contact_email or lead_row.get("email") or "",
                contact_phone=contact_phone or lead_row.get("phone") or "",
                source_channel=source_channel,
                trigger_type=trigger_type,
                evidence_text=evidence_text,
                owner_action_needed=owner_action_needed or "Review opportunity and schedule discovery call",
                due_date=due_date,
                stage="new",
                notes="",
                created_at=now,
                updated_at=now,
            )
            .returning(*opportunities.c)
        ).mappings().first()
    out = dict(row)
    for k in ("created_at", "updated_at"):
        if out.get(k):
            out[k] = out[k].isoformat()
    return out


@router.get("/workspace")
def get_workspace(
    request: Request,
    tab: str = Query(default="call"),
    assigned_to: str = Query(default=""),
    current_user: dict[str, Any] = Depends(require_authenticated_user),
) -> dict[str, Any]:
    """Return manual outreach work queue grouped by tabs plus recent manual activity logs."""
    engine = request.app.state.engine
    tid = get_tenant_id(request)
    active_tab = tab if tab in TASK_TABS else "call"

    with engine.connect() as conn:
        prof = conn.execute(select(business_profiles).where(business_profiles.c.tenant_id == tid)).mappings().first()
        tasks_rows = [
            dict(r)
            for r in conn.execute(
                select(outreach_tasks)
                .where(outreach_tasks.c.tenant_id == tid)
                .order_by(outreach_tasks.c.status.asc(), outreach_tasks.c.id.desc())
            ).mappings()
        ]
        lead_map = {
            r["signal_id"]: dict(r)
            for r in conn.execute(select(leads).where(leads.c.tenant_id == tid)).mappings()
        }
        email_logs = [
            dict(r)
            for r in conn.execute(select(manual_email_logs).where(manual_email_logs.c.tenant_id == tid).order_by(manual_email_logs.c.id.desc()).limit(25)).mappings()
        ]
        call_logs = [
            dict(r)
            for r in conn.execute(select(manual_call_logs).where(manual_call_logs.c.tenant_id == tid).order_by(manual_call_logs.c.id.desc()).limit(25)).mappings()
        ]
        social_logs = [
            dict(r)
            for r in conn.execute(select(manual_social_logs).where(manual_social_logs.c.tenant_id == tid).order_by(manual_social_logs.c.id.desc()).limit(25)).mappings()
        ]

    tab_counts = {k: 0 for k in TASK_TABS}
    filtered_tasks: list[dict[str, Any]] = []
    for t in tasks_rows:
        if t.get("status") == "pending" and t.get("task_type") in tab_counts:
            tab_counts[t["task_type"]] += 1
        if t.get("task_type") != active_tab:
            continue
        if assigned_to and (t.get("assigned_to") or "").lower() != assigned_to.strip().lower():
            continue
        ld = lead_map.get(t["signal_id"], {})
        td = dict(t)
        for dk in ("due_at", "completed_at", "created_at"):
            if td.get(dk):
                td[dk] = td[dk].isoformat()
        td["lead_name"] = smart_display_text(ld.get("organisation") or t["signal_id"])
        td["lead_phone"] = ld.get("phone") or ld.get("npi_phone") or ""
        td["lead_email"] = ld.get("email") or ""
        td["lead_location"] = f"{smart_display_text(ld.get('city') or '', is_city=True)}, {ld.get('state') or ''}".strip(", ")
        filtered_tasks.append(td)

    # Also surface needs_research leads automatically under Research tab when not already queued
    if active_tab == "research":
        existing_res_sids = {t["signal_id"] for t in filtered_tasks}
        for sid, ld in lead_map.items():
            if sid in existing_res_sids:
                continue
            if (ld.get("enrichment_status") or "") == "needs_research" or (ld.get("eligibility_tier") or "") == "D":
                filtered_tasks.append(
                    {
                        "id": 0,
                        "signal_id": sid,
                        "task_type": "research",
                        "lead_name": smart_display_text(ld.get("organisation") or sid),
                        "why_now": ld.get("quote") or "Missing public contact details or evidence verification",
                        "suggested_action": "Find public phone, website, or decision-maker before outreach assignment",
                        "script_draft": "",
                        "assigned_to": ld.get("assigned_employee") or "Unassigned",
                        "due_at": None,
                        "priority": "medium",
                        "status": "pending",
                        "lead_phone": ld.get("phone") or "",
                        "lead_email": ld.get("email") or "",
                        "lead_location": f"{smart_display_text(ld.get('city') or '', is_city=True)}, {ld.get('state') or ''}".strip(", "),
                    }
                )

    def _ser_logs(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out = []
        for r in rows:
            d = dict(r)
            ld = lead_map.get(d.get("signal_id") or "", {})
            d["lead_name"] = smart_display_text(ld.get("organisation") or d.get("signal_id") or "")
            for dk in ("sent_at", "called_at", "action_at", "created_at"):
                if d.get(dk):
                    d[dk] = d[dk].isoformat()
            out.append(d)
        return out

    return {
        "tenant_id": tid,
        "profile_status": (prof or {}).get("status") or "needs_business_info",
        "business_name": (prof or {}).get("business_name") or tid,
        "active_tab": active_tab,
        "tab_counts": tab_counts,
        "tasks": filtered_tasks,
        "recent_email_logs": _ser_logs(email_logs),
        "recent_call_logs": _ser_logs(call_logs),
        "recent_social_logs": _ser_logs(social_logs),
        "automation_enabled": False,
        "lead_options": [
            {
                "signal_id": sid,
                "organisation": smart_display_text(ld.get("organisation") or sid),
                "phone": ld.get("phone") or ld.get("npi_phone") or "",
                "email": ld.get("email") or "",
                "contact_name": smart_display_text(ld.get("contact_name") or ""),
                "enrichment_status": ld.get("enrichment_status") or "ready",
            }
            for sid, ld in list(lead_map.items())[:100]
            if (ld.get("eligibility_tier") or "") != "E"
        ],
    }


@router.post("/leads")
def create_manual_lead(
    payload: ManualLeadCreateRequest,
    request: Request,
    current_user: dict[str, Any] = Depends(require_authenticated_user),
) -> dict[str, Any]:
    """Create a manual or researched lead enforcing evidence & PHI guardrails."""
    engine = request.app.state.engine
    tid = get_tenant_id(request)
    org = payload.organisation.strip()
    if not org:
        raise HTTPException(status_code=400, detail="Company/practice name is required.")

    guardrail_no_phi(f"{payload.quote} {payload.notes} {payload.why_matches_icp}")
    guardrail_no_guessed_email(email=payload.email, verdict=payload.email_verdict)
    has_evidence, enrich_stat = guardrail_validate_lead_evidence(
        source=payload.source, quote=payload.quote, source_url=payload.source_url
    )

    sig_id = "lead-" + hashlib.sha256(f"{tid}:{org.lower()}:{payload.source_url}:{datetime.now(timezone.utc).isoformat()}".encode()).hexdigest()[:16]
    city = payload.city.strip()
    state = payload.state.strip()
    if not city and "," in payload.location:
        parts = [p.strip() for p in payload.location.split(",", 1)]
        city, state = parts[0], parts[1]

    tier = "A" if (has_evidence and payload.website and payload.phone) else (
        "B" if (has_evidence and payload.phone) else (
            "C" if (has_evidence and payload.website) else "D"
        )
    )
    stage = "ready" if has_evidence else "research"
    sig_str = compute_signal_strength(payload.why_matches_icp or payload.quote)
    contactability = 0
    if payload.phone.strip():
        contactability += 40
    if payload.website.strip():
        contactability += 30
    if payload.email.strip():
        contactability += 25 if payload.email_verdict == "valid" else 10

    now = datetime.now(timezone.utc)
    with engine.begin() as conn:
        conn.execute(
            leads.insert().values(
                tenant_id=tid,
                signal_id=sig_id,
                source_type=payload.signal_type.strip() or "MANUAL-SIGNAL",
                source_external_id=payload.source.strip(),
                source_url=payload.source_url.strip(),
                signal_date=payload.signal_date.strip() or now.strftime("%Y-%m-%d"),
                quote=payload.quote.strip(),
                organisation=org,
                city=city,
                state=state,
                specialty=payload.specialty.strip(),
                website=payload.website.strip(),
                phone=payload.phone.strip(),
                email=payload.email.strip(),
                email_verdict=payload.email_verdict.strip().lower() or "unknown",
                contact_name=payload.contact_name.strip(),
                contact_title=payload.contact_title.strip(),
                score=str(max(0, min(100, payload.fit_score))),
                score_num=max(0, min(100, payload.fit_score)),
                band="high" if payload.fit_score >= 70 else "medium",
                signal_strength=sig_str,
                eligibility_tier=tier,
                eligibility_reason="manual_verified_evidence" if has_evidence else "needs_research_missing_evidence",
                stage=stage,
                next_action="Research source evidence and contact info" if not has_evidence else "Manual outreach ready",
                enrichment_status=enrich_stat,
                contactability_score=contactability,
                assigned_employee="" if not has_evidence else (payload.assigned_employee.strip() or current_user.get("full_name") or ""),
                confidence_level="high" if tier == "A" else ("medium" if tier in ("B", "C") else "low"),
                social_profiles_json=payload.social_profiles or {},
                company_size=payload.company_size.strip(),
                location_confidence=payload.location_confidence.strip(),
                lead_notes=payload.notes.strip(),
                source_evidence_extra=payload.source.strip(),
                icp_match_reason=payload.why_matches_icp.strip(),
            )
        )
        record_lead_event(
            conn,
            signal_id=sig_id,
            event_type="lead_created",
            summary="Lead added cleanly" if has_evidence else "Lead saved as Needs research (missing source evidence)",
            details={"tenant_id": tid, "has_evidence": has_evidence, "enrichment_status": enrich_stat},
            event_key=f"create:{tid}:{sig_id}",
            tenant_id=tid,
        )

    return {
        "status": "created",
        "signal_id": sig_id,
        "tenant_id": tid,
        "enrichment_status": enrich_stat,
        "stage": stage,
        "tier": tier,
    }


@router.patch("/leads/{signal_id}/crm")
def patch_lead_crm_fields(
    signal_id: str,
    payload: LeadEnrichmentPatchRequest,
    request: Request,
    current_user: dict[str, Any] = Depends(require_authenticated_user),
) -> dict[str, Any]:
    engine = request.app.state.engine
    tid = get_tenant_id(request)
    updates = payload.model_dump(exclude_none=True)
    if "email" in updates or "email_verdict" in updates:
        guardrail_no_guessed_email(
            email=str(updates.get("email") or ""),
            verdict=str(updates.get("email_verdict") or ""),
        )
    if "lead_notes" in updates or "source_evidence_extra" in updates:
        guardrail_no_phi(f"{updates.get('lead_notes', '')} {updates.get('source_evidence_extra', '')}")

    with engine.begin() as conn:
        row = conn.execute(select(leads).where(leads.c.tenant_id == tid, leads.c.signal_id == signal_id)).mappings().first()
        if not row:
            raise HTTPException(status_code=404, detail="Lead not found in this profile.")
        if updates.get("assigned_employee") and (row.get("enrichment_status") or "") == "needs_research" and not (updates.get("source_evidence_extra") or row.get("quote") or row.get("source_url")):
            raise HTTPException(
                status_code=400,
                detail="Leads marked 'Needs research' without evidence cannot be assigned for outreach yet.",
            )
        updates["updated_at"] = datetime.now(timezone.utc)
        conn.execute(leads.update().where(leads.c.tenant_id == tid, leads.c.signal_id == signal_id).values(**updates))
    return {"status": "updated", "signal_id": signal_id}


@router.post("/workspace/tasks")
def create_outreach_task(
    payload: CreateTaskRequest,
    request: Request,
    current_user: dict[str, Any] = Depends(require_authenticated_user),
) -> dict[str, Any]:
    engine = request.app.state.engine
    tid = get_tenant_id(request)
    if payload.task_type not in TASK_TABS:
        raise HTTPException(status_code=400, detail=f"Invalid task tab: {payload.task_type}")

    with engine.begin() as conn:
        ld = conn.execute(select(leads).where(leads.c.tenant_id == tid, leads.c.signal_id == payload.signal_id)).mappings().first()
        if not ld:
            raise HTTPException(status_code=404, detail="Lead not found in this profile.")
        if payload.task_type in ("email", "call", "social") and ((ld.get("enrichment_status") or "") == "needs_research" or (not (ld.get("quote") or "").strip() and not (ld.get("source_url") or "").strip())):
            raise HTTPException(
                status_code=400,
                detail="Lead is missing verified evidence ('Needs research') and cannot be assigned for outreach yet.",
            )
        due_dt = None
        if payload.due_at.strip():
            try:
                due_dt = datetime.fromisoformat(payload.due_at.replace("Z", "+00:00"))
            except ValueError:
                due_dt = None
        row = conn.execute(
            outreach_tasks.insert()
            .values(
                tenant_id=tid,
                signal_id=payload.signal_id,
                task_type=payload.task_type,
                why_now=payload.why_now.strip() or (ld.get("quote") or "")[:180],
                suggested_action=payload.suggested_action.strip() or "Manual outreach step",
                script_draft=payload.script_draft.strip(),
                assigned_to=payload.assigned_to.strip() or current_user.get("full_name") or current_user["email"],
                due_at=due_dt,
                priority=payload.priority if payload.priority in ("high", "medium", "low") else "medium",
                status="pending",
            )
            .returning(*outreach_tasks.c)
        ).mappings().first()
    res = dict(row)
    for k in ("due_at", "completed_at", "created_at"):
        if res.get(k):
            res[k] = res[k].isoformat()
    return {"status": "created", "task": res}


@router.post("/workspace/tasks/{task_id}/complete")
def complete_outreach_task(
    task_id: int,
    payload: CompleteTaskRequest,
    request: Request,
    current_user: dict[str, Any] = Depends(require_authenticated_user),
) -> dict[str, Any]:
    engine = request.app.state.engine
    tid = get_tenant_id(request)
    emp = current_user.get("full_name") or current_user["email"]
    validate_task_closure(engine, tenant_id=tid, task_id=task_id, outcome=payload.outcome, employee_name=emp)
    now = datetime.now(timezone.utc)
    with engine.begin() as conn:
        t = conn.execute(select(outreach_tasks).where(outreach_tasks.c.id == task_id, outreach_tasks.c.tenant_id == tid)).mappings().first()
        if not t:
            raise HTTPException(status_code=404, detail="Task not found in this profile.")
        conn.execute(
            outreach_tasks.update()
            .where(outreach_tasks.c.id == task_id, outreach_tasks.c.tenant_id == tid)
            .values(status="completed", outcome=payload.outcome.strip(), completed_by=emp, completed_at=now)
        )
    return {"status": "completed", "task_id": task_id, "outcome": payload.outcome.strip()}


@router.post("/workspace/log-email")
def api_log_manual_email(
    payload: LogEmailRequest,
    request: Request,
    current_user: dict[str, Any] = Depends(require_authenticated_user),
) -> dict[str, Any]:
    """Log manually sent email/reply, run quality checks, and auto-create Opportunity on positive triggers."""
    engine = request.app.state.engine
    tid = get_tenant_id(request)
    actor = (payload.sent_by or current_user.get("full_name") or current_user["email"]).strip()
    guardrail_no_phi(f"{payload.subject} {payload.message_or_template} {payload.reply_text} {payload.next_step}")

    is_pos_trig, opp_trig = should_create_opportunity_from_email(payload.outcome, payload.sentiment, payload.reply_text)
    validate_positive_reply_next_step(
        engine,
        tenant_id=tid,
        entity_type="manual_email_log",
        signal_id=payload.signal_id,
        is_positive=(payload.sentiment.strip().lower() == "positive" or is_pos_trig),
        next_step=payload.next_step,
        employee_name=actor,
    )

    now = datetime.now(timezone.utc)
    sent_dt = now
    if payload.sent_at.strip():
        try:
            sent_dt = datetime.fromisoformat(payload.sent_at.replace("Z", "+00:00"))
        except ValueError:
            sent_dt = now

    with engine.begin() as conn:
        ld = conn.execute(select(leads).where(leads.c.tenant_id == tid, leads.c.signal_id == payload.signal_id)).mappings().first()
        if not ld:
            raise HTTPException(status_code=404, detail="Lead not found in this profile.")
        ld_d = dict(ld)
        log_row = conn.execute(
            manual_email_logs.insert()
            .values(
                tenant_id=tid,
                signal_id=payload.signal_id,
                contact_name=payload.contact_name.strip(),
                contact_email=payload.contact_email.strip(),
                email_type=payload.email_type.strip() or "first_email",
                subject=payload.subject.strip(),
                message_or_template=payload.message_or_template.strip(),
                sent_by=actor,
                sent_at=sent_dt,
                outcome=payload.outcome.strip() or "sent",
                reply_text=payload.reply_text.strip(),
                sentiment=payload.sentiment.strip().lower(),
                next_step=payload.next_step.strip(),
            )
            .returning(*manual_email_logs.c)
        ).mappings().first()

        flags = inspect_post_log_quality(
            conn,
            tenant_id=tid,
            channel="email",
            entity_type="manual_email_log",
            entity_id=str(log_row["id"]),
            signal_id=payload.signal_id,
            employee_name=actor,
            contact_email=payload.contact_email,
            outcome=payload.outcome,
            notes=payload.next_step,
            text_fields=(payload.subject, payload.message_or_template, payload.reply_text, payload.next_step),
        )

        opp = None
        if is_pos_trig:
            opp = _upsert_opportunity(
                conn,
                tenant_id=tid,
                lead_row=ld_d,
                source_channel="email",
                trigger_type=opp_trig,
                evidence_text=payload.reply_text.strip() or payload.subject.strip(),
                contact_name=payload.contact_name.strip(),
                contact_role=ld_d.get("contact_title") or "",
                contact_email=payload.contact_email.strip(),
                contact_phone=ld_d.get("phone") or "",
                owner_action_needed=payload.next_step.strip(),
                due_date=now.strftime("%Y-%m-%d"),
            )
            conn.execute(leads.update().where(leads.c.tenant_id == tid, leads.c.signal_id == payload.signal_id).values(stage="hot", next_action=payload.next_step.strip(), updated_at=now))
        elif payload.outcome == "replied":
            conn.execute(leads.update().where(leads.c.tenant_id == tid, leads.c.signal_id == payload.signal_id).values(stage="waiting_reply", updated_at=now))
        else:
            if (ld_d.get("stage") or "new") in ("new", "ready", "queued"):
                conn.execute(leads.update().where(leads.c.tenant_id == tid, leads.c.signal_id == payload.signal_id).values(stage="waiting_reply", updated_at=now))

        record_lead_event(
            conn,
            signal_id=payload.signal_id,
            event_type="manual_email_logged",
            summary=f"Manual {payload.email_type.replace('_', ' ')} logged ({payload.outcome})" + (f" - sentiment: {payload.sentiment}" if payload.sentiment else ""),
            details={"email_log_id": int(log_row["id"]), "by": actor},
            event_key=f"em:{tid}:{log_row['id']}",
            tenant_id=tid,
        )

    maybe_sync_csv(request)
    return {
        "status": "logged",
        "log_id": int(log_row["id"]),
        "opportunity_created": opp is not None,
        "opportunity": opp,
        "quality_flags_raised": flags,
    }


@router.post("/workspace/log-call")
def api_log_manual_call(
    payload: LogCallRequest,
    request: Request,
    current_user: dict[str, Any] = Depends(require_authenticated_user),
) -> dict[str, Any]:
    """Log manual phone call, check note completeness, and auto-create Opportunity on positive outcomes."""
    engine = request.app.state.engine
    tid = get_tenant_id(request)
    actor = (payload.called_by or current_user.get("full_name") or current_user["email"]).strip()
    guardrail_no_phi(payload.notes)

    now = datetime.now(timezone.utc)
    called_dt = now
    if payload.called_at.strip():
        try:
            called_dt = datetime.fromisoformat(payload.called_at.replace("Z", "+00:00"))
        except ValueError:
            called_dt = now

    with engine.begin() as conn:
        ld = conn.execute(select(leads).where(leads.c.tenant_id == tid, leads.c.signal_id == payload.signal_id)).mappings().first()
        if not ld:
            raise HTTPException(status_code=404, detail="Lead not found in this profile.")
        ld_d = dict(ld)
        log_row = conn.execute(
            manual_call_logs.insert()
            .values(
                tenant_id=tid,
                signal_id=payload.signal_id,
                number_called=payload.number_called.strip() or ld_d.get("phone") or "",
                called_by=actor,
                called_at=called_dt,
                outcome=payload.outcome.strip().lower(),
                contact_name=payload.contact_name.strip(),
                contact_role=payload.contact_role.strip(),
                notes=payload.notes.strip(),
                callback_date=payload.callback_date.strip(),
                owner_takeover_needed=bool(payload.owner_takeover_needed),
            )
            .returning(*manual_call_logs.c)
        ).mappings().first()

        flags = inspect_post_log_quality(
            conn,
            tenant_id=tid,
            channel="call",
            entity_type="manual_call_log",
            entity_id=str(log_row["id"]),
            signal_id=payload.signal_id,
            employee_name=actor,
            outcome=payload.outcome,
            notes=payload.notes,
            text_fields=(payload.notes, payload.contact_name),
        )

        is_pos, opp_trig = should_create_opportunity_from_call(payload.outcome, payload.owner_takeover_needed, payload.notes)
        opp = None
        new_stage = ld_d.get("stage") or "queued"
        if is_pos:
            opp_stage_lead = "meeting_booked" if payload.outcome == "meeting_booked" else "hot"
            new_stage = opp_stage_lead
            opp = _upsert_opportunity(
                conn,
                tenant_id=tid,
                lead_row=ld_d,
                source_channel="phone",
                trigger_type=opp_trig,
                evidence_text=payload.notes.strip() or f"Call outcome: {payload.outcome}",
                contact_name=payload.contact_name.strip() or ld_d.get("contact_name") or "",
                contact_role=payload.contact_role.strip() or ld_d.get("contact_title") or "",
                contact_email=ld_d.get("email") or "",
                contact_phone=payload.number_called.strip() or ld_d.get("phone") or "",
                owner_action_needed="Owner follow-up call or discovery meeting confirmation",
                due_date=payload.callback_date.strip() or now.strftime("%Y-%m-%d"),
            )
        elif payload.outcome == "callback":
            new_stage = "callback_due"
        elif payload.outcome == "not_interested":
            new_stage = "lost"
        elif payload.outcome == "wrong_number":
            new_stage = "research"

        conn.execute(
            leads.update()
            .where(leads.c.tenant_id == tid, leads.c.signal_id == payload.signal_id)
            .values(stage=new_stage, last_called_at=now, updated_at=now)
        )
        record_lead_event(
            conn,
            signal_id=payload.signal_id,
            event_type="manual_call_logged",
            summary=f"Manual call logged ({payload.outcome.replace('_', ' ')})" + (f" - {payload.notes[:100]}" if payload.notes else ""),
            details={"call_log_id": int(log_row["id"]), "by": actor},
            event_key=f"calllog:{tid}:{log_row['id']}",
            tenant_id=tid,
        )

    maybe_sync_csv(request)
    return {
        "status": "logged",
        "log_id": int(log_row["id"]),
        "opportunity_created": opp is not None,
        "opportunity": opp,
        "quality_flags_raised": flags,
    }


@router.post("/workspace/log-social")
def api_log_manual_social(
    payload: LogSocialRequest,
    request: Request,
    current_user: dict[str, Any] = Depends(require_authenticated_user),
) -> dict[str, Any]:
    """Log manual social engagement (LinkedIn/Facebook/Instagram/X/Other) with strict no-automation guarantees."""
    engine = request.app.state.engine
    tid = get_tenant_id(request)
    actor = (payload.done_by or current_user.get("full_name") or current_user["email"]).strip()
    guardrail_no_phi(f"{payload.message_or_template} {payload.reply_text} {payload.next_step}")

    is_pos, opp_trig = should_create_opportunity_from_social(payload.outcome, payload.reply_text)
    validate_positive_reply_next_step(
        engine,
        tenant_id=tid,
        entity_type="manual_social_log",
        signal_id=payload.signal_id,
        is_positive=(payload.outcome.strip().lower() == "positive" or is_pos),
        next_step=payload.next_step,
        employee_name=actor,
    )

    now = datetime.now(timezone.utc)
    act_dt = now
    if payload.action_at.strip():
        try:
            act_dt = datetime.fromisoformat(payload.action_at.replace("Z", "+00:00"))
        except ValueError:
            act_dt = now

    with engine.begin() as conn:
        ld = conn.execute(select(leads).where(leads.c.tenant_id == tid, leads.c.signal_id == payload.signal_id)).mappings().first()
        if not ld:
            raise HTTPException(status_code=404, detail="Lead not found in this profile.")
        ld_d = dict(ld)
        log_row = conn.execute(
            manual_social_logs.insert()
            .values(
                tenant_id=tid,
                signal_id=payload.signal_id,
                platform=payload.platform.strip(),
                profile_url=payload.profile_url.strip(),
                action=payload.action.strip(),
                message_or_template=payload.message_or_template.strip(),
                done_by=actor,
                action_at=act_dt,
                outcome=payload.outcome.strip().lower(),
                reply_text=payload.reply_text.strip(),
                next_step=payload.next_step.strip(),
            )
            .returning(*manual_social_logs.c)
        ).mappings().first()

        flags = inspect_post_log_quality(
            conn,
            tenant_id=tid,
            channel="social",
            entity_type="manual_social_log",
            entity_id=str(log_row["id"]),
            signal_id=payload.signal_id,
            employee_name=actor,
            profile_url=payload.profile_url,
            outcome=payload.outcome,
            notes=payload.next_step,
            text_fields=(payload.message_or_template, payload.reply_text, payload.next_step),
        )

        opp = None
        if is_pos:
            opp = _upsert_opportunity(
                conn,
                tenant_id=tid,
                lead_row=ld_d,
                source_channel=payload.platform.strip().lower(),
                trigger_type=opp_trig,
                evidence_text=payload.reply_text.strip() or f"Positive social interaction on {payload.platform}",
                contact_name=ld_d.get("contact_name") or "",
                contact_role=ld_d.get("contact_title") or "",
                contact_email=ld_d.get("email") or "",
                contact_phone=ld_d.get("phone") or "",
                owner_action_needed=payload.next_step.strip(),
                due_date=now.strftime("%Y-%m-%d"),
            )
            conn.execute(leads.update().where(leads.c.tenant_id == tid, leads.c.signal_id == payload.signal_id).values(stage="hot", next_action=payload.next_step.strip(), updated_at=now))

        record_lead_event(
            conn,
            signal_id=payload.signal_id,
            event_type="manual_social_logged",
            summary=f"Manual {payload.platform} {payload.action.replace('_', ' ')} logged ({payload.outcome.replace('_', ' ')})",
            details={"social_log_id": int(log_row["id"]), "by": actor},
            event_key=f"soc:{tid}:{log_row['id']}",
            tenant_id=tid,
        )

    return {
        "status": "logged",
        "log_id": int(log_row["id"]),
        "opportunity_created": opp is not None,
        "opportunity": opp,
        "quality_flags_raised": flags,
    }


@router.post("/automation/send")
def block_any_automatic_outreach(
    request: Request,
    current_user: dict[str, Any] = Depends(require_authenticated_user),
) -> None:
    """Explicit non-bypassable guardrail refusing automated outreach execution."""
    guardrail_block_automatic_outreach("automated_outreach")
