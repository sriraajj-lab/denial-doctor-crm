"""Scheduled and on-demand pipeline jobs backed by PostgreSQL observability."""
from __future__ import annotations

import os
import re
import socket
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

from sqlalchemy import Engine, delete, func, select

from src.adapters.runner import run_all_adapters
from src.common import (
    BILLING_TITLE_RE,
    DATA_DIR,
    OUTREACH_DIR,
    compute_signal_strength,
    is_billing_signal_title,
    load_env,
    load_search_terms,
    normalize_employer,
    today_iso,
    validate_nanp_phone,
)
from src.db.importer import import_all_csvs
from src.db.schema import (
    DEFAULT_TENANT_ID,
    business_profiles,
    call_sheet,
    dead_letters,
    leads,
    outreach_log,
    source_quotas,
    workflow_runs,
)
from src.jobs.alerts import send_system_guardrail_alert
from src.jobs.tracking import (
    finish_workflow_run,
    get_app_setting,
    get_disk_free_gb,
    get_last_job_runs,
    inspect_key_presence,
    record_dead_letter,
    start_workflow_run,
    upsert_source_quota,
)
from src.pipeline.classify import run_classifier
from src.pipeline.contacts import run_contact_finder
from src.pipeline.drafts import render_draft_text
from src.pipeline.gate import audit_and_purge_accepted_leaks, run_gate
from src.pipeline.resolve import run_resolver, to_state_abbr
from src.pipeline.score import run_scorer
from src.pipeline.select import STATE_TIMEZONE_AND_IST, timezone_and_ist_window
from src.pipeline.verify import run_email_verifier

IST_TZ = ZoneInfo("Asia/Kolkata")
TZ_SORT_ORDER = {"EST": 1, "CST": 2, "MST": 3, "PST": 4, "AKST": 5, "HST": 6, "US-TZ": 7}


def _is_global_paused(engine: Engine, tenant_id: str) -> bool:
    setting = get_app_setting(engine, "global_paused", {"paused": False}, tenant_id=tenant_id)
    return bool(isinstance(setting, dict) and setting.get("paused"))


def _parse_any_dt(val: Any) -> datetime | None:
    if isinstance(val, datetime):
        return val if val.tzinfo else val.replace(tzinfo=timezone.utc)
    s = str(val or "").strip()
    if not s:
        return None
    if len(s) == 10 and re.match(r"^\d{4}-\d{2}-\d{2}$", s):
        s += "T00:00:00Z"
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _run_stage_tracked(
    engine: Engine,
    *,
    job_name: str,
    stage: str,
    trigger_type: str,
    tenant_id: str,
    fn: Callable[[], dict[str, Any]],
) -> tuple[bool, dict[str, Any]]:
    run_id = start_workflow_run(engine, job_name=job_name, stage=stage, trigger_type=trigger_type, tenant_id=tenant_id)
    t0 = time.monotonic()
    try:
        res = fn() or {}
        raw_status = str(res.get("status") or "ok").lower()
        status = raw_status if raw_status in ("ok", "partial", "failed", "skipped") else (
            "partial" if raw_status in ("stopped_cap",) else "ok"
        )
        inp = int(res.get("pending") or res.get("raw") or res.get("leads") or 0)
        succ = int(res.get("accepted") or res.get("classified_buyer") or res.get("resolved") or res.get("verified") or res.get("selectable_abc") or res.get("rows") or 0)
        fail = int(res.get("rejected") or 0) if status == "failed" else 0
        finish_workflow_run(
            engine,
            run_id,
            status=status,
            started_monotonic=t0,
            input_count=inp,
            success_count=succ,
            failure_count=fail,
            summary_json=res,
            error_message=str(res.get("stopped_reason") or res.get("error") or ""),
        )
        return True, res
    except Exception as exc:
        err = f"{type(exc).__name__}: {exc}"
        record_dead_letter(
            engine,
            job_name=job_name,
            stage=stage,
            source=stage,
            item_id=job_name,
            error_type=type(exc).__name__,
            error_message=err,
            workflow_run_id=run_id,
            tenant_id=tenant_id,
        )
        finish_workflow_run(
            engine,
            run_id,
            status="failed",
            started_monotonic=t0,
            failure_count=1,
            error_message=err,
        )
        return False, {"status": "failed", "error": err}


def run_collect_signals_job(
    engine: Engine,
    *,
    data_dir: Path | None = None,
    outreach_dir: Path | None = None,
    adapters: list[str] | None = None,
    trigger_type: str = "scheduled",
    tenant_id: str = DEFAULT_TENANT_ID,
    adapter_runner_fn: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Run collection adapters independently, log per-adapter workflow_runs + dead_letters, sync Postgres."""
    load_env()
    t_data = data_dir or DATA_DIR
    t_outreach = outreach_dir or OUTREACH_DIR
    job_name = "collect_signals"

    with engine.connect() as conn:
        prof_stat = conn.execute(
            select(business_profiles.c.status).where(business_profiles.c.tenant_id == tenant_id)
        ).scalar_one_or_none()
    if prof_stat and prof_stat != "active":
        rid = start_workflow_run(engine, job_name=job_name, stage="collect", trigger_type=trigger_type, tenant_id=tenant_id)
        finish_workflow_run(engine, rid, status="skipped", started_monotonic=time.monotonic(), summary_json={"reason": "needs_business_info"})
        return {"status": "skipped", "reason": "needs_business_info"}

    if _is_global_paused(engine, tenant_id):
        rid = start_workflow_run(engine, job_name=job_name, stage="collect", trigger_type=trigger_type, tenant_id=tenant_id)
        finish_workflow_run(engine, rid, status="skipped", started_monotonic=time.monotonic(), summary_json={"reason": "global_paused"})
        return {"status": "skipped", "reason": "global_paused"}

    parent_id = start_workflow_run(engine, job_name=job_name, stage="collect", trigger_type=trigger_type, tenant_id=tenant_id)
    t0 = time.monotonic()
    runner = adapter_runner_fn or run_all_adapters
    period = today_iso()

    try:
        adzuna_daily_cap = int((get_app_setting(engine, "adzuna_daily_call_cap", {"cap": 26}, tenant_id=tenant_id) or {}).get("cap") or 26)
        jobspy_daily_cap = int((get_app_setting(engine, "jobspy_daily_query_cap", {"cap": 208}, tenant_id=tenant_id) or {}).get("cap") or 208)
        with engine.connect() as conn:
            prev_quotas = {
                r["source_name"]: dict(r)
                for r in conn.execute(
                    select(source_quotas).where(
                        source_quotas.c.tenant_id == tenant_id, source_quotas.c.period_date == period
                    )
                ).mappings()
            }

        prev_az = int((prev_quotas.get("adzuna") or {}).get("calls_used") or 0)
        prev_js = int((prev_quotas.get("jobspy") or {}).get("calls_used") or 0)
        az_rem = max(0, adzuna_daily_cap - prev_az)
        js_rem = max(0, jobspy_daily_cap - prev_js)

        selected_all = list(adapters or ["adzuna", "jobspy", "reddit", "manual"])
        to_run: list[str] = []
        capped_summaries: dict[str, Any] = {}
        for src in selected_all:
            if src == "adzuna" and az_rem <= 0:
                capped_summaries["adzuna"] = {
                    "status": "paused_cap",
                    "rows": 0,
                    "error": "Paused until tomorrow: daily limit reached",
                    "calls_made": 0,
                    "site_counts": None,
                }
            elif src == "jobspy" and js_rem <= 0:
                capped_summaries["jobspy"] = {
                    "status": "paused_cap",
                    "rows": 0,
                    "error": "Paused until tomorrow: daily limit reached",
                    "calls_made": 0,
                    "queries_run": 0,
                    "site_counts": None,
                }
            else:
                to_run.append(src)

        per_run_az = min(int(os.getenv("ADZUNA_MAX_CALLS_PER_RUN", "13") or "13"), az_rem)
        per_run_js_env = int(os.getenv("JOBSPY_MAX_QUERIES", "104") or "104")
        per_run_js = min(per_run_js_env, js_rem)

        if to_run:
            if adapter_runner_fn is None:
                res = runner(
                    data_dir=t_data,
                    adapters=to_run,
                    adzuna_max_calls=per_run_az,
                    jobspy_max_queries=per_run_js,
                )
            else:
                res = runner(data_dir=t_data, adapters=to_run)
        else:
            res = {"summaries": {}, "post_dedupe_batch": 0, "collected_pre_dedupe": 0}

        summaries: dict[str, Any] = {**capped_summaries, **(res.get("summaries") or {})}
        failed_adapters: list[str] = []
        active_adapters = 0
        total_rows = int(res.get("post_dedupe_batch") or res.get("collected_pre_dedupe") or 0)

        for name, info in summaries.items():
            a_status = str(info.get("status") or "failed")
            a_rows = int(info.get("rows") or 0)
            a_err = str(info.get("error") or "")
            calls = int((info.get("queries_run") if name == "jobspy" and info.get("queries_run") is not None else info.get("calls_made")) or 0)
            prev_used = prev_az if name == "adzuna" else (prev_js if name == "jobspy" else 0)
            cum_used = prev_used + calls if name in ("adzuna", "jobspy") and a_status != "paused_cap" else prev_used

            err_low = a_err.lower()
            is_real_429 = ("429" in err_low or "quota" in err_low) and name == "adzuna"
            hit_daily_cap = (
                a_status == "paused_cap"
                or is_real_429
                or (name == "adzuna" and (cum_used >= adzuna_daily_cap or "call_cap_reached" in err_low))
                or (name == "jobspy" and (cum_used >= jobspy_daily_cap or "reached jobspy_max_queries" in err_low))
            )

            child_id = start_workflow_run(
                engine, job_name=f"collect:{name}", stage=f"adapter:{name}", trigger_type=trigger_type, tenant_id=tenant_id
            )
            if hit_daily_cap and a_status != "failed":
                mapped_status = "ok"
                quota_status = "paused_cap"
                quota_err = (
                    f"Paused until tomorrow: daily limit reached (real Adzuna limit reached at {cum_used} calls: {a_err[:200]})"
                    if is_real_429
                    else "Paused until tomorrow: daily limit reached"
                )
            elif is_real_429:
                # 429 quota hit should stop cleanly as paused_cap, NOT as a broken error
                mapped_status = "ok"
                quota_status = "paused_cap"
                quota_err = f"Paused until tomorrow: daily limit reached (real Adzuna limit reached at {cum_used} calls: {a_err[:200]})"
            else:
                mapped_status = "ok" if a_status in ("ok", "ok_empty", "partial") else ("skipped" if a_status == "not_configured" else "failed")
                quota_status = mapped_status
                quota_err = a_err

            if mapped_status != "skipped":
                active_adapters += 1
            if mapped_status == "failed":
                failed_adapters.append(name)
                record_dead_letter(
                    engine,
                    job_name=job_name,
                    stage=f"adapter:{name}",
                    source=name,
                    item_id="adapter_run",
                    error_type="adapter_failed",
                    error_message=a_err or f"Adapter {name} failed",
                    workflow_run_id=child_id,
                    payload={"adapter": name, "calls_made": calls},
                    dedupe_key=f"adapter_fail:{name}:{period}",
                    tenant_id=tenant_id,
                )
            finish_workflow_run(
                engine,
                child_id,
                status=mapped_status,
                started_monotonic=t0,
                input_count=calls,
                success_count=a_rows,
                failure_count=1 if mapped_status == "failed" else 0,
                summary_json={**info, "quota_status": quota_status},
                error_message=quota_err if quota_status == "paused_cap" else a_err,
            )
            if name == "adzuna":
                quota_limit = cum_used if (is_real_429 and cum_used > 0) else adzuna_daily_cap
            elif name == "jobspy":
                quota_limit = jobspy_daily_cap
            else:
                quota_limit = 0
            upsert_source_quota(
                engine,
                source_name=name,
                period_date=period,
                calls_used=cum_used if name in ("adzuna", "jobspy") else calls,
                calls_limit=quota_limit,
                status=quota_status,
                last_error=quota_err,
                tenant_id=tenant_id,
            )

        sync_counts = import_all_csvs(engine, data_dir=t_data, outreach_dir=t_outreach, tenant_id=tenant_id)
        overall_status = "ok"
        if failed_adapters and len(failed_adapters) < max(1, active_adapters):
            overall_status = "partial"
        elif failed_adapters and len(failed_adapters) >= max(1, active_adapters):
            overall_status = "failed"
            send_system_guardrail_alert(
                engine,
                issue_key="all_sources_failing",
                message=f"All active signal sources failed: {', '.join(failed_adapters)}",
                tenant_id=tenant_id,
            )

        out_summary = {
            "summaries": summaries,
            "failed_adapters": failed_adapters,
            "collected_batch": total_rows,
            "signals_raw_total": sync_counts.get("signals_raw", 0),
        }
        finish_workflow_run(
            engine,
            parent_id,
            status=overall_status,
            started_monotonic=t0,
            input_count=len(summaries),
            success_count=total_rows,
            failure_count=len(failed_adapters),
            summary_json=out_summary,
            error_message=", ".join(f"{a}: {(summaries.get(a) or {}).get('error', '')}" for a in failed_adapters),
        )
        return {"status": overall_status, **out_summary}
    except Exception as exc:
        err = f"{type(exc).__name__}: {exc}"
        record_dead_letter(
            engine,
            job_name=job_name,
            stage="collect",
            source="runner",
            item_id=job_name,
            error_type=type(exc).__name__,
            error_message=err,
            workflow_run_id=parent_id,
            tenant_id=tenant_id,
        )
        finish_workflow_run(engine, parent_id, status="failed", started_monotonic=t0, failure_count=1, error_message=err)
        return {"status": "failed", "error": err}


def run_process_pipeline_job(
    engine: Engine,
    *,
    data_dir: Path | None = None,
    outreach_dir: Path | None = None,
    verify_urls: bool = True,
    trigger_type: str = "scheduled",
    tenant_id: str = DEFAULT_TENANT_ID,
) -> dict[str, Any]:
    """Run gate -> leak purge -> classify -> resolve -> contacts -> verify -> score -> tiers, keeping call_sheet intact."""
    load_env()
    t_data = data_dir or DATA_DIR
    t_outreach = outreach_dir or OUTREACH_DIR
    job_name = "process_pipeline"

    if _is_global_paused(engine, tenant_id):
        rid = start_workflow_run(engine, job_name=job_name, stage="pipeline", trigger_type=trigger_type, tenant_id=tenant_id)
        finish_workflow_run(engine, rid, status="skipped", started_monotonic=time.monotonic(), summary_json={"reason": "global_paused"})
        return {"status": "skipped", "reason": "global_paused"}

    parent_id = start_workflow_run(engine, job_name=job_name, stage="pipeline", trigger_type=trigger_type, tenant_id=tenant_id)
    t0 = time.monotonic()
    cfg = load_search_terms()

    stage_defs: list[tuple[str, Callable[[], dict[str, Any]]]] = [
        ("stage1:gate", lambda: {**run_gate(data_dir=t_data, cfg=cfg, verify_urls=verify_urls), "leak_purge": audit_and_purge_accepted_leaks(data_dir=t_data, cfg=cfg)}),
        ("stage2:classify", lambda: run_classifier(data_dir=t_data)),
        ("stage3:resolve", lambda: run_resolver(data_dir=t_data, cfg=cfg)),
        ("stage4:contacts", lambda: run_contact_finder(data_dir=t_data)),
        ("stage5:verify", lambda: run_email_verifier(data_dir=t_data)),
        ("stage6:score", lambda: run_scorer(data_dir=t_data, cfg=cfg)),
    ]

    stage_results: dict[str, Any] = {}
    failures = 0
    for st_name, fn in stage_defs:
        ok, s_res = _run_stage_tracked(
            engine, job_name=st_name, stage=st_name, trigger_type=trigger_type, tenant_id=tenant_id, fn=fn
        )
        stage_results[st_name] = s_res
        if not ok:
            failures += 1

    # Record LLM quota snapshot safely from Stage 2 classify
    cls_res = stage_results.get("stage2:classify") or {}
    if cls_res:
        upsert_source_quota(
            engine,
            source_name="model_llm",
            period_date=today_iso(),
            calls_used=int(cls_res.get("calls") or 0),
            calls_limit=int(os.getenv("MODEL_MAX_CALLS_PER_RUN", "300")),
            spend_usd=float(cls_res.get("spend_usd_today") or 0.0),
            status="partial" if cls_res.get("stopped_reason") else "ok",
            last_error=str(cls_res.get("stopped_reason") or ""),
            tenant_id=tenant_id,
        )

    sync_counts = import_all_csvs(engine, data_dir=t_data, outreach_dir=t_outreach, tenant_id=tenant_id)
    overall = "ok" if failures == 0 else ("partial" if failures < len(stage_defs) else "failed")
    finish_workflow_run(
        engine,
        parent_id,
        status=overall,
        started_monotonic=t0,
        input_count=len(stage_defs),
        success_count=len(stage_defs) - failures,
        failure_count=failures,
        summary_json={"stages": stage_results, "db_counts": sync_counts},
    )
    return {"status": overall, "stages": stage_results, "db_counts": sync_counts}


def run_build_call_list_job(
    engine: Engine,
    *,
    limit: int | None = None,
    cooldown_days: int | None = None,
    trigger_type: str = "scheduled",
    now_utc: datetime | None = None,
    tenant_id: str = DEFAULT_TENANT_ID,
) -> dict[str, Any]:
    """Select up to 15 Next-Sprint Tier A/B/C phone leads excluding Sprint 20, sorted by timezone."""
    load_env()
    job_name = "build_call_list"
    run_id = start_workflow_run(engine, job_name=job_name, stage="select:next_sprint", trigger_type=trigger_type, tenant_id=tenant_id)
    t0 = time.monotonic()

    try:
        cap_cfg = get_app_setting(engine, "call_list_daily_cap", {"cap": 15}, tenant_id=tenant_id)
        cd_cfg = get_app_setting(engine, "call_cooldown_days", {"days": 14}, tenant_id=tenant_id)
        max_rows = int(limit if limit is not None else (cap_cfg.get("cap") or 15))
        cd_days = int(cooldown_days if cooldown_days is not None else (cd_cfg.get("days") or 14))
        now = now_utc or datetime.now(timezone.utc)
        cutoff = now - timedelta(days=cd_days)
        list_date = now.astimezone(IST_TZ).strftime("%Y-%m-%d")

        sender_name = (os.getenv("SENDER_NAME") or "Rajesh").strip()
        postal_address = (os.getenv("POSTAL_ADDRESS") or "").strip()

        with engine.connect() as conn:
            lead_rows = [
                dict(r)
                for r in conn.execute(
                    select(leads)
                    .where(
                        leads.c.tenant_id == tenant_id,
                        leads.c.suppressed.is_(False),
                        leads.c.eligibility_tier.in_(("A", "B", "C")),
                    )
                    .order_by(leads.c.score_num.desc(), leads.c.signal_date.desc())
                ).mappings()
            ]
            olog_map = {
                r["signal_id"]: dict(r)
                for r in conn.execute(select(outreach_log).where(outreach_log.c.tenant_id == tenant_id)).mappings()
            }
            sprint20_rows = [
                dict(r)
                for r in conn.execute(
                    select(call_sheet).where(
                        call_sheet.c.tenant_id == tenant_id, call_sheet.c.list_name == "sprint20"
                    )
                ).mappings()
            ]

        sprint20_ids = {r["signal_id"] for r in sprint20_rows if (r.get("signal_id") or "").strip()} | {
            sid for sid, o in olog_map.items() if (o.get("call_outcome_h") or "").strip() or (o.get("sent_at_h") or "").strip()
        }
        sprint20_org_phones = {
            (normalize_employer(r.get("organisation") or ""), re.sub(r"\D", "", r.get("phone") or "")[-10:])
            for r in sprint20_rows
            if (r.get("organisation") or "").strip()
        }
        sprint20_org_names = {
            normalize_employer(r.get("organisation") or "")
            for r in sprint20_rows
            if (r.get("organisation") or "").strip()
        }

        eligible: list[dict[str, Any]] = []
        for row in lead_rows:
            sid = row["signal_id"]
            if sid in sprint20_ids:
                continue
            ok_p, norm_p, _ = validate_nanp_phone(row.get("phone") or row.get("npi_phone") or "")
            if not ok_p:
                continue
            org_k = normalize_employer(row.get("organisation") or "")
            if (org_k, norm_p) in sprint20_org_phones or org_k in sprint20_org_names:
                continue
            row["_clean_phone"] = norm_p
            sig_str = (row.get("signal_strength") or compute_signal_strength(row.get("job_title") or "")).strip().lower()
            row["signal_strength"] = "strong" if sig_str == "strong" else "weak"
            # Enforce 14-day cooldown across both leads.last_called_at and outreach_log.sent_at_h
            last_called = row.get("last_called_at")
            olog = olog_map.get(sid)
            if olog and olog.get("sent_at_h"):
                h_dt = _parse_any_dt(olog["sent_at_h"])
                if h_dt and (last_called is None or h_dt > last_called):
                    last_called = h_dt
            if last_called is not None and last_called >= cutoff:
                continue
            eligible.append(row)

        # Within same tier: strong before weak -> score desc -> freshness desc
        eligible.sort(
            key=lambda r: (
                {"A": 0, "B": 1, "C": 2}.get((r.get("eligibility_tier") or "").strip().upper(), 9),
                0 if r.get("signal_strength") == "strong" else 1,
                -int(r.get("score_num") or r.get("score") or 0),
                -(int((r.get("signal_date") or "0000-00-00").replace("-", "")[:8]) if (r.get("signal_date") or "")[:4].isdigit() else 0),
                r.get("signal_id") or "",
            )
        )

        # Deduplicate 1 per practice, max 2 per state, keep specialty mix
        chosen: list[dict[str, Any]] = []
        used_keys: set[str] = set()
        used_phones: set[str] = set()
        state_cnt: dict[str, int] = {}
        spec_cnt = {"internal_medicine": 0, "obgyn": 0, "pain_management": 0}

        def try_add(r: dict[str, Any]) -> bool:
            npi = (r.get("npi") or "").strip()
            org_k = normalize_employer(r.get("organisation") or "")
            st = to_state_abbr(r.get("state") or "") or (r.get("state") or "").upper()
            pk = f"npi:{npi}" if npi else f"org:{org_k}|{st}"
            ph = r["_clean_phone"]
            if pk in used_keys or f"org:{org_k}|{st}" in used_keys or ph in used_phones:
                return False
            if st and state_cnt.get(st, 0) >= 2:
                return False
            chosen.append(r)
            used_keys.add(pk)
            if org_k:
                used_keys.add(f"org:{org_k}|{st}")
            used_phones.add(ph)
            if st:
                state_cnt[st] = state_cnt.get(st, 0) + 1
            sp = (r.get("specialty") or "").lower()
            if sp in spec_cnt:
                spec_cnt[sp] += 1
            return True

        # Prefer at least 3 per specialty within each (tier, strong-first) band before filling remainder
        for t_band in ("A", "B", "C"):
            for s_band in ("strong", "weak"):
                for sp in ("internal_medicine", "obgyn", "pain_management"):
                    for r in eligible:
                        if spec_cnt[sp] >= 3 or len(chosen) >= max_rows:
                            break
                        if (r.get("eligibility_tier") or "").strip().upper() == t_band and r.get("signal_strength") == s_band and (r.get("specialty") or "").lower() == sp:
                            try_add(r)
        for r in eligible:
            if len(chosen) >= max_rows:
                break
            try_add(r)

        # Sort final chosen list by timezone east-to-west, then strong-before-weak within tier & score desc
        chosen.sort(
            key=lambda r: (
                TZ_SORT_ORDER.get(timezone_and_ist_window(r.get("state") or "")[0], 9),
                {"A": 0, "B": 1, "C": 2}.get((r.get("eligibility_tier") or "").strip().upper(), 9),
                0 if r.get("signal_strength") == "strong" else 1,
                -int(r.get("score_num") or 0),
                r["signal_id"],
            )
        )

        insert_rows: list[dict[str, Any]] = []
        for idx, r in enumerate(chosen, start=1):
            tz_label, ist_win = timezone_and_ist_window(r.get("state") or "")
            angle = "A" if idx % 2 == 1 else "B"
            opener = render_draft_text(r, "phone", angle, sender_name, postal_address)
            insert_rows.append(
                {
                    "tenant_id": tenant_id,
                    "list_name": "next_sprint",
                    "list_date": list_date,
                    "row_order": idx,
                    "signal_id": r["signal_id"],
                    "organisation": r.get("organisation", ""),
                    "specialty": r.get("specialty", ""),
                    "city": r.get("city", ""),
                    "state": r.get("state", ""),
                    "timezone": tz_label,
                    "best_local_call_window_ist": ist_win,
                    "phone": r["_clean_phone"],
                    "named_contact": r.get("contact_name") or r.get("authorized_official_name") or "",
                    "signal_job_title": r.get("job_title", ""),
                    "signal_strength": r.get("signal_strength") or compute_signal_strength(r.get("job_title") or ""),
                    "signal_type": r.get("source_type", ""),
                    "signal_date": r.get("signal_date", ""),
                    "verbatim_signal_quote": r.get("quote", ""),
                    "tier": r.get("eligibility_tier", ""),
                    "score": str(r.get("score") or "0"),
                    "angle": angle,
                    "opener_text": opener,
                    "is_active": True,
                }
            )

        with engine.begin() as conn:
            conn.execute(
                delete(call_sheet).where(
                    call_sheet.c.tenant_id == tenant_id,
                    call_sheet.c.list_name.in_(("daily", "next_sprint")),
                )
            )
            if insert_rows:
                conn.execute(call_sheet.insert(), insert_rows)

        summary = {"list_name": "next_sprint", "list_date": list_date, "eligible_pool": len(eligible), "selected_count": len(insert_rows), "specialties": spec_cnt}
        finish_workflow_run(
            engine,
            run_id,
            status="ok",
            started_monotonic=t0,
            input_count=len(eligible),
            success_count=len(insert_rows),
            summary_json=summary,
        )
        return {"status": "ok", **summary}
    except Exception as exc:
        err = f"{type(exc).__name__}: {exc}"
        record_dead_letter(
            engine, job_name=job_name, stage="select:daily", source="postgres", item_id=job_name,
            error_type=type(exc).__name__, error_message=err, workflow_run_id=run_id, tenant_id=tenant_id
        )
        finish_workflow_run(engine, run_id, status="failed", started_monotonic=t0, failure_count=1, error_message=err)
        return {"status": "failed", "error": err}


def _tcp_reachable(url: str, timeout: float = 2.0) -> bool:
    try:
        parsed = urlparse(url)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def run_health_check_job(
    engine: Engine,
    *,
    trigger_type: str = "scheduled",
    tenant_id: str = DEFAULT_TENANT_ID,
) -> dict[str, Any]:
    """Check DB, sources, quotas, key presence, disk, Reacher, and overdue jobs; log to workflow_runs."""
    load_env()
    job_name = "health_check"
    run_id = start_workflow_run(engine, job_name=job_name, stage="health", trigger_type=trigger_type, tenant_id=tenant_id)
    t0 = time.monotonic()

    try:
        keys = inspect_key_presence()
        disk_free_gb = get_disk_free_gb()
        reacher_url = (os.getenv("REACHER_BASE_URL") or "http://localhost:8085").strip()
        reacher_up = _tcp_reachable(reacher_url)
        last_runs = get_last_job_runs(engine, tenant_id=tenant_id)

        with engine.connect() as conn:
            pending_dl = int(
                conn.execute(
                    select(func.count()).select_from(dead_letters).where(
                        dead_letters.c.tenant_id == tenant_id, dead_letters.c.status == "pending"
                    )
                ).scalar()
                or 0
            )
            quotas_today = [
                dict(r)
                for r in conn.execute(
                    select(source_quotas).where(
                        source_quotas.c.tenant_id == tenant_id, source_quotas.c.period_date == today_iso()
                    )
                ).mappings()
            ]
            # Convert Decimal spend_usd cleanly for JSONB
            for q in quotas_today:
                q["spend_usd"] = float(q.get("spend_usd") or 0.0)
                if q.get("updated_at"):
                    q["updated_at"] = q["updated_at"].isoformat()

        failed_sources = [q["source_name"] for q in quotas_today if q.get("status") == "failed"]
        status = "partial" if (failed_sources or pending_dl > 0) else "ok"

        summary = {
            "status": status,
            "keys": keys,
            "disk_free_gb": disk_free_gb,
            "reacher_reachable": reacher_up,
            "pending_dead_letters": pending_dl,
            "quotas_today": quotas_today,
            "last_runs": {
                k: {
                    "status": v.get("status"),
                    "started_at": v["started_at"].isoformat() if v.get("started_at") else None,
                }
                for k, v in last_runs.items()
            },
            "channels": {
                "email": "blocked",
                "phone": "on",
                "reddit": "ok" if keys["reddit_oauth"]["configured"] else "not_configured",
                "linkedin": "approval_only",
                "facebook": "not_connected",
                "x": "not_connected",
            },
        }
        finish_workflow_run(
            engine,
            run_id,
            status=status,
            started_monotonic=t0,
            input_count=len(keys),
            success_count=sum(1 for k in keys.values() if k["configured"]),
            failure_count=len(failed_sources),
            summary_json=summary,
        )
        return summary
    except Exception as exc:
        err = f"{type(exc).__name__}: {exc}"
        finish_workflow_run(engine, run_id, status="failed", started_monotonic=t0, failure_count=1, error_message=err)
        return {"status": "failed", "error": err}


def run_reply_reader_job(engine: Engine, *, trigger_type: str = "scheduled", tenant_id: str = DEFAULT_TENANT_ID) -> dict[str, Any]:
    """Skip silently on 5m ticks until email sending/IMAP is enabled; write skipped run on manual trigger."""
    load_env()
    email_live = (os.getenv("EMAIL_SENDING_ENABLED") or "false").strip().lower() == "true"
    if not email_live:
        if trigger_type != "scheduled":
            rid = start_workflow_run(engine, job_name="reply_reader", stage="email:replies", trigger_type=trigger_type, tenant_id=tenant_id)
            finish_workflow_run(engine, rid, status="skipped", started_monotonic=time.monotonic(), summary_json={"reason": "email_channel_blocked"})
        return {"status": "skipped", "reason": "email_channel_blocked"}
    rid = start_workflow_run(engine, job_name="reply_reader", stage="email:replies", trigger_type=trigger_type, tenant_id=tenant_id)
    finish_workflow_run(engine, rid, status="skipped", started_monotonic=time.monotonic(), summary_json={"reason": "imap_not_configured"})
    return {"status": "skipped", "reason": "imap_not_configured"}


def run_morning_digest_job(engine: Engine, *, trigger_type: str = "scheduled", tenant_id: str = DEFAULT_TENANT_ID) -> dict[str, Any]:
    """Run 09:00 IST daily digest ONLY if enabled by owner (off by default)."""
    load_env()
    db_cfg = get_app_setting(engine, "morning_digest_enabled", {"enabled": False}, tenant_id=tenant_id)
    env_flag = (os.getenv("MORNING_DIGEST_ENABLED") or "false").strip().lower() == "true"
    enabled = bool(db_cfg.get("enabled")) or env_flag
    rid = start_workflow_run(engine, job_name="morning_digest", stage="digest", trigger_type=trigger_type, tenant_id=tenant_id)
    t0 = time.monotonic()
    if not enabled:
        finish_workflow_run(engine, rid, status="skipped", started_monotonic=t0, summary_json={"reason": "disabled_by_default"})
        return {"status": "skipped", "reason": "disabled_by_default"}
    with engine.connect() as conn:
        lead_cnt = int(conn.execute(select(func.count()).select_from(leads).where(leads.c.tenant_id == tenant_id)).scalar() or 0)
        pending_dl = int(conn.execute(select(func.count()).select_from(dead_letters).where(dead_letters.c.tenant_id == tenant_id, dead_letters.c.status == "pending")).scalar() or 0)
    summary = {"leads_total": lead_cnt, "pending_dead_letters": pending_dl}
    finish_workflow_run(engine, rid, status="ok", started_monotonic=t0, success_count=1, summary_json=summary)
    return {"status": "ok", **summary}


def run_weekly_learning_report_job(engine: Engine, *, trigger_type: str = "scheduled", tenant_id: str = DEFAULT_TENANT_ID) -> dict[str, Any]:
    """Compute Monday 09:00 IST response metrics grouped by signal_type, specialty, angle, and draft_ref."""
    job_name = "weekly_learning_report"
    rid = start_workflow_run(engine, job_name=job_name, stage="report:weekly", trigger_type=trigger_type, tenant_id=tenant_id)
    t0 = time.monotonic()
    try:
        with engine.connect() as conn:
            rows = [dict(r) for r in conn.execute(select(outreach_log).where(outreach_log.c.tenant_id == tenant_id)).mappings()]

        by_angle: dict[str, dict[str, int]] = {}
        by_spec: dict[str, dict[str, int]] = {}
        by_sig: dict[str, dict[str, int]] = {}
        for r in rows:
            sent = bool((r.get("sent_at_h") or "").strip()) or str(r.get("call_attempts_h") or "").strip() not in ("", "0")
            rclass = (r.get("reply_class_h") or "").strip().lower()
            pos = rclass in ("positive", "question", "referral")
            for m, k in ((by_angle, r.get("angle") or "unknown"), (by_spec, r.get("specialty") or "unknown"), (by_sig, r.get("signal_type") or "unknown")):
                b = m.setdefault(k, {"sent": 0, "positive": 0})
                if sent:
                    b["sent"] += 1
                if pos:
                    b["positive"] += 1

        summary = {"outreach_rows": len(rows), "by_angle": by_angle, "by_specialty": by_spec, "by_signal_type": by_sig}
        finish_workflow_run(engine, rid, status="ok", started_monotonic=t0, input_count=len(rows), success_count=1, summary_json=summary)
        return {"status": "ok", **summary}
    except Exception as exc:
        err = f"{type(exc).__name__}: {exc}"
        finish_workflow_run(engine, rid, status="failed", started_monotonic=t0, failure_count=1, error_message=err)
        return {"status": "failed", "error": err}
