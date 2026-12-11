"""Screen 1 (Today home) FastAPI router."""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Request
from sqlalchemy import func, select

from src.api.helpers import (
    SCREEN_HELP,
    get_active_call_list_state,
    get_tenant_id,
)
from src.db.labels import human_reason_label
from src.db.schema import (
    business_profiles,
    dead_letters,
    leads,
    outreach_log,
    review_queue,
    signals_accepted,
    signals_raw,
    signals_rejected,
    source_quotas,
    workflow_runs,
)
from src.jobs.tracking import get_app_setting, inspect_key_presence
from src.common import today_iso

router = APIRouter(prefix="/api", tags=["today"])

_SOURCE_DISPLAY: dict[str, str] = {
    "adzuna": "Adzuna",
    "jobspy": "Public job boards (Indeed)",
    "reddit": "Reddit community",
    "manual": "Manual signals",
}


def _human_elapsed(dt: datetime | None, now: datetime) -> str:
    if dt is None:
        return "not yet run"
    secs = max(0, int((now - dt).total_seconds()))
    if secs < 60:
        return f"{secs}s ago"
    mins = secs // 60
    if mins < 60:
        return f"{mins} minute{'s' if mins != 1 else ''} ago"
    hrs = mins // 60
    return f"{hrs} hour{'s' if hrs != 1 else ''} ago"


@router.get("/today")
def get_today(request: Request) -> dict[str, Any]:
    """Screen 1: Is it working, and does anything need me?"""
    engine = request.app.state.engine
    tid = get_tenant_id(request)
    now = datetime.now(timezone.utc)
    cutoff_7d = (now - timedelta(days=7)).strftime("%Y-%m-%d")
    today_str = today_iso()

    keys = inspect_key_presence()
    paused_cfg = get_app_setting(engine, "global_paused", {"paused": False, "reason": ""}, tenant_id=tid)
    stop_limit = int((get_app_setting(engine, "client_stop_limit", {"limit": 2}, tenant_id=tid) or {}).get("limit") or 2)

    with engine.connect() as conn:
        prof = conn.execute(select(business_profiles).where(business_profiles.c.tenant_id == tid)).mappings().first()
        raw_cnt = int(conn.execute(select(func.count()).select_from(signals_raw).where(signals_raw.c.tenant_id == tid)).scalar() or 0)
        acc_cnt = int(conn.execute(select(func.count()).select_from(signals_accepted).where(signals_accepted.c.tenant_id == tid)).scalar() or 0)
        rej_rows = list(conn.execute(select(signals_rejected.c.signal_id, signals_rejected.c.reject_code).where(signals_rejected.c.tenant_id == tid)).mappings())
        rev_ids = [r[0] for r in conn.execute(select(review_queue.c.signal_id).where(review_queue.c.tenant_id == tid)).all()]
        all_leads = [dict(r) for r in conn.execute(select(leads).where(leads.c.tenant_id == tid)).mappings()]
        all_ologs = [dict(r) for r in conn.execute(select(outreach_log).where(outreach_log.c.tenant_id == tid)).mappings()]
        pending_dl_rows = [dict(r) for r in conn.execute(select(dead_letters).where(dead_letters.c.tenant_id == tid, dead_letters.c.status == "pending")).mappings()]
        quotas = [dict(r) for r in conn.execute(select(source_quotas).where(source_quotas.c.tenant_id == tid, source_quotas.c.period_date == today_str)).mappings()]
        last_collect = conn.execute(
            select(workflow_runs.c.finished_at, workflow_runs.c.started_at, workflow_runs.c.status)
            .where(workflow_runs.c.tenant_id == tid, workflow_runs.c.job_name == "collect_signals", workflow_runs.c.status != "running")
            .order_by(workflow_runs.c.started_at.desc())
            .limit(1)
        ).mappings().first()
        call_state = get_active_call_list_state(conn, tid)

    # Funnel metrics (strictly backed by exact IDs & drill-down links)
    buyer_ids = [r["signal_id"] for r in all_leads if (r.get("eligibility_tier") or "") != "E"]
    confirmed_ids = [r["signal_id"] for r in all_leads if (r.get("eligibility_tier") or "") in ("A", "B", "C")]
    reachable_ids = [r["signal_id"] for r in all_leads if (r.get("eligibility_tier") or "") in ("A", "B", "C") and ((r.get("phone") or "").strip() or (r.get("npi_phone") or "").strip() or (r.get("contact_form_url") or "").strip())]
    excluded_leads = [r for r in all_leads if (r.get("eligibility_tier") or "") == "E"]

    olog_by_id = {r["signal_id"]: r for r in all_ologs}
    contacted_ids = [r["signal_id"] for r in all_ologs if (r.get("sent_at_h") or "").strip() or str(r.get("call_attempts_h") or "").strip() not in ("", "0")]
    replied_ids = [r["signal_id"] for r in all_ologs if (r.get("reply_at_h") or "").strip() or (r.get("reply_class_h") or "").strip()]
    interested_ids = [r["signal_id"] for r in all_ologs if (r.get("reply_class_h") or "").strip().lower() in ("positive", "question", "referral")]
    # Include DB stage hot/won/meeting_booked cleanly
    for l in all_leads:
        if l["stage"] in ("hot", "meeting_booked", "won") and l["signal_id"] not in interested_ids:
            interested_ids.append(l["signal_id"])
    booked_ids = [r["signal_id"] for r in all_ologs if (r.get("meeting_booked_h") or "").strip().lower() == "yes"]
    for l in all_leads:
        if l["stage"] in ("meeting_booked", "won") and l["signal_id"] not in booked_ids:
            booked_ids.append(l["signal_id"])

    won_count = sum(1 for l in all_leads if l["stage"] == "won")
    hot_ids = [l["signal_id"] for l in all_leads if l["stage"] in ("hot", "meeting_booked")]
    callbacks_due_rows = [l for l in all_leads if l.get("callback_due_at") and l["callback_due_at"] <= now + timedelta(days=1) and l["stage"] not in ("won", "lost", "excluded")]

    # Drop-off breakdown in plain English
    gate_reason_counts = Counter((r["reject_code"] or "unknown") for r in rej_rows)
    tier_e_reason_counts = Counter(((r.get("eligibility_reason") or "excluded").split(":", 1)[0]) for r in excluded_leads)

    # Status dot logic (honest: interrupted-resumed jobs and expected unconfigured channels never stay amber/red)
    failed_sources = [q for q in quotas if q.get("status") == "failed"]
    paused_caps = [q for q in quotas if q.get("status") == "paused_cap"]
    broken_model_key = not bool((keys.get("model_llm") or {}).get("configured"))
    prof_d = dict(prof) if prof else {"tenant_id": tid, "business_name": tid, "subdomain": "", "status": "needs_business_info"}
    prof_name = prof_d.get("business_name") or tid
    prof_status = prof_d.get("status") or "needs_business_info"
    needs_info_msg = (
        f"{prof_name} needs business information before lead generation can begin."
        if prof_status != "active"
        else ""
    )

    if prof_status != "active":
        dot = "amber"
        status_text = "Lead generation on hold until business details and target customers are saved."
    elif paused_cfg.get("paused") or won_count >= stop_limit:
        dot = "amber"
        status_text = f"Paused: {paused_cfg.get('reason') or 'Pilot client limit reached (won clients capped).'}"
    elif failed_sources or broken_model_key:
        dot = "red"
        broken_names = [_SOURCE_DISPLAY.get(q["source_name"], q["source_name"].capitalize()) for q in failed_sources] + (["Classifier key"] if broken_model_key else [])
        status_text = f"Attention needed: {', '.join(broken_names)} failed or missing."
    elif pending_dl_rows:
        dot = "amber"
        last_dt = last_collect["finished_at"] or last_collect["started_at"] if last_collect else None
        status_text = f"Running with {len(pending_dl_rows)} item{'s' if len(pending_dl_rows) != 1 else ''} needing attention. Last signal check {_human_elapsed(last_dt, now)}."
    elif paused_caps:
        dot = "green"
        last_dt = last_collect["finished_at"] or last_collect["started_at"] if last_collect else None
        names = ", ".join(_SOURCE_DISPLAY.get(q["source_name"], q["source_name"].capitalize()) for q in paused_caps)
        status_text = f"Running normally. {names}: Paused until tomorrow: daily limit reached. Last signal check {_human_elapsed(last_dt, now)}."
    else:
        dot = "green"
        last_dt = last_collect["finished_at"] or last_collect["started_at"] if last_collect else None
        status_text = f"Running normally. Last signal check {_human_elapsed(last_dt, now)}."

    # Needs-you box: strictly today-decision items ONLY (hot leads, callbacks due today, approvals waiting,
    # broken keys or sources, paused guard rails, and genuine unresolved failures; NEVER daily review_queue)
    approvals_waiting_ids = [
        l["signal_id"]
        for l in all_leads
        if (l.get("route") or "").lower() == "linkedin"
        and (l.get("draft_ref") or "").strip()
        and l.get("stage") in ("ready", "queued")
        and not ((olog_by_id.get(l["signal_id"]) or {}).get("sent_at_h") or "").strip()
    ]
    needs_you: list[dict[str, Any]] = []
    if prof_status != "active":
        needs_you.append(
            {
                "type": "profile_incomplete",
                "count": 1,
                "label": "Save target customers, services, and exclusions to activate lead generation.",
                "action_label": "Complete business profile",
                "drilldown_url": "/profile",
            }
        )
    if hot_ids:
        needs_you.append({"type": "hot_leads", "count": len(hot_ids), "label": f"{len(hot_ids)} hot lead{'s' if len(hot_ids) != 1 else ''} waiting for reply or booking", "action_label": "Open hot leads", "drilldown_url": "/opportunities", "signal_ids": hot_ids})
    if callbacks_due_rows:
        cb_ids = [r["signal_id"] for r in callbacks_due_rows]
        needs_you.append({"type": "callbacks_due", "count": len(cb_ids), "label": f"{len(cb_ids)} callback{'s' if len(cb_ids) != 1 else ''} due today", "action_label": "Open calls", "drilldown_url": "/leads?filter=callback_due", "signal_ids": cb_ids})
    if approvals_waiting_ids:
        needs_you.append({"type": "approvals_waiting", "count": len(approvals_waiting_ids), "label": f"{len(approvals_waiting_ids)} approval{'s' if len(approvals_waiting_ids) != 1 else ''} waiting", "action_label": "Review approvals", "drilldown_url": "/leads?filter=waiting_approval", "signal_ids": approvals_waiting_ids[:50]})
    if prof_status == "active" and (paused_cfg.get("paused") or won_count >= stop_limit):
        needs_you.append({"type": "paused_guardrail", "count": 1, "label": f"Outreach paused: {paused_cfg.get('reason') or 'Pilot client limit reached'}", "action_label": "Inspect", "drilldown_url": "/health"})
    if failed_sources or broken_model_key:
        broken_parts = [f"{_SOURCE_DISPLAY.get(q['source_name'], q['source_name'])} source" for q in failed_sources] + (["classifier key"] if broken_model_key else [])
        needs_you.append({"type": "broken_sources", "count": len(broken_parts), "label": f"Broken setup: {', '.join(broken_parts)}", "action_label": "Inspect", "drilldown_url": "/health"})
    if pending_dl_rows:
        needs_you.append({"type": "failed_items", "count": len(pending_dl_rows), "label": f"{len(pending_dl_rows)} failed item{'s' if len(pending_dl_rows) != 1 else ''} need a quick check", "action_label": "Inspect", "drilldown_url": "/health", "dead_letter_ids": [d["id"] for d in pending_dl_rows[:50]]})

    # Active call queue summary (Fix 3: Sprint 20 active vs Next sprint)
    active_rows = call_state["sprint20_rows"] if call_state["active_list_name"] == "sprint20" else call_state["next_sprint_rows"]
    remaining_calls = [r for r in active_rows if not ((olog_by_id.get(r["signal_id"]) or {}).get("call_outcome_h") or "").strip()]
    first_call_ist = remaining_calls[0]["best_local_call_window_ist"] if remaining_calls else (active_rows[0]["best_local_call_window_ist"] if active_rows else "20:00 IST")

    # Channel cards (honest states per Section 0 & Screen 1)
    q_by_src = {q["source_name"]: q for q in quotas}
    reddit_q = q_by_src.get("reddit")
    if keys["reddit_oauth"]["configured"]:
        reddit_state = ("paused" if (reddit_q and reddit_q.get("status") == "paused_cap") else "on")
        reddit_note = reddit_q["last_error"] if (reddit_q and reddit_q.get("last_error")) else "Connected and collecting."
    else:
        reddit_state = "not_connected"
        reddit_note = "Not connected: Reddit account keys are empty in settings. Paste post links manually for now."

    channels = [
        {"channel": "email", "name": "Email", "state": "manual_only", "note": "Manual only: employees send from outreach inbox and log replies in CRM (automatic sending permanently disabled)."},
        {"channel": "phone", "name": "Phone", "state": "on", "note": f"Manual queue active: {len(remaining_calls)} of {len(active_rows)} calls ready in {call_state['active_list_label']} (no auto-dialer)."},
        {"channel": "linkedin", "name": "LinkedIn", "state": "approval_only", "note": "Manual only: log LinkedIn profile views, requests, replies, and DMs inside Workspace."},
        {"channel": "reddit", "name": "Reddit", "state": reddit_state, "note": reddit_note},
        {"channel": "facebook", "name": "Facebook", "state": "manual_only", "note": "Manual social logging active (no browser automation)."},
        {"channel": "x", "name": "X", "state": "manual_only", "note": "Manual social logging active (no auto-DM or auto-posting)."},
    ]

    return {
        "screen": "today",
        "help": SCREEN_HELP["today"],
        "profile": {
            "tenant_id": tid,
            "business_name": prof_name,
            "subdomain": prof_d.get("subdomain") or "",
            "status": prof_status,
            "needs_business_info": prof_status != "active",
            "needs_business_info_message": needs_info_msg,
            "automation_enabled": False,
        },
        "window_days": 7,
        "window_start": cutoff_7d,
        "status_line": {"dot": dot, "text": status_text, "global_paused": bool(paused_cfg.get("paused")), "won_clients": won_count, "client_stop_limit": stop_limit},
        "needs_you": {
            "empty_message": "Nothing needs you. The system is running.",
            "total_items": sum(x["count"] for x in needs_you),
            "items": needs_you,
        },
        "funnel": [
            {
                "stage": "signals_found",
                "label": "Signals found",
                "count": raw_cnt,
                "drilldown_url": "/leads?filter=all",
                "dropoff_count": max(0, raw_cnt - acc_cnt),
                "dropoff_label": f"{max(0, raw_cnt - acc_cnt):,} filtered out during screening (why?)" if raw_cnt > acc_cnt else "",
                "why_breakdown": [
                    {"reason_code": code, "label": human_reason_label(code), "count": cnt, "drilldown_url": f"/leads?filter=rejected&reason={code}"}
                    for code, cnt in gate_reason_counts.most_common()
                ],
            },
            {
                "stage": "real_buyers",
                "label": "Real buyers",
                "count": len(buyer_ids),
                "signal_ids": buyer_ids[:50],
                "drilldown_url": "/leads?filter=all",
                "dropoff_count": len(excluded_leads),
                "dropoff_label": (
                    f"{acc_cnt:,} passed screening ({len(buyer_ids)} active buyers, "
                    f"{len(excluded_leads)} excluded after checking, {len(rev_ids)} waiting review"
                    + (f", {max(0, acc_cnt - len(buyer_ids) - len(excluded_leads) - len(rev_ids))} non-buyer roles)"
                       if acc_cnt > (len(buyer_ids) + len(excluded_leads) + len(rev_ids)) else ")")
                ),
                "why_breakdown": [
                    {"reason_code": code, "label": human_reason_label(code), "count": cnt, "drilldown_url": f"/leads?filter=excluded&reason={code}"}
                    for code, cnt in tier_e_reason_counts.most_common()
                ],
            },
            {"stage": "practice_confirmed", "label": "Practice confirmed", "count": len(confirmed_ids), "signal_ids": confirmed_ids[:50], "drilldown_url": "/leads?filter=ready"},
            {"stage": "reachable", "label": "Reachable", "count": len(reachable_ids), "signal_ids": reachable_ids[:50], "drilldown_url": "/leads?filter=ready"},
            {"stage": "contacted", "label": "Contacted", "count": len(contacted_ids), "signal_ids": contacted_ids[:50], "drilldown_url": "/leads?filter=waiting_reply"},
            {"stage": "replied", "label": "Replied", "count": len(replied_ids), "signal_ids": replied_ids[:50], "drilldown_url": "/opportunities"},
            {"stage": "interested", "label": "Interested", "count": len(interested_ids), "signal_ids": interested_ids[:50], "drilldown_url": "/opportunities"},
            {"stage": "meeting_booked", "label": "Meeting booked", "count": len(booked_ids), "signal_ids": booked_ids[:50], "drilldown_url": "/opportunities"},
        ],
        "tonight_calls": {
            "active_list_name": call_state["active_list_name"],
            "active_list_label": call_state["active_list_label"],
            "count": len(remaining_calls),
            "total_in_list": len(active_rows),
            "first_call_time_ist": first_call_ist,
            "daily_list_active": call_state["daily_list_active"],
            "sprint20_logged": call_state["sprint20_logged"],
            "sprint20_total": call_state["sprint20_total"],
            "next_sprint_queued_count": len(call_state["next_sprint_rows"]),
            "next_sprint_label": "Next sprint",
            "cta_url": "/calls",
            "signal_ids": [r["signal_id"] for r in remaining_calls if r.get("signal_id")],
        },
        "channels": channels,
    }
