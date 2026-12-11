"""Screen 5 (Hot Leads / Opportunities) FastAPI router."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from src.api.helpers import (
    SCREEN_HELP,
    get_tenant_id,
    maybe_sync_csv,
    record_lead_event,
    serialize_lead_summary,
)
from src.db.schema import leads, opportunities, outreach_log
from src.jobs.alerts import send_hot_lead_alert, send_system_guardrail_alert
from src.jobs.tracking import get_app_setting, set_app_setting

router = APIRouter(prefix="/api", tags=["opportunities"])


class OpportunityDecisionRequest(BaseModel):
    decision: str  # book | mark_won | mark_lost | reply | set_stage
    note: str = ""
    reply_text: str = ""
    stage: str = ""
    value_estimate: str = ""
    due_date: str = ""
    owner_action_needed: str = ""


@router.get("/opportunities")
def list_opportunities(request: Request) -> dict[str, Any]:
    """Screen 5: Only positive, question, referral, meeting-booked, won, or closed opportunities."""
    engine = request.app.state.engine
    tid = get_tenant_id(request)
    stop_limit = int((get_app_setting(engine, "client_stop_limit", {"limit": 2}, tenant_id=tid) or {}).get("limit") or 2)

    with engine.connect() as conn:
        olog_rows = [dict(r) for r in conn.execute(select(outreach_log).where(outreach_log.c.tenant_id == tid)).mappings()]
        olog_by_id = {r["signal_id"]: r for r in olog_rows}
        hot_olog_ids = [
            r["signal_id"]
            for r in olog_rows
            if (r.get("reply_class_h") or "").strip().lower() in ("positive", "question", "referral")
            or (r.get("meeting_booked_h") or "").strip().lower() == "yes"
        ]
        all_opps = [
            dict(r)
            for r in conn.execute(
                select(leads)
                .where(
                    leads.c.tenant_id == tid,
                    or_(
                        leads.c.stage.in_(("hot", "meeting_booked", "won", "lost")),
                        leads.c.signal_id.in_(hot_olog_ids) if hot_olog_ids else leads.c.signal_id == "__none__",
                    ),
                )
                .order_by(leads.c.updated_at.desc(), leads.c.score_num.desc())
            ).mappings()
        ]

        opp_rows = [
            dict(r)
            for r in conn.execute(
                select(opportunities).where(opportunities.c.tenant_id == tid).order_by(opportunities.c.updated_at.desc())
            ).mappings()
        ]

    opp_by_sid = {r["signal_id"]: r for r in opp_rows}
    won_count = sum(1 for r in all_opps if r["stage"] == "won") + sum(
        1 for o in opp_rows if o["stage"] == "won" and o["signal_id"] not in {x["signal_id"] for x in all_opps}
    )
    cards: list[dict[str, Any]] = []
    seen_sids: set[str] = set()
    for r in all_opps:
        seen_sids.add(r["signal_id"])
        o = olog_by_id.get(r["signal_id"], {})
        opp_rec = opp_by_sid.get(r["signal_id"], {})
        summary = serialize_lead_summary(r, o)
        rclass = (o.get("reply_class_h") or "").strip().lower()
        response_text = opp_rec.get("evidence_text") or (o.get("notes_h") or "").strip() or (
            "Meeting booked" if r["stage"] == "meeting_booked" or (o.get("meeting_booked_h") or "").lower() == "yes" else r.get("next_action") or "Expressed interest"
        )
        recommended = opp_rec.get("owner_action_needed") or (
            "Onboard client & stop new outreach if limit reached"
            if r["stage"] == "won"
            else ("Confirm calendar invite & prepare denial audit sample" if r["stage"] == "meeting_booked" else "Reply personally with open calendar slots")
        )
        cards.append(
            {
                **summary,
                "opportunity_id": int(opp_rec["id"]) if opp_rec.get("id") else None,
                "response_class": opp_rec.get("trigger_type") or rclass or ("meeting_booked" if r["stage"] == "meeting_booked" else r["stage"]),
                "response_text": response_text,
                "original_signal_quote": r.get("quote", ""),
                "recommended_next_step": recommended,
                "source_channel": opp_rec.get("source_channel") or r.get("route") or "phone",
                "trigger": opp_rec.get("trigger_type") or rclass or r["stage"],
                "evidence_text": opp_rec.get("evidence_text") or response_text,
                "owner_action_needed": recommended,
                "due_date": opp_rec.get("due_date") or "",
                "opp_stage": opp_rec.get("stage") or ("meeting_scheduled" if r["stage"] == "meeting_booked" else ("won" if r["stage"] == "won" else ("lost" if r["stage"] == "lost" else "new"))),
                "value_estimate": opp_rec.get("value_estimate") or "",
                "notes": opp_rec.get("notes") or "",
                "contact_name": opp_rec.get("contact_name") or r.get("contact_name") or o.get("contact_name") or r.get("authorized_official_name") or "",
                "contact_role": opp_rec.get("contact_role") or r.get("contact_title") or "",
                "contact_email": opp_rec.get("contact_email") or r.get("email") or o.get("email") or "",
                "contact_phone": opp_rec.get("contact_phone") or r.get("phone") or "",
                "actions": ["reply", "book", "mark_won", "mark_lost", "set_stage"],
            }
        )
    for opp_rec in opp_rows:
        if opp_rec["signal_id"] in seen_sids:
            continue
        cards.append(
            {
                "signal_id": opp_rec["signal_id"],
                "organisation": opp_rec.get("lead_name") or opp_rec["signal_id"],
                "specialty": "",
                "city": "",
                "state": "",
                "stage": opp_rec.get("stage") or "new",
                "stage_label": opp_rec.get("stage") or "new",
                "confidence_label": "Manual opportunity",
                "score": 80,
                "opportunity_id": int(opp_rec["id"]),
                "response_class": opp_rec.get("trigger_type") or "positive",
                "response_text": opp_rec.get("evidence_text") or "",
                "original_signal_quote": opp_rec.get("evidence_text") or "",
                "recommended_next_step": opp_rec.get("owner_action_needed") or "Owner review",
                "source_channel": opp_rec.get("source_channel") or "manual",
                "trigger": opp_rec.get("trigger_type") or "positive",
                "evidence_text": opp_rec.get("evidence_text") or "",
                "owner_action_needed": opp_rec.get("owner_action_needed") or "Owner review",
                "due_date": opp_rec.get("due_date") or "",
                "opp_stage": opp_rec.get("stage") or "new",
                "value_estimate": opp_rec.get("value_estimate") or "",
                "notes": opp_rec.get("notes") or "",
                "contact_name": opp_rec.get("contact_name") or "",
                "contact_role": opp_rec.get("contact_role") or "",
                "contact_email": opp_rec.get("contact_email") or "",
                "contact_phone": opp_rec.get("contact_phone") or "",
                "actions": ["reply", "book", "mark_won", "mark_lost", "set_stage"],
            }
        )

    return {
        "screen": "opportunities",
        "help": SCREEN_HELP["opportunities"],
        "won_clients": won_count,
        "client_stop_limit": stop_limit,
        "stop_controller_triggered": won_count >= stop_limit,
        "total": len(cards),
        "items": cards,
    }


@router.post("/opportunities/{signal_id}/decision")
def decide_opportunity(signal_id: str, payload: OpportunityDecisionRequest, request: Request) -> dict[str, Any]:
    """Handle Reply, Book, Mark won, or Mark lost actions on Screen 5."""
    engine = request.app.state.engine
    tid = get_tenant_id(request)
    dec = payload.decision.strip().lower()
    if dec not in ("book", "mark_won", "mark_lost", "reply", "set_stage"):
        raise HTTPException(status_code=400, detail=f"Unsupported decision: {dec}")

    now = datetime.now(timezone.utc)
    now_iso = now.isoformat().replace("+00:00", "Z")
    with engine.begin() as conn:
        ld = conn.execute(select(leads).where(leads.c.tenant_id == tid, leads.c.signal_id == signal_id)).mappings().first()
        if not ld:
            raise HTTPException(status_code=404, detail="Lead not found")
        ld_d = dict(ld)
        olog = conn.execute(select(outreach_log).where(outreach_log.c.tenant_id == tid, outreach_log.c.signal_id == signal_id)).mappings().first()
        existing_opp = conn.execute(select(opportunities).where(opportunities.c.tenant_id == tid, opportunities.c.signal_id == signal_id)).mappings().first()

        opp_stage_val = ""
        if dec == "book":
            opp_stage_val = "meeting_scheduled"
            conn.execute(
                leads.update().where(leads.c.tenant_id == tid, leads.c.signal_id == signal_id)
                .values(stage="meeting_booked", next_action="Attend discovery meeting", next_action_date=now, updated_at=now)
            )
            if olog:
                conn.execute(outreach_log.update().where(outreach_log.c.tenant_id == tid, outreach_log.c.signal_id == signal_id).values(meeting_booked_h="yes", reply_class_h="positive", reply_at_h=olog.get("reply_at_h") or now_iso))
            record_lead_event(conn, signal_id=signal_id, event_type="meeting_booked", summary=payload.note.strip() or "Meeting booked", details={}, event_key=f"booked:{signal_id}:{now.timestamp():.6f}", tenant_id=tid)
        elif dec == "mark_won":
            opp_stage_val = "won"
            conn.execute(
                leads.update().where(leads.c.tenant_id == tid, leads.c.signal_id == signal_id)
                .values(stage="won", next_action="Active client", next_action_date=now, updated_at=now)
            )
            record_lead_event(conn, signal_id=signal_id, event_type="won", summary=payload.note.strip() or "Marked Won", details={}, event_key=f"won:{signal_id}:{now.timestamp():.6f}", tenant_id=tid)
        elif dec == "mark_lost":
            opp_stage_val = "lost"
            conn.execute(
                leads.update().where(leads.c.tenant_id == tid, leads.c.signal_id == signal_id)
                .values(stage="lost", next_action="Closed lost", next_action_date=None, updated_at=now)
            )
            record_lead_event(conn, signal_id=signal_id, event_type="lost", summary=payload.note.strip() or "Marked Lost", details={}, event_key=f"lost:{signal_id}:{now.timestamp():.6f}", tenant_id=tid)
        elif dec == "set_stage":
            st_val = payload.stage.strip().lower()
            if st_val not in ("new", "owner_reviewing", "meeting_scheduled", "proposal_sent", "won", "lost"):
                raise HTTPException(status_code=400, detail="Invalid opportunity stage")
            opp_stage_val = st_val
            lead_stage = "won" if st_val == "won" else ("lost" if st_val == "lost" else ("meeting_booked" if st_val == "meeting_scheduled" else "hot"))
            conn.execute(leads.update().where(leads.c.tenant_id == tid, leads.c.signal_id == signal_id).values(stage=lead_stage, updated_at=now))
        elif dec == "reply":
            opp_stage_val = "owner_reviewing"
            msg = payload.reply_text.strip() or payload.note.strip()
            if not msg:
                raise HTTPException(status_code=400, detail="reply_text or note is required")
            record_lead_event(conn, signal_id=signal_id, event_type="owner_replied", summary=f"Owner note/reply logged: {msg}", details={}, event_key=f"reply:{signal_id}:{now.timestamp():.6f}", tenant_id=tid)

        if existing_opp:
            opp_updates: dict[str, Any] = {"updated_at": now}
            if opp_stage_val:
                opp_updates["stage"] = opp_stage_val
            if payload.value_estimate.strip():
                opp_updates["value_estimate"] = payload.value_estimate.strip()
            if payload.due_date.strip():
                opp_updates["due_date"] = payload.due_date.strip()
            if payload.owner_action_needed.strip():
                opp_updates["owner_action_needed"] = payload.owner_action_needed.strip()
            if payload.note.strip():
                opp_updates["notes"] = payload.note.strip()
            conn.execute(opportunities.update().where(opportunities.c.id == existing_opp["id"]).values(**opp_updates))
        elif opp_stage_val:
            conn.execute(
                opportunities.insert().values(
                    tenant_id=tid,
                    signal_id=signal_id,
                    lead_name=ld_d.get("organisation") or signal_id,
                    contact_name=ld_d.get("contact_name") or "",
                    contact_role=ld_d.get("contact_title") or "",
                    contact_email=ld_d.get("email") or "",
                    contact_phone=ld_d.get("phone") or "",
                    source_channel="manual",
                    trigger_type=dec,
                    evidence_text=payload.reply_text.strip() or payload.note.strip() or dec,
                    owner_action_needed=payload.owner_action_needed.strip() or "Owner follow-up",
                    due_date=payload.due_date.strip() or now.strftime("%Y-%m-%d"),
                    stage=opp_stage_val,
                    value_estimate=payload.value_estimate.strip(),
                    notes=payload.note.strip(),
                    created_at=now,
                    updated_at=now,
                )
            )

    alert_res = {}
    if dec == "book":
        alert_res = send_hot_lead_alert(engine, ld_d, reply_text=payload.note.strip() or "Meeting booked", reply_class="meeting_booked", tenant_id=tid)

    stop_triggered = False
    if dec == "mark_won":
        limit = int((get_app_setting(engine, "client_stop_limit", {"limit": 2}, tenant_id=tid) or {}).get("limit") or 2)
        with engine.connect() as conn:
            won_cnt = int(conn.execute(select(func.count()).select_from(leads).where(leads.c.tenant_id == tid, leads.c.stage == "won")).scalar() or 0)
        if won_cnt >= limit:
            stop_triggered = True
            set_app_setting(engine, "global_paused", {"paused": True, "reason": f"Pilot stop limit reached ({won_cnt}/{limit} won clients)"}, tenant_id=tid)
            send_system_guardrail_alert(engine, issue_key="client_stop_limit_reached", message=f"Reached {won_cnt} won clients (limit {limit}). New outreach paused automatically.", tenant_id=tid)

    maybe_sync_csv(request)
    return {"status": "ok", "signal_id": signal_id, "decision": dec, "stop_controller_triggered": stop_triggered, "alert": alert_res}
