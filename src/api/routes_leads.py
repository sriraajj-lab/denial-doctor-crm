"""Screens 2 (Leads) & 3 (Lead Detail + Actions) FastAPI router."""
from __future__ import annotations

import hashlib
import os
import re
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel
from sqlalchemy import delete, func, or_, select

from src.api.helpers import (
    SCREEN_HELP,
    clean_quote_for_display,
    compute_live_call_window,
    fix_opener_text,
    get_active_call_list_state,
    get_tenant_id,
    humanize_timeline_summary,
    maybe_sync_csv,
    parse_score_reasons,
    record_lead_event,
    serialize_lead_summary,
    signal_type_label,
    smart_display_text,
    specialty_label,
    stage_label,
)
from src.common import compute_signal_strength
from src.db.fixes import exclude_lead_pool_wide
from src.db.labels import human_reason_label, human_tier_label, signal_strength_label
from src.crm.auth import require_authenticated_user
from src.crm.quality import validate_lead_disqualification
from src.db.schema import (
    call_sheet,
    lead_events,
    leads,
    manual_call_logs,
    manual_email_logs,
    manual_social_logs,
    outreach_log,
    quality_flags,
    rejected_suppressed,
    review_queue,
    signals_rejected,
)
from src.jobs.alerts import send_hot_lead_alert, send_system_guardrail_alert
from src.jobs.tracking import get_app_setting, set_app_setting
from src.pipeline.drafts import render_draft_text
from src.pipeline.select import _practice_key

router = APIRouter(prefix="/api", tags=["leads"])


class LeadActionRequest(BaseModel):
    action: str  # add_note | schedule_callback | mark_won | mark_lost | suppress | exclude | research_promote
    note: str = ""
    reason: str = ""
    callback_due_utc: str = ""
    contact_name: str = ""
    contact_title: str = ""
    email: str = ""


@router.get("/leads")
def list_leads(
    request: Request,
    q: str = Query(default=""),
    filter: str = Query(default="all"),
    reason: str = Query(default=""),
    specialty: str = Query(default=""),
    tier: str = Query(default=""),
    signal_strength: str = Query(default=""),
    one_per_practice: bool = Query(default=False),
    ids: str = Query(default=""),
    batch: str = Query(default=""),
    limit: int = Query(default=50, ge=1, le=250),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    """Screen 2: Searchable, filterable plain-English leads table + weekly 10-signal review card."""
    engine = request.app.state.engine
    tid = get_tenant_id(request)
    iso_cal = datetime.now(timezone.utc).isocalendar()
    week_key = f"{iso_cal.year}-W{iso_cal.week:02d}"

    with engine.connect() as conn:
        all_rows = [dict(r) for r in conn.execute(select(leads).where(leads.c.tenant_id == tid).order_by(leads.c.score_num.desc(), leads.c.signal_date.desc())).mappings()]
        olog_map = {r["signal_id"]: dict(r) for r in conn.execute(select(outreach_log).where(outreach_log.c.tenant_id == tid)).mappings()}
        call_state = get_active_call_list_state(conn, tid)
        tonight_ids = {r["signal_id"] for r in (call_state["sprint20_rows"] if call_state["active_list_name"] == "sprint20" else call_state["next_sprint_rows"]) if r.get("signal_id")}
        rev_rows = [dict(r) for r in conn.execute(select(review_queue).where(review_queue.c.tenant_id == tid)).mappings()]
        rej_rows = [dict(r) for r in conn.execute(select(signals_rejected).where(signals_rejected.c.tenant_id == tid)).mappings()]

    # Weekly 10-signal batch for classifier prompt tuning (never a daily demand on Today)
    stored_batch = get_app_setting(engine, "weekly_review_batch", {}, tenant_id=tid)
    rev_by_id = {r["signal_id"]: r for r in rev_rows}
    if isinstance(stored_batch, dict) and stored_batch.get("week_key") == week_key and stored_batch.get("signal_ids"):
        weekly_rows = [rev_by_id[sid] for sid in stored_batch["signal_ids"] if sid in rev_by_id][:10]
    else:
        ordered_rev = sorted(
            rev_rows,
            key=lambda x: hashlib.sha256(f"{week_key}:{x['signal_id']}".encode("utf-8")).hexdigest(),
        )
        weekly_rows = ordered_rev[:10]
        set_app_setting(
            engine,
            "weekly_review_batch",
            {"week_key": week_key, "signal_ids": [r["signal_id"] for r in weekly_rows]},
            tenant_id=tid,
        )

    def _serialize_review_row(r: dict[str, Any]) -> dict[str, Any]:
        return {
            "signal_id": r["signal_id"],
            "organisation": r["organisation"],
            "specialty": specialty_label(r["specialty"]),
            "city": r["city"],
            "state": r["state"],
            "job_title": r.get("job_title", ""),
            "quote": r.get("quote", ""),
            "why_lead": f"Unsure signal ({r.get('job_title') or r.get('classification') or 'needs human check'})",
            "confidence_label": "Unsure buyer (needs review)",
            "reason_label": r.get("reason") or "Borderline classifier confidence",
            "score": 0,
            "stage": "review_queue",
            "stage_label": "Needs review",
            "next_action": "Approve or reject signal",
            "next_action_date": None,
            "technical_detail": {"classification": r.get("classification", ""), "confidence": r.get("confidence", "")},
        }

    review_queue_card = {
        "title": "Classifier prompt review (weekly batch)",
        "action_label": "Review 10 signals",
        "cadence": "weekly",
        "week_key": week_key,
        "backlog_total": len(rev_rows),
        "sample_count": len(weekly_rows),
        "drilldown_url": "/leads?filter=review_queue&batch=weekly&limit=10",
        "items": [_serialize_review_row(r) for r in weekly_rows],
    }

    if filter == "review_queue":
        source_rev = weekly_rows if batch == "weekly" else rev_rows
        items = [
            _serialize_review_row(r)
            for r in source_rev
            if not q or q.lower() in f"{r.get('organisation','')} {r.get('job_title','')} {r.get('quote','')}".lower()
        ]
        return {
            "screen": "leads",
            "help": SCREEN_HELP["leads"],
            "filter": filter,
            "batch": batch or "all",
            "total": len(items),
            "items": items[offset : offset + limit],
            "filter_counts": {"review_queue": len(rev_rows), "review_weekly_batch": len(weekly_rows)},
            "review_queue_card": review_queue_card,
        }

    if filter == "rejected":
        filtered_rej = [
            r for r in rej_rows
            if (not reason or (r.get("reject_code") or "").lower().startswith(reason.lower()))
            and (not q or q.lower() in f"{r.get('organisation','')} {r.get('job_title','')} {r.get('reject_detail','')}".lower())
        ]
        items = [
            {
                "signal_id": r["signal_id"],
                "organisation": r["organisation"],
                "specialty": specialty_label(""),
                "city": "",
                "state": r.get("state", ""),
                "why_lead": r.get("quote", "")[:100],
                "confidence_label": "Filtered out at gate",
                "reason_label": human_reason_label(r.get("reject_code") or ""),
                "score": 0,
                "stage": "rejected",
                "stage_label": "Filtered out",
                "next_action": "None",
                "next_action_date": None,
                "technical_detail": {"reject_code": r.get("reject_code", ""), "reject_detail": r.get("reject_detail", "")},
            }
            for r in filtered_rej
        ]
        return {"screen": "leads", "help": SCREEN_HELP["leads"], "filter": filter, "total": len(items), "items": items[offset : offset + limit], "filter_counts": {"rejected": len(rej_rows)}}

    def _matches_filter(r: dict[str, Any], flt: str) -> bool:
        t = (r.get("eligibility_tier") or "").upper()
        st = (r.get("stage") or "").lower()
        o = olog_map.get(r["signal_id"]) or {}
        if flt == "hot":
            return st in ("hot", "meeting_booked") or (o.get("reply_class_h") or "").lower() in ("positive", "question", "referral")
        if flt == "to_call_tonight":
            return r["signal_id"] in tonight_ids and not r.get("suppressed")
        if flt == "waiting_reply":
            return st == "waiting_reply" or (bool(o.get("sent_at_h")) and not o.get("reply_at_h") and st not in ("won", "lost", "excluded"))
        if flt == "needs_research":
            return t == "D" or st == "research"
        if flt == "excluded":
            return t == "E" or bool(r.get("suppressed")) or st == "excluded"
        if flt == "won":
            return st == "won"
        if flt == "lost":
            return st == "lost"
        if flt == "callback_due":
            return bool(r.get("callback_due_at")) and st not in ("won", "lost", "excluded")
        if flt == "waiting_approval":
            return (r.get("route") or "").lower() == "linkedin" and bool((r.get("draft_ref") or "").strip()) and st in ("ready", "queued") and not (o.get("sent_at_h") or "").strip()
        if flt == "ready":
            return t in ("A", "B", "C") and not r.get("suppressed") and st not in ("won", "lost", "excluded")
        return t != "E" if flt == "active" else True

    filter_names = ["all", "hot", "to_call_tonight", "ready", "waiting_reply", "needs_research", "excluded", "won", "lost"]
    filter_counts = {fn: sum(1 for r in all_rows if _matches_filter(r, fn)) for fn in filter_names}

    id_set = {x.strip() for x in ids.split(",") if x.strip()} if ids else set()
    q_low = q.strip().lower()
    str_low = signal_strength.strip().lower()
    ordered_rows = list(all_rows)
    if filter in ("ready", "to_call_tonight") or str_low or one_per_practice:
        tier_ord = {"A": 0, "B": 1, "C": 2, "D": 3, "E": 4}
        ordered_rows.sort(
            key=lambda r: (
                tier_ord.get((r.get("eligibility_tier") or "D").strip().upper(), 9),
                0 if (r.get("signal_strength") or compute_signal_strength(r.get("job_title") or "")).strip().lower() == "strong" else 1,
                -int(r.get("score_num") or r.get("score") or 0),
                -(int((r.get("signal_date") or "0000-00-00").replace("-", "")[:8]) if (r.get("signal_date") or "")[:4].isdigit() else 0),
                r.get("signal_id") or "",
            )
        )
    matched: list[dict[str, Any]] = []
    seen_practices: set[str] = set()
    for r in ordered_rows:
        if id_set and r["signal_id"] not in id_set:
            continue
        if not _matches_filter(r, filter):
            continue
        if reason and not (r.get("eligibility_reason") or "").lower().startswith(reason.lower()):
            continue
        if specialty and (r.get("specialty") or "").lower() != specialty.lower():
            continue
        if tier and (r.get("eligibility_tier") or "").upper() != tier.upper():
            continue
        row_str = (r.get("signal_strength") or compute_signal_strength(r.get("job_title") or "")).strip().lower()
        if str_low and row_str != str_low:
            continue
        if q_low:
            hay = f"{r.get('organisation','')} {r.get('city','')} {r.get('state','')} {r.get('job_title','')} {r.get('quote','')} {r.get('npi','')}".lower()
            if q_low not in hay:
                continue
        if one_per_practice:
            pk = _practice_key(r)
            if pk in seen_practices:
                continue
            seen_practices.add(pk)
        matched.append(serialize_lead_summary(r, olog_map.get(r["signal_id"])))

    return {
        "screen": "leads",
        "help": SCREEN_HELP["leads"],
        "filter": filter,
        "total": len(matched),
        "limit": limit,
        "offset": offset,
        "filter_counts": filter_counts,
        "review_queue_card": review_queue_card,
        "drilldown_signal_ids": [m["signal_id"] for m in matched],
        "items": matched[offset : offset + limit],
    }


@router.get("/leads/{signal_id}")
def get_lead_detail(signal_id: str, request: Request) -> dict[str, Any]:
    """Screen 3: Full story of one lead in plain English + timeline."""
    engine = request.app.state.engine
    tid = get_tenant_id(request)
    with engine.connect() as conn:
        row = conn.execute(select(leads).where(leads.c.tenant_id == tid, leads.c.signal_id == signal_id)).mappings().first()
        if not row:
            raise HTTPException(status_code=404, detail="Lead not found")
        row_d = dict(row)
        olog = conn.execute(select(outreach_log).where(outreach_log.c.tenant_id == tid, outreach_log.c.signal_id == signal_id)).mappings().first()
        events = [
            {
                "id": e["id"],
                "event_type": e["event_type"],
                "event_at": e["event_at"].isoformat() if e.get("event_at") else None,
                "summary": humanize_timeline_summary(e["summary"]),
                "details": e.get("details_json") or {},
            }
            for e in conn.execute(
                select(lead_events).where(lead_events.c.tenant_id == tid, lead_events.c.signal_id == signal_id).order_by(lead_events.c.event_at.asc(), lead_events.c.id.asc())
            ).mappings()
        ]
        email_logs = [
            {**dict(r), "sent_at": r["sent_at"].isoformat() if r.get("sent_at") else None}
            for r in conn.execute(
                select(manual_email_logs).where(manual_email_logs.c.tenant_id == tid, manual_email_logs.c.signal_id == signal_id).order_by(manual_email_logs.c.id.desc())
            ).mappings()
        ]
        call_logs = [
            {**dict(r), "called_at": r["called_at"].isoformat() if r.get("called_at") else None}
            for r in conn.execute(
                select(manual_call_logs).where(manual_call_logs.c.tenant_id == tid, manual_call_logs.c.signal_id == signal_id).order_by(manual_call_logs.c.id.desc())
            ).mappings()
        ]
        social_logs = [
            {**dict(r), "action_at": r["action_at"].isoformat() if r.get("action_at") else None}
            for r in conn.execute(
                select(manual_social_logs).where(manual_social_logs.c.tenant_id == tid, manual_social_logs.c.signal_id == signal_id).order_by(manual_social_logs.c.id.desc())
            ).mappings()
        ]
        lead_flags = [
            {**dict(r), "created_at": r["created_at"].isoformat() if r.get("created_at") else None}
            for r in conn.execute(
                select(quality_flags).where(quality_flags.c.tenant_id == tid, quality_flags.c.entity_id == signal_id).order_by(quality_flags.c.id.desc())
            ).mappings()
        ]

    win = compute_live_call_window(row_d.get("state") or "")
    tier = (row_d.get("eligibility_tier") or "D").upper()
    reason = (row_d.get("eligibility_reason") or "").strip()
    npi = (row_d.get("npi") or "").strip()
    npi_url = f"https://npiregistry.cms.hhs.gov/provider-view/{npi}" if npi else ""
    sender_name = (os.getenv("SENDER_NAME") or "Rajesh").strip()
    postal_address = (os.getenv("POSTAL_ADDRESS") or "").strip()
    angle = (row_d.get("angle") or "A").strip() or "A"

    org_raw = (row_d.get("organisation") or "").strip()
    org_disp = smart_display_text(org_raw)
    city_disp = smart_display_text(row_d.get("city") or "", is_city=True)
    job_title_disp = smart_display_text(row_d.get("job_title") or "")
    npi_org_disp = smart_display_text(row_d.get("npi_org_name") or "")
    npi_city_disp = smart_display_text(row_d.get("npi_city") or "", is_city=True)
    contact_raw = (row_d.get("contact_name") or row_d.get("authorized_official_name") or "").strip()
    contact_disp = smart_display_text(contact_raw)

    draft_row = dict(row_d)
    draft_row["organisation"] = org_disp
    draft_row["job_title"] = job_title_disp
    draft_row["contact_name"] = contact_disp

    return {
        "screen": "lead_detail",
        "help": SCREEN_HELP["lead_detail"],
        "signal_id": signal_id,
        "header": {
            "organisation": org_disp,
            "specialty": specialty_label(row_d.get("specialty") or ""),
            "city": city_disp,
            "state": row_d.get("state", ""),
            "local_time_now": win["local_time_now"],
            "call_status": win["status"],
            "call_status_badge": win["badge"],
            "phone": "" if (row_d.get("phone_note") or "") == "wrong_number" else (row_d.get("phone") or row_d.get("npi_phone") or ""),
            "website": row_d.get("website") or "",
            "npi_link": npi_url,
            "stage": row_d.get("stage") or "new",
            "stage_label": stage_label(row_d.get("stage") or "new"),
            "suppressed": bool(row_d.get("suppressed")),
        },
        "signal_card": {
            "quote": clean_quote_for_display(row_d.get("quote", "")),
            "source_url": row_d.get("source_url", ""),
            "signal_date": row_d.get("signal_date", ""),
            "signal_type_label": signal_type_label(row_d.get("source_type") or ""),
            "job_title": job_title_disp,
            "signal_strength": (row_d.get("signal_strength") or compute_signal_strength(row_d.get("job_title") or "")).strip().lower() or "weak",
            "signal_strength_label": signal_strength_label((row_d.get("signal_strength") or compute_signal_strength(row_d.get("job_title") or "")).strip().lower() or "weak"),
            "description_excerpt": clean_quote_for_display(row_d.get("description_excerpt", "")),
        },
        "scoring": {
            "score": int(row_d.get("score_num") or row_d.get("score") or 0),
            "band": (row_d.get("band") or "review").capitalize(),
            "reasons": parse_score_reasons(row_d.get("score_reasons") or ""),
        },
        "verification": {
            "confidence_label": human_tier_label(tier),
            "reason_label": human_reason_label(reason) if reason else "Verified",
            "npi_match": {
                "matched": bool(npi),
                "org_name": npi_org_disp,
                "city": npi_city_disp,
                "state": row_d.get("npi_state", ""),
                "phone": row_d.get("npi_phone", ""),
                "last_updated": row_d.get("npi_last_updated", ""),
                "taxonomy": row_d.get("taxonomy_description", ""),
            },
            "website_match": {
                "matched": bool((row_d.get("website") or "").strip()),
                "url": row_d.get("website", ""),
                "source": row_d.get("website_source", ""),
            },
            "size_check": {
                "passed": tier != "E",
                "npi_location_count": row_d.get("npi_location_count", ""),
                "notes": human_reason_label(reason) if tier == "E" else "Passed small-practice size check",
            },
            "email_status": {
                "verdict_label": human_reason_label((row_d.get("email_verdict") or "email_verdict_unknown").lower() or "email_verdict_unknown"),
                "contact_name": contact_disp,
                "contact_title": smart_display_text(row_d.get("contact_title") or row_d.get("authorized_official_title") or ""),
                "contact_form_url": row_d.get("contact_form_url", ""),
            },
            "technical_detail": {
                "tier": tier,
                "reason_code": reason,
                "npi": npi,
                "enterprise_markers": row_d.get("enterprise_markers", ""),
                "email_verdict": row_d.get("email_verdict", ""),
            },
        },
        "draft_preview": {
            "angle": angle,
            "phone_opener": fix_opener_text(render_draft_text(draft_row, "phone", angle, sender_name, postal_address), org_raw=org_raw, org_display=org_disp),
            "email_preview": fix_opener_text(render_draft_text(draft_row, "email", angle, sender_name, postal_address), org_raw=org_raw, org_display=org_disp),
        },
        "crm_fields": {
            "source": row_d.get("source_external_id") or row_d.get("source_type") or "",
            "why_matches_icp": row_d.get("icp_match_reason") or "",
            "enrichment_status": row_d.get("enrichment_status") or ("verified" if tier in ("A", "B", "C") else "needs_research"),
            "contactability_score": int(row_d.get("contactability_score") or 0),
            "assigned_employee": row_d.get("assigned_employee") or "",
            "confidence_level": row_d.get("confidence_level") or ("high" if tier == "A" else ("medium" if tier in ("B", "C") else "low")),
            "social_profiles_json": row_d.get("social_profiles_json") or {},
            "company_size": row_d.get("company_size") or "",
            "location_confidence": row_d.get("location_confidence") or "",
            "lead_notes": row_d.get("lead_notes") or "",
            "source_evidence_extra": row_d.get("source_evidence_extra") or "",
            "email": row_d.get("email") or "",
            "phone": row_d.get("phone") or row_d.get("npi_phone") or "",
            "website": row_d.get("website") or "",
        },
        "activity_logs": {
            "emails": email_logs,
            "calls": call_logs,
            "social": social_logs,
        },
        "quality_flags": lead_flags,
        "outreach": dict(olog) if olog else {},
        "timeline": events,
    }


@router.post("/leads/{signal_id}/action")
def act_on_lead(signal_id: str, payload: LeadActionRequest, request: Request) -> dict[str, Any]:
    """Screen 3 quick actions: add_note, schedule_callback, mark_won, mark_lost, suppress, exclude."""
    engine = request.app.state.engine
    tid = get_tenant_id(request)
    now = datetime.now(timezone.utc)
    act = payload.action.strip().lower()

    if act in ("exclude", "suppress"):
        validate_lead_disqualification(
            engine,
            tenant_id=tid,
            signal_id=signal_id,
            reason=payload.reason,
            employee_name="operator",
        )
        reason = payload.reason.strip()
        ok = exclude_lead_pool_wide(engine, signal_id=signal_id, reason=reason, summary=payload.note.strip() or f"Manually {act}d ({human_reason_label(reason)})", tenant_id=tid)
        if not ok:
            raise HTTPException(status_code=404, detail="Lead not found")
        maybe_sync_csv(request)
        return {"status": "ok", "signal_id": signal_id, "action": act, "stage": "excluded"}

    with engine.begin() as conn:
        row = conn.execute(select(leads).where(leads.c.tenant_id == tid, leads.c.signal_id == signal_id)).mappings().first()
        if not row:
            raise HTTPException(status_code=404, detail="Lead not found")
        row_d = dict(row)

        if act == "add_note":
            if not payload.note.strip():
                raise HTTPException(status_code=400, detail="Note text is required")
            record_lead_event(
                conn, signal_id=signal_id, event_type="note", summary=payload.note.strip(),
                details={"source": "console"}, event_key=f"note:{signal_id}:{now.timestamp():.6f}", tenant_id=tid,
            )
            olog = conn.execute(select(outreach_log).where(outreach_log.c.tenant_id == tid, outreach_log.c.signal_id == signal_id)).mappings().first()
            if olog:
                prev_notes = (olog.get("notes_h") or "").strip()
                new_notes = f"{prev_notes} | {payload.note.strip()}".strip(" |")
                conn.execute(outreach_log.update().where(outreach_log.c.tenant_id == tid, outreach_log.c.signal_id == signal_id).values(notes_h=new_notes))
        elif act == "schedule_callback":
            if not payload.callback_due_utc.strip():
                raise HTTPException(status_code=400, detail="callback_due_utc is required")
            try:
                cb_dt = datetime.fromisoformat(payload.callback_due_utc.replace("Z", "+00:00"))
                if cb_dt.tzinfo is None:
                    cb_dt = cb_dt.replace(tzinfo=timezone.utc)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=f"Invalid callback timestamp: {exc}") from exc
            conn.execute(
                leads.update().where(leads.c.tenant_id == tid, leads.c.signal_id == signal_id)
                .values(stage="callback_due", next_action="Callback due", next_action_date=cb_dt, callback_due_at=cb_dt, updated_at=now)
            )
            record_lead_event(conn, signal_id=signal_id, event_type="callback_scheduled", summary=f"Callback scheduled for {cb_dt.isoformat()}", details={"callback_due_utc": cb_dt.isoformat()}, event_key=f"cb:{signal_id}:{now.timestamp():.6f}", tenant_id=tid)
        elif act == "mark_won":
            conn.execute(
                leads.update().where(leads.c.tenant_id == tid, leads.c.signal_id == signal_id)
                .values(stage="won", next_action="Customer onboarded", next_action_date=now, updated_at=now)
            )
            record_lead_event(conn, signal_id=signal_id, event_type="won", summary=payload.note.strip() or "Marked Won", details={}, event_key=f"won:{signal_id}:{now.strftime('%Y%m%d%H%M')}", tenant_id=tid)
        elif act == "mark_lost":
            conn.execute(
                leads.update().where(leads.c.tenant_id == tid, leads.c.signal_id == signal_id)
                .values(stage="lost", next_action="Closed lost", next_action_date=None, updated_at=now)
            )
            record_lead_event(conn, signal_id=signal_id, event_type="lost", summary=payload.note.strip() or "Marked Lost", details={}, event_key=f"lost:{signal_id}:{now.strftime('%Y%m%d%H%M')}", tenant_id=tid)
        else:
            raise HTTPException(status_code=400, detail=f"Unsupported action: {act}")

    # Enforce 2-won-client pilot stop controller cleanly
    stop_triggered = False
    if act == "mark_won":
        limit_cfg = get_app_setting(engine, "client_stop_limit", {"limit": 2}, tenant_id=tid)
        limit = int((limit_cfg or {}).get("limit") or 2)
        with engine.connect() as conn:
            won_cnt = int(conn.execute(select(func.count()).select_from(leads).where(leads.c.tenant_id == tid, leads.c.stage == "won")).scalar() or 0)
        if won_cnt >= limit:
            stop_triggered = True
            set_app_setting(engine, "global_paused", {"paused": True, "reason": f"Pilot stop limit reached ({won_cnt}/{limit} won clients)"}, tenant_id=tid)
            send_system_guardrail_alert(engine, issue_key="client_stop_limit_reached", message=f"Reached {won_cnt} won clients (limit {limit}). New outreach paused automatically.", tenant_id=tid)

    maybe_sync_csv(request)
    return {"status": "ok", "signal_id": signal_id, "action": act, "stop_controller_triggered": stop_triggered}
