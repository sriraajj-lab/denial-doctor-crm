"""Screen 4 (Call Desk & One-Click Outcome Logging) FastAPI router."""
from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from src.api.helpers import (
    SCREEN_HELP,
    STATE_IANA_TZ,
    clean_quote_for_display,
    compute_live_call_window,
    fix_opener_text,
    get_active_call_list_state,
    get_tenant_id,
    maybe_sync_csv,
    record_lead_event,
    smart_display_text,
    specialty_label,
)
from src.common import compute_signal_strength
from src.db.labels import human_tier_label, signal_strength_label
from src.db.schema import (
    call_sheet,
    leads,
    manual_call_logs,
    opportunities,
    outreach_log,
    research_queue,
)
from src.jobs.alerts import send_hot_lead_alert, send_system_guardrail_alert
from src.jobs.tracking import get_app_setting, set_app_setting
from src.pipeline.drafts import render_draft_text
from src.pipeline.resolve import to_state_abbr

router = APIRouter(prefix="/api", tags=["calls"])

ALLOWED_CALL_OUTCOMES = {
    "no_answer": "No answer",
    "voicemail": "Voicemail left",
    "gatekeeper": "Reached gatekeeper",
    "wrong_number": "Wrong number",
    "reached_dm": "Reached decision-maker",
    "interested": "Interested",
    "not_interested": "Not interested",
    "callback": "Callback scheduled",
    "meeting_booked": "Meeting booked",
}

TZ_ORDER = {"EST": 1, "CST": 2, "MST": 3, "PST": 4, "AKST": 5, "HST": 6, "US-TZ": 7}


class CallOutcomeRequest(BaseModel):
    outcome: str
    contact_name: str = ""
    contact_role: str = ""
    direct_email: str = ""
    notes: str = ""
    callback_local_iso: str = ""
    callback_at_utc: str = ""
    minutes_spent: int = 3


def _build_gatekeeper_script(row: dict[str, Any], sender_name: str) -> str:
    org = smart_display_text((row.get("organisation") or "").strip()) or "your practice"
    named = smart_display_text((row.get("named_contact") or "").strip())
    target = named or "the Office Manager or Billing Manager"
    return (
        f"Hi, this is {sender_name}. Could you connect me with {target} regarding the billing "
        f"support position {org} recently posted?"
    )


@router.get("/calls")
def get_calls_desk(request: Request) -> dict[str, Any]:
    """Screen 4: Time-zone grouped call queue with live local status, scripts, and session counters."""
    engine = request.app.state.engine
    tid = get_tenant_id(request)
    now = datetime.now(timezone.utc)
    today_prefix = now.strftime("%Y-%m-%d")
    sender_name = (os.getenv("SENDER_NAME") or "Rajesh").strip()
    postal_address = (os.getenv("POSTAL_ADDRESS") or "").strip()

    with engine.connect() as conn:
        call_state = get_active_call_list_state(conn, tid)
        active_rows = (
            call_state["sprint20_rows"]
            if call_state["active_list_name"] == "sprint20"
            else call_state["next_sprint_rows"]
        )
        lead_map = {
            r["signal_id"]: dict(r)
            for r in conn.execute(select(leads).where(leads.c.tenant_id == tid)).mappings()
        }
        olog_map = {
            r["signal_id"]: dict(r)
            for r in conn.execute(select(outreach_log).where(outreach_log.c.tenant_id == tid)).mappings()
        }

    cards: list[dict[str, Any]] = []
    tz_buckets: dict[str, list[dict[str, Any]]] = {}

    for r in active_rows:
        sid = (r.get("signal_id") or "").strip()
        ld = lead_map.get(sid, {})
        olog = olog_map.get(sid, {})
        win = compute_live_call_window(r.get("state") or "", now_utc=now)
        tz_key = win["timezone"]
        tier = (r.get("tier") or ld.get("eligibility_tier") or "B").upper()
        org_raw = (r.get("organisation") or "").strip()
        org_disp = smart_display_text(org_raw)
        city_disp = smart_display_text(r.get("city", ""), is_city=True)
        named_contact_disp = smart_display_text((r.get("named_contact") or ld.get("contact_name") or "").strip())
        sig_job_title = smart_display_text((r.get("signal_job_title") or ld.get("job_title") or "").strip())
        opener_raw = (r.get("opener_text") or "").strip() or (
            render_draft_text({**ld, "organisation": org_disp, "job_title": sig_job_title}, "phone", r.get("angle") or "A", sender_name, postal_address)
            if ld
            else ""
        )
        opener = fix_opener_text(opener_raw, org_raw=org_raw, org_display=org_disp)
        typ = (r.get("signal_type") or ld.get("source_type") or "").strip()
        sig_str = (r.get("signal_strength") or ld.get("signal_strength") or compute_signal_strength(sig_job_title)).strip().lower() or "weak"
        card = {
            "signal_id": sid,
            "row_order": r["row_order"],
            "organisation": org_disp,
            "specialty": specialty_label(r.get("specialty") or ""),
            "city": city_disp,
            "state": r.get("state", ""),
            "timezone": tz_key,
            "local_time_now": win["local_time_now"],
            "call_window_ist": r.get("best_local_call_window_ist") or win["call_window_ist"],
            "live_status": win["status"],
            "live_badge": win["badge"],
            "phone": r.get("phone") or ld.get("phone") or "",
            "named_contact": named_contact_disp,
            "signal_job_title": sig_job_title,
            "signal_strength": sig_str,
            "signal_strength_label": signal_strength_label(sig_str),
            "signal_type": typ,
            "signal_date": r.get("signal_date") or "",
            "verbatim_signal_quote": clean_quote_for_display(r.get("verbatim_signal_quote") or ld.get("quote") or ""),
            "confidence_label": human_tier_label(tier),
            "score": int(float(r.get("score") or ld.get("score_num") or 0)),
            "angle": r.get("angle") or "A",
            "opener_text": opener,
            "gatekeeper_script": _build_gatekeeper_script({"organisation": org_disp, "named_contact": named_contact_disp}, sender_name),
            "previous_attempts": int(str(olog.get("call_attempts_h") or "0") or 0),
            "last_outcome": (olog.get("call_outcome_h") or "").strip(),
            "last_called_at": (olog.get("sent_at_h") or "").strip(),
            "notes": (olog.get("notes_h") or "").strip(),
            "outcome_buttons": [{"code": k, "label": v} for k, v in ALLOWED_CALL_OUTCOMES.items()],
        }
        cards.append(card)
        tz_buckets.setdefault(tz_key, []).append(card)

    tz_groups = [
        {"timezone": tz, "calls": tz_buckets[tz]}
        for tz in sorted(tz_buckets.keys(), key=lambda x: TZ_ORDER.get(x, 9))
    ]

    # Session counter computed directly from DB outreach_log entries updated today
    dials_today = 0
    connects_today = 0
    dms_today = 0
    interested_today = 0
    for o in olog_map.values():
        sent_at = (o.get("sent_at_h") or "").strip()
        if sent_at.startswith(today_prefix):
            dials_today += 1
            oc = (o.get("call_outcome_h") or "").strip().lower()
            if oc in ("gatekeeper", "reached_dm", "interested", "callback", "meeting_booked"):
                connects_today += 1
            if oc in ("reached_dm", "interested", "meeting_booked"):
                dms_today += 1
            if oc in ("interested", "meeting_booked") or (o.get("reply_class_h") or "").lower() in ("positive", "question", "referral"):
                interested_today += 1

    return {
        "screen": "calls",
        "help": SCREEN_HELP["calls"],
        "active_list_name": call_state["active_list_name"],
        "active_list_label": call_state["active_list_label"],
        "daily_list_active": call_state["daily_list_active"],
        "sprint20_progress": {
            "logged": call_state["sprint20_logged"],
            "total": call_state["sprint20_total"],
            "all_done": call_state["all_sprint20_logged"],
        },
        "next_sprint_queued_count": len(call_state["next_sprint_rows"]),
        "session_counter": {
            "dials": dials_today,
            "connects": connects_today,
            "decision_makers": dms_today,
            "interested": interested_today,
        },
        "total_calls": len(cards),
        "tz_groups": tz_groups,
    }


@router.post("/calls/{signal_id}/outcome")
def log_call_outcome(signal_id: str, payload: CallOutcomeRequest, request: Request) -> dict[str, Any]:
    """Screen 4: One-click call outcome logging, syncing outreach_log (H) cols, leads, alerts & CSVs."""
    engine = request.app.state.engine
    tid = get_tenant_id(request)
    oc = payload.outcome.strip().lower()
    if oc not in ALLOWED_CALL_OUTCOMES:
        raise HTTPException(status_code=400, detail=f"Invalid call outcome: {oc}")

    now = datetime.now(timezone.utc)
    now_iso = now.isoformat().replace("+00:00", "Z")

    with engine.begin() as conn:
        ld = conn.execute(select(leads).where(leads.c.tenant_id == tid, leads.c.signal_id == signal_id)).mappings().first()
        cs_row = conn.execute(select(call_sheet).where(call_sheet.c.tenant_id == tid, call_sheet.c.signal_id == signal_id).limit(1)).mappings().first()
        if not ld and not cs_row:
            raise HTTPException(status_code=404, detail="Lead or call sheet row not found for signal_id")

        base_row = dict(ld) if ld else dict(cs_row)  # type: ignore[arg-type]
        olog = conn.execute(select(outreach_log).where(outreach_log.c.tenant_id == tid, outreach_log.c.signal_id == signal_id)).mappings().first()
        prev_attempts = int(str((olog or {}).get("call_attempts_h") or "0") or 0)
        prev_notes = ((olog or {}).get("notes_h") or "").strip()
        note_add = payload.notes.strip()
        if payload.contact_role.strip():
            note_add = f"[{payload.contact_role.strip()}] {note_add}".strip()
        merged_notes = f"{prev_notes} | {note_add}".strip(" |") if note_add else prev_notes

        cb_due_utc: datetime | None = None
        if oc == "callback":
            raw_ts = payload.callback_at_utc.strip() or payload.callback_local_iso.strip()
            if not raw_ts:
                raise HTTPException(status_code=400, detail="Callback outcome requires callback date/time")
            try:
                parsed = datetime.fromisoformat(raw_ts.replace("Z", "+00:00"))
                if parsed.tzinfo is None:
                    abbr = to_state_abbr(base_row.get("state") or "")
                    iana = STATE_IANA_TZ.get(abbr, "America/Chicago")
                    parsed = parsed.replace(tzinfo=ZoneInfo(iana))
                cb_due_utc = parsed.astimezone(timezone.utc)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=f"Invalid callback timestamp: {exc}") from exc

        # Build updated (H) fields
        reply_at_h = (olog or {}).get("reply_at_h") or ""
        reply_class_h = (olog or {}).get("reply_class_h") or ""
        meeting_booked_h = (olog or {}).get("meeting_booked_h") or ""
        if oc == "interested":
            reply_at_h = now_iso
            reply_class_h = "positive"
        elif oc == "meeting_booked":
            reply_at_h = now_iso
            reply_class_h = "positive"
            meeting_booked_h = "yes"
        elif oc == "not_interested":
            reply_at_h = now_iso
            reply_class_h = "not_interested"

        olog_vals = {
            "tenant_id": tid,
            "signal_id": signal_id,
            "organisation": base_row.get("organisation", ""),
            "specialty": base_row.get("specialty", ""),
            "state": base_row.get("state", ""),
            "signal_type": base_row.get("source_type") or base_row.get("signal_type") or "JOB-RCM",
            "signal_date": base_row.get("signal_date", ""),
            "score": str(base_row.get("score") or "0"),
            "potential": base_row.get("band") or "",
            "route": base_row.get("route") or "phone",
            "angle": base_row.get("angle") or "A",
            "contact_name": payload.contact_name.strip() or (olog or {}).get("contact_name") or base_row.get("contact_name") or "",
            "email": payload.direct_email.strip() or (olog or {}).get("email") or base_row.get("email") or "",
            "email_verdict": base_row.get("email_verdict") or "",
            "phone": "" if oc == "wrong_number" else (base_row.get("phone") or (olog or {}).get("phone") or ""),
            "draft_ref": (olog or {}).get("draft_ref") or base_row.get("draft_ref") or "",
            "sent_at_h": now_iso,
            "channel_used_h": "phone",
            "call_attempts_h": str(prev_attempts + 1),
            "call_outcome_h": oc,
            "reply_at_h": reply_at_h,
            "reply_class_h": reply_class_h,
            "meeting_booked_h": meeting_booked_h,
            "human_minutes_spent_h": str(payload.minutes_spent),
            "notes_h": merged_notes,
        }
        stmt = pg_insert(outreach_log).values(olog_vals)
        stmt = stmt.on_conflict_do_update(
            index_elements=["tenant_id", "signal_id"],
            set_={k: v for k, v in olog_vals.items() if k not in ("tenant_id", "signal_id")} | {"updated_at": now},
        )
        conn.execute(stmt)

        # Update leads row cleanly according to exact Screen 4 button state rules
        if ld:
            lead_updates: dict[str, Any] = {"last_called_at": now, "updated_at": now}
            if payload.contact_name.strip():
                lead_updates["contact_name"] = payload.contact_name.strip()
            if payload.contact_role.strip():
                lead_updates["contact_title"] = payload.contact_role.strip()
            if payload.direct_email.strip():
                lead_updates["email"] = payload.direct_email.strip()

            if oc == "wrong_number":
                lead_updates.update(
                    {
                        "phone": "",
                        "phone_note": "wrong_number",
                        "eligibility_tier": "D",
                        "eligibility_reason": "unresolved:wrong_number",
                        "stage": "research",
                        "selected": "false",
                        "next_action": "Find correct phone number",
                        "next_action_date": now,
                    }
                )
                # Ensure wrong-number lead also enters research_queue and leaves next_sprint
                conn.execute(delete(call_sheet).where(call_sheet.c.tenant_id == tid, call_sheet.c.signal_id == signal_id, call_sheet.c.list_name == "next_sprint"))
                rq_cols = {c.name for c in research_queue.columns if c.name != "imported_at"}
                rq_vals = {k: v for k, v in {**dict(ld), **lead_updates}.items() if k in rq_cols}
                conn.execute(
                    pg_insert(research_queue).values(rq_vals).on_conflict_do_update(
                        index_elements=["tenant_id", "signal_id"],
                        set_={"phone": "", "phone_note": "wrong_number", "eligibility_tier": "D", "eligibility_reason": "unresolved:wrong_number"},
                    )
                )
            elif oc == "callback":
                lead_updates.update(
                    {
                        "stage": "callback_due",
                        "callback_due_at": cb_due_utc,
                        "next_action": f"Call back {payload.contact_name.strip() or 'contact'}",
                        "next_action_date": cb_due_utc,
                    }
                )
            elif oc == "interested":
                lead_updates.update(
                    {
                        "stage": "hot",
                        "next_action": "Follow up and book intro call",
                        "next_action_date": now,
                    }
                )
            elif oc == "meeting_booked":
                lead_updates.update(
                    {
                        "stage": "meeting_booked",
                        "next_action": "Attend booked meeting",
                        "next_action_date": now,
                    }
                )
            elif oc == "not_interested":
                lead_updates.update(
                    {
                        "stage": "lost",
                        "next_action": "None",
                        "next_action_date": None,
                    }
                )
            else:
                lead_updates.update(
                    {
                        "stage": "waiting_reply",
                        "next_action": f"Follow up after {ALLOWED_CALL_OUTCOMES[oc].lower()}",
                        "next_action_date": now,
                    }
                )
            conn.execute(leads.update().where(leads.c.tenant_id == tid, leads.c.signal_id == signal_id).values(**lead_updates))

        conn.execute(
            manual_call_logs.insert().values(
                tenant_id=tid,
                signal_id=signal_id,
                number_called="" if oc == "wrong_number" else (base_row.get("phone") or (olog or {}).get("phone") or ""),
                called_by="operator",
                called_at=now,
                outcome=oc,
                contact_name=payload.contact_name.strip() or base_row.get("contact_name") or "",
                contact_role=payload.contact_role.strip() or base_row.get("contact_title") or "",
                notes=note_add,
                callback_date=cb_due_utc.strftime("%Y-%m-%d") if cb_due_utc else "",
                owner_takeover_needed=(oc in ("interested", "meeting_booked")),
            )
        )
        if oc in ("interested", "meeting_booked"):
            existing_opp = conn.execute(
                select(opportunities.c.id).where(
                    opportunities.c.tenant_id == tid,
                    opportunities.c.signal_id == signal_id,
                    opportunities.c.stage.notin_(("won", "lost")),
                )
            ).scalar_one_or_none()
            if existing_opp is None:
                conn.execute(
                    opportunities.insert().values(
                        tenant_id=tid,
                        signal_id=signal_id,
                        lead_name=base_row.get("organisation") or signal_id,
                        contact_name=payload.contact_name.strip() or base_row.get("contact_name") or "",
                        contact_role=payload.contact_role.strip() or base_row.get("contact_title") or "",
                        contact_email=payload.direct_email.strip() or base_row.get("email") or "",
                        contact_phone=base_row.get("phone") or "",
                        source_channel="phone",
                        trigger_type=oc,
                        evidence_text=note_add or ALLOWED_CALL_OUTCOMES[oc],
                        owner_action_needed="Owner follow-up or meeting confirmation",
                        due_date=now.strftime("%Y-%m-%d"),
                        stage="meeting_scheduled" if oc == "meeting_booked" else "new",
                        created_at=now,
                        updated_at=now,
                    )
                )

        record_lead_event(
            conn,
            signal_id=signal_id,
            event_type="call_logged",
            summary=f"Call attempt #{prev_attempts + 1}: {ALLOWED_CALL_OUTCOMES[oc]}" + (f" ({note_add})" if note_add else ""),
            details={"outcome": oc, "attempt": prev_attempts + 1, "callback_due_utc": cb_due_utc.isoformat() if cb_due_utc else None},
            event_key=f"call:{signal_id}:{now.timestamp():.6f}",
            tenant_id=tid,
        )

    alert_res: dict[str, Any] = {}
    if oc in ("interested", "meeting_booked"):
        alert_res = send_hot_lead_alert(
            engine,
            {**base_row, "contact_name": payload.contact_name or base_row.get("contact_name", ""), "contact_title": payload.contact_role or base_row.get("contact_title", "")},
            reply_text=payload.notes.strip() or ALLOWED_CALL_OUTCOMES[oc],
            reply_class=oc,
            tenant_id=tid,
        )

    maybe_sync_csv(request)
    return {"status": "ok", "signal_id": signal_id, "outcome": oc, "label": ALLOWED_CALL_OUTCOMES[oc], "alert": alert_res}
