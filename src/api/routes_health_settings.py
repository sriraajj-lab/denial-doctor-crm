"""Screens 6 (System Health + Dead Letters), 7 (Settings), & Glossary FastAPI router."""
from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import func, select

from src.api.helpers import (
    GLOSSARY_ITEMS,
    SCREEN_HELP,
    format_duration_human,
    get_tenant_id,
    humanize_health_note,
    humanize_job_name,
    humanize_trigger_type,
    maybe_sync_csv,
)
from src.common import load_env, load_search_terms, today_iso
from src.db.labels import human_job_status_label, human_reason_label
from src.db.schema import (
    dead_letters,
    leads,
    outreach_log,
    source_quotas,
    workflow_runs,
)
from src.jobs.alerts import send_connection_test_alert
from src.jobs.tracking import (
    get_app_setting,
    get_disk_free_gb,
    get_last_job_runs,
    inspect_key_presence,
    resolve_dead_letter,
    sanitize_secrets,
    set_app_setting,
)
from src.pipeline.contacts import find_contacts_for_site

router = APIRouter(prefix="/api", tags=["health_and_settings"])

EDITABLE_SETTING_KEYS = (
    "call_list_daily_cap",
    "call_cooldown_days",
    "daily_list_active",
    "morning_digest_enabled",
    "client_stop_limit",
    "adzuna_daily_call_cap",
    "jobspy_daily_query_cap",
    "quiet_hours",
    "excluded_organisations",
    "alert_preferences",
)


class DeadLetterResolveRequest(BaseModel):
    note: str = "Marked resolved by operator"


class SystemPauseRequest(BaseModel):
    reason: str = "Paused manually by operator"


class SettingsPatchRequest(BaseModel):
    call_list_daily_cap: int | None = None
    call_cooldown_days: int | None = None
    daily_list_active: bool | None = None
    morning_digest_enabled: bool | None = None
    client_stop_limit: int | None = None
    adzuna_daily_call_cap: int | None = None
    jobspy_daily_query_cap: int | None = None
    quiet_hours: dict[str, Any] | None = None
    excluded_organisations: list[str] | None = None


@router.get("/meta/glossary")
def get_glossary() -> dict[str, Any]:
    """Global help & 1-sentence plain-English glossary drawer."""
    return {"glossary": GLOSSARY_ITEMS, "screens": SCREEN_HELP}


@router.get("/health")
def api_health(request: Request) -> dict[str, Any]:
    """Screen 6: Sources, quotas, jobs, failed items (dead letters), keys (never secrets), guard rails."""
    load_env()
    engine = request.app.state.engine
    tid = get_tenant_id(request)
    from src.db.session import check_db_health

    db_info = check_db_health(engine)
    keys = inspect_key_presence()
    last_runs = get_last_job_runs(engine, tenant_id=tid)
    paused = get_app_setting(engine, "global_paused", {"paused": False, "reason": ""}, tenant_id=tid)
    stop_limit = int((get_app_setting(engine, "client_stop_limit", {"limit": 2}, tenant_id=tid) or {}).get("limit") or 2)
    today_str = today_iso()
    sched = request.app.state.scheduler
    scheduled_jobs = sched.list_jobs() if sched._started else []
    next_by_job = {j["id"]: j.get("next_run_ist") for j in scheduled_jobs}

    with engine.connect() as conn:
        pending_dl_rows = [
            {
                "id": d["id"],
                "job_name": d["job_name"],
                "stage": d["stage"],
                "source": d["source"],
                "item_id": d["item_id"],
                "error_type": d["error_type"],
                "label": human_reason_label("dead_letter"),
                "message": sanitize_secrets(d["error_message"]),
                "retry_count": d["retry_count"],
                "created_at": d["created_at"].isoformat() if d.get("created_at") else None,
            }
            for d in conn.execute(
                select(dead_letters)
                .where(dead_letters.c.tenant_id == tid, dead_letters.c.status == "pending")
                .order_by(dead_letters.c.created_at.desc())
                .limit(100)
            ).mappings()
        ]
        pending_dl = int(
            conn.execute(
                select(func.count()).select_from(dead_letters).where(
                    dead_letters.c.tenant_id == tid, dead_letters.c.status == "pending"
                )
            ).scalar()
            or 0
        )
        quotas_today = [
            dict(q)
            for q in conn.execute(
                select(source_quotas).where(
                    source_quotas.c.tenant_id == tid, source_quotas.c.period_date == today_str
                )
            ).mappings()
        ]
        recent_runs = [
            {
                "id": r["id"],
                "job_name": r["job_name"],
                "job_label": humanize_job_name(r["job_name"]),
                "stage": r["stage"],
                "trigger_type": r["trigger_type"],
                "trigger_label": humanize_trigger_type(r["trigger_type"]),
                "status": r["status"],
                "status_label": human_job_status_label(r["status"]),
                "started_at": r["started_at"].isoformat() if r.get("started_at") else None,
                "finished_at": r["finished_at"].isoformat() if r.get("finished_at") else None,
                "duration_ms": r["duration_ms"],
                "duration_label": format_duration_human(r["duration_ms"]),
                "input_count": r["input_count"],
                "success_count": r["success_count"],
                "failure_count": r["failure_count"],
                "error_message": humanize_health_note(sanitize_secrets(r.get("error_message") or "")),
            }
            for r in conn.execute(
                select(workflow_runs)
                .where(workflow_runs.c.tenant_id == tid)
                .order_by(workflow_runs.c.started_at.desc())
                .limit(20)
            ).mappings()
        ]
        won_cnt = int(conn.execute(select(func.count()).select_from(leads).where(leads.c.tenant_id == tid, leads.c.stage == "won")).scalar() or 0)
        total_leads_cnt = int(conn.execute(select(func.count()).select_from(leads).where(leads.c.tenant_id == tid)).scalar() or 0)
        olog_rows = [dict(r) for r in conn.execute(select(outreach_log).where(outreach_log.c.tenant_id == tid)).mappings()]
    db_info["total_leads"] = total_leads_cnt

    q_by_src = {q["source_name"]: q for q in quotas_today}
    sources_list: list[dict[str, Any]] = []
    for src in ("adzuna", "jobspy", "reddit", "manual"):
        q = q_by_src.get(src, {})
        st = q.get("status") or ("not_configured" if (src == "reddit" and not keys["reddit_oauth"]["configured"]) else "ready")
        limit = int(q.get("calls_limit") or 0)
        used = int(q.get("calls_used") or 0)
        plain_note = sanitize_secrets(q.get("last_error") or "")
        if st == "paused_cap":
            plain_note = "Paused until tomorrow: daily limit reached" + (f" ({plain_note})" if "real Adzuna limit" in plain_note else "")
        elif src == "reddit" and not keys["reddit_oauth"]["configured"]:
            plain_note = "Not connected: Reddit keys have not been added in local settings."
        sources_list.append(
            {
                "source": src,
                "status": st,
                "status_label": human_reason_label("paused_cap") if st == "paused_cap" else ("Active" if st in ("ok", "ready") else st.replace("_", " ").capitalize()),
                "calls_used": used,
                "calls_limit": limit,
                "calls_remaining": max(0, limit - used) if limit > 0 else None,
                "last_updated": q["updated_at"].isoformat() if q.get("updated_at") else None,
                "message": plain_note,
            }
        )

    model_q = q_by_src.get("model_llm", {})
    model_spend_today = float(model_q.get("spend_usd") or 0.0)
    model_cap_usd = float((os.getenv("MODEL_DAILY_SPEND_CAP_USD") or "1.00").strip() or "1.00")

    sent_cnt = sum(1 for o in olog_rows if (o.get("sent_at_h") or "").strip())
    bounce_cnt = sum(1 for o in olog_rows if "bounce" in (o.get("reply_class_h") or "").lower())
    complaint_cnt = sum(1 for o in olog_rows if "complaint" in (o.get("reply_class_h") or "").lower() or "unsubscribe" in (o.get("reply_class_h") or "").lower())

    jobs_summary = [
        {
            "job_name": jn,
            "status": lr.get("status"),
            "status_label": human_job_status_label(lr.get("status") or ""),
            "last_run": lr["started_at"].isoformat() if lr.get("started_at") else None,
            "success_count": lr.get("success_count", 0),
            "failure_count": lr.get("failure_count", 0),
            "next_run_ist": next_by_job.get(jn),
        }
        for jn, lr in last_runs.items()
    ]

    failed_sources = [s for s in sources_list if s["status"] == "failed"]
    top_status = "paused" if paused.get("paused") else ("attention" if (failed_sources or pending_dl > 0) else "ok")

    return {
        "screen": "health",
        "help": SCREEN_HELP["health"],
        "status": top_status,
        "database": db_info,
        "disk_free_gb": get_disk_free_gb(),
        "scheduler_running": bool(sched._started),
        "scheduled_jobs": scheduled_jobs,
        "jobs": jobs_summary,
        "sources": sources_list,
        "pending_dead_letters": pending_dl,
        "dead_letters": pending_dl_rows,
        "keys": keys,
        "channels": {
            "email": {"state": "blocked", "reason": "Automatic sending permanently off; manual email logging active."},
            "phone": {"state": "on", "reason": "Manual call desk and Sprint 20 queue active (no auto-dialer)."},
            "linkedin": {"state": "approval_only", "reason": "Manual social logging only (no browser automation)."},
            "reddit": {"state": "ok" if keys["reddit_oauth"]["configured"] else "not_configured", "reason": "Reddit keys are not added yet (manual links work)."},
            "facebook": {"state": "on", "reason": "Manual social logging active (no auto-posting)."},
            "x": {"state": "on", "reason": "Manual social logging active (no auto-DM)."},
        },
        "guard_rails": {
            "global_paused": bool(paused.get("paused")),
            "pause_reason": paused.get("reason") or "",
            "won_clients": won_cnt,
            "client_stop_limit": stop_limit,
            "bounce_rate": round(bounce_cnt / sent_cnt, 4) if sent_cnt else 0.0,
            "complaint_rate": round(complaint_cnt / sent_cnt, 4) if sent_cnt else 0.0,
            "model_spend_today_usd": model_spend_today,
            "model_daily_cap_usd": model_cap_usd,
        },
        "last_runs": {
            k: {
                "status": v.get("status"),
                "status_label": human_job_status_label(v.get("status") or ""),
                "started_at": v["started_at"].isoformat() if v.get("started_at") else None,
            }
            for k, v in last_runs.items()
        },
        "recent_workflow_runs": recent_runs,
    }


@router.post("/dead-letters/{dl_id}/resolve")
def api_resolve_dead_letter(dl_id: int, payload: DeadLetterResolveRequest, request: Request) -> dict[str, Any]:
    engine = request.app.state.engine
    tid = get_tenant_id(request)
    ok = resolve_dead_letter(engine, dl_id, note=payload.note.strip() or "Marked resolved", tenant_id=tid)
    if not ok:
        raise HTTPException(status_code=404, detail="Dead letter not found")
    return {"status": "resolved", "id": dl_id}


@router.post("/dead-letters/{dl_id}/retry")
def api_retry_dead_letter(dl_id: int, request: Request) -> dict[str, Any]:
    """Retry a failed task item cleanly and resolve it if the retry succeeds."""
    engine = request.app.state.engine
    tid = get_tenant_id(request)
    with engine.connect() as conn:
        dl = conn.execute(select(dead_letters).where(dead_letters.c.id == dl_id, dead_letters.c.tenant_id == tid)).mappings().first()
    if not dl:
        raise HTTPException(status_code=404, detail="Dead letter not found")
    dl_d = dict(dl)
    stage = dl_d.get("stage") or ""
    if stage == "stage4:contacts":
        site_url = (dl_d.get("payload_json") or {}).get("website") or dl_d.get("source") or ""
        if site_url.startswith("http"):
            res = find_contacts_for_site(site_url)
            emails_list = res.get("emails") or []
            if emails_list or res.get("contact_form_url") or res.get("phone"):
                with engine.begin() as conn:
                    conn.execute(
                        leads.update().where(leads.c.tenant_id == tid, leads.c.signal_id == dl_d["item_id"])
                        .values(
                            published_emails="; ".join(emails_list),
                            contact_form_url=res.get("contact_form_url") or "",
                            updated_at=datetime.now(timezone.utc),
                        )
                    )
                resolve_dead_letter(engine, dl_id, note="Contact extraction succeeded on retry", tenant_id=tid)
                maybe_sync_csv(request)
                return {"status": "resolved", "id": dl_id, "extracted": res}
    elif stage == "collect" and dl_d.get("source") == "reddit":
        if inspect_key_presence()["reddit_oauth"]["configured"]:
            resolve_dead_letter(engine, dl_id, note="Reddit OAuth credentials configured", tenant_id=tid)
            return {"status": "resolved", "id": dl_id}

    with engine.begin() as conn:
        conn.execute(
            dead_letters.update().where(dead_letters.c.id == dl_id, dead_letters.c.tenant_id == tid)
            .values(retry_count=dead_letters.c.retry_count + 1)
        )
    return {"status": "still_pending", "id": dl_id, "retry_count": int(dl_d["retry_count"]) + 1}


@router.post("/system/pause")
def pause_system(payload: SystemPauseRequest, request: Request) -> dict[str, Any]:
    engine = request.app.state.engine
    set_app_setting(engine, "global_paused", {"paused": True, "reason": payload.reason.strip() or "Paused by operator"}, tenant_id=get_tenant_id(request))
    return {"status": "paused", "reason": payload.reason.strip()}


@router.post("/system/resume")
def resume_system(request: Request) -> dict[str, Any]:
    engine = request.app.state.engine
    set_app_setting(engine, "global_paused", {"paused": False, "reason": ""}, tenant_id=get_tenant_id(request))
    return {"status": "running", "paused": False}


@router.get("/settings")
def get_settings(request: Request) -> dict[str, Any]:
    """Screen 7: Non-secret operational settings, caps, identities, and exclusions."""
    load_env()
    engine = request.app.state.engine
    tid = get_tenant_id(request)
    cfg = load_search_terms()
    keys = inspect_key_presence()
    all_settings: dict[str, Any] = {}
    for k in EDITABLE_SETTING_KEYS:
        all_settings[k] = get_app_setting(engine, k, None, tenant_id=tid)

    excl_raw = all_settings.get("excluded_organisations")
    excl_list = excl_raw.get("items", []) if isinstance(excl_raw, dict) else (excl_raw or [])
    return {
        "screen": "settings",
        "help": SCREEN_HELP["settings"],
        "daily_caps": {
            "adzuna_daily_call_cap": int(((all_settings.get("adzuna_daily_call_cap") or {}).get("cap")) or 26),
            "jobspy_daily_query_cap": int(((all_settings.get("jobspy_daily_query_cap") or {}).get("cap")) or 208),
            "call_list_daily_cap": int(((all_settings.get("call_list_daily_cap") or {}).get("cap")) or 15),
            "call_cooldown_days": int(((all_settings.get("call_cooldown_days") or {}).get("days")) or 14),
        },
        "call_list_mode": {
            "daily_list_active": bool(((all_settings.get("daily_list_active") or {}).get("active"))),
        },
        "alerts": {
            "morning_digest_enabled": bool(((all_settings.get("morning_digest_enabled") or {}).get("enabled"))),
            "telegram_connected": keys["telegram"]["configured"],
            "alert_email_configured": bool((os.getenv("ALERT_EMAIL_TO") or "").strip()),
        },
        "client_stop_limit": int(((all_settings.get("client_stop_limit") or {}).get("limit")) or 2),
        "quiet_hours": all_settings.get("quiet_hours") or {"local_start": "08:30", "local_end": "17:00"},
        "specialties": list((cfg.get("specialty_buckets") or {}).keys()),
        "search_terms": {
            "role_terms": cfg.get("role_terms", []),
            "specialty_terms": cfg.get("specialty_terms", []),
        },
        "excluded_organisations": excl_list,
        "sender_identity": {
            "sender_name": (os.getenv("SENDER_NAME") or "").strip(),
            "postal_address": (os.getenv("POSTAL_ADDRESS") or "").strip(),
        },
        "credential_status": keys,  # Never returns key values!
    }


@router.patch("/settings")
def update_settings(payload: SettingsPatchRequest, request: Request) -> dict[str, Any]:
    """Screen 7: Persist operator-updated caps and toggles cleanly in app_settings."""
    engine = request.app.state.engine
    tid = get_tenant_id(request)
    if payload.call_list_daily_cap is not None:
        set_app_setting(engine, "call_list_daily_cap", {"cap": max(1, min(payload.call_list_daily_cap, 100))}, tenant_id=tid)
    if payload.call_cooldown_days is not None:
        set_app_setting(engine, "call_cooldown_days", {"days": max(1, min(payload.call_cooldown_days, 90))}, tenant_id=tid)
    if payload.daily_list_active is not None:
        set_app_setting(engine, "daily_list_active", {"active": bool(payload.daily_list_active)}, tenant_id=tid)
    if payload.morning_digest_enabled is not None:
        set_app_setting(engine, "morning_digest_enabled", {"enabled": bool(payload.morning_digest_enabled)}, tenant_id=tid)
    if payload.client_stop_limit is not None:
        set_app_setting(engine, "client_stop_limit", {"limit": max(1, min(payload.client_stop_limit, 50))}, tenant_id=tid)
    if payload.adzuna_daily_call_cap is not None:
        set_app_setting(engine, "adzuna_daily_call_cap", {"cap": max(1, min(payload.adzuna_daily_call_cap, 200))}, tenant_id=tid)
    if payload.jobspy_daily_query_cap is not None:
        set_app_setting(engine, "jobspy_daily_query_cap", {"cap": max(1, min(payload.jobspy_daily_query_cap, 1000))}, tenant_id=tid)
    if payload.quiet_hours is not None:
        set_app_setting(engine, "quiet_hours", payload.quiet_hours, tenant_id=tid)
    if payload.excluded_organisations is not None:
        set_app_setting(engine, "excluded_organisations", {"items": payload.excluded_organisations}, tenant_id=tid)
    return {"status": "updated", **get_settings(request)}


@router.post("/alerts/test-connection")
def test_alert_connection(request: Request) -> dict[str, Any]:
    """Screen 7: Trigger the one-shot Telegram/email connection check cleanly without exposing tokens."""
    load_env()
    engine = request.app.state.engine
    tid = get_tenant_id(request)
    res = send_connection_test_alert(engine, tenant_id=tid)
    return {"status": "ok", "results": res}
