"""Contract tests for Part 1 Step 3 (all 7 screen APIs) and Fixes 1-8."""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from src.common import load_env, load_search_terms
from src.db.labels import human_reason_label, human_tier_label
from src.crm.auth import hash_password
from src.db.schema import (
    app_settings,
    call_sheet,
    crm_sessions,
    crm_users,
    dead_letters,
    lead_events,
    leads,
    manual_call_logs,
    notifications_log,
    opportunities,
    outreach_log,
    pipeline_errors,
    rejected_suppressed,
    research_queue,
    review_queue,
    signals_accepted,
    signals_raw,
    signals_rejected,
    source_quotas,
    tenants,
    workflow_runs,
)
from src.db.session import create_db_engine
from src.jobs.alerts import (
    format_hot_lead_alert,
    send_connection_test_alert,
    send_hot_lead_alert,
    send_system_guardrail_alert,
)
from src.jobs.pipeline_jobs import run_collect_signals_job
from src.jobs.scheduler import build_job_specs
from src.pipeline.resolve import extract_mso_platforms_from_text
from src.pipeline.tiers import classify_lead_eligibility


@pytest.fixture(scope="module")
def pg_engine():
    load_env()
    if not (os.getenv("DATABASE_URL") or "").strip():
        pytest.skip("DATABASE_URL not configured")
    return create_db_engine()


def _cleanup_tenant(engine, tid: str) -> None:
    tables = [
        opportunities, manual_call_logs,
        notifications_log, source_quotas, app_settings, lead_events, dead_letters, workflow_runs,
        outreach_log, call_sheet, research_queue, rejected_suppressed, leads, review_queue,
        signals_rejected, signals_accepted, signals_raw, pipeline_errors, tenants,
    ]
    with engine.begin() as conn:
        for tbl in tables:
            conn.execute(delete(tbl).where(tbl.c.tenant_id == tid))
        u_ids = [r[0] for r in conn.execute(select(crm_users.c.id).where(crm_users.c.email == f"owner_{tid}@example.com")).all()]
        if u_ids:
            conn.execute(delete(crm_sessions).where(crm_sessions.c.user_id.in_(u_ids)))
            conn.execute(delete(crm_users).where(crm_users.c.id.in_(u_ids)))


def _seed_contract_tenant(engine, tid: str) -> None:
    now = datetime.now(timezone.utc)
    with engine.begin() as conn:
        conn.execute(pg_insert(tenants).values(tenant_id=tid, name=tid, status="active").on_conflict_do_nothing())
        conn.execute(pg_insert(app_settings).values(tenant_id=tid, key="daily_list_active", value_json={"active": False}).on_conflict_do_nothing())
        conn.execute(pg_insert(app_settings).values(tenant_id=tid, key="client_stop_limit", value_json={"limit": 2}).on_conflict_do_nothing())
        conn.execute(pg_insert(app_settings).values(tenant_id=tid, key="adzuna_daily_call_cap", value_json={"cap": 26}).on_conflict_do_nothing())
        conn.execute(pg_insert(app_settings).values(tenant_id=tid, key="jobspy_daily_query_cap", value_json={"cap": 208}).on_conflict_do_nothing())

        conn.execute(signals_raw.insert(), [
            {"tenant_id": tid, "signal_id": "sig-s20-1", "source_type": "JOB-RCM", "organisation": "Valley Pain PC", "job_title": "Medical Biller", "state": "PA", "city": "Bethlehem", "specialty": "pain_management", "signal_date": "2026-12-09", "quote": "Hiring Medical Biller to fix denied claims.", "source_url": "https://example.com/1"},
            {"tenant_id": tid, "signal_id": "sig-ns-1", "source_type": "JOB-RCM", "organisation": "Summit Clinic", "job_title": "AR Specialist", "state": "TX", "city": "Austin", "specialty": "internal_medicine", "signal_date": "2026-12-09", "quote": "Hiring AR Specialist.", "source_url": "https://example.com/2"},
            {"tenant_id": tid, "signal_id": "sig-excl-1", "source_type": "JOB-RCM", "organisation": "Elite GYN", "job_title": "Medical Biller", "state": "VA", "city": "Annandale", "specialty": "obgyn", "signal_date": "2026-12-08", "quote": "Hiring Medical Biller.", "source_url": "https://example.com/3"},
            {"tenant_id": tid, "signal_id": "sig-rej-1", "source_type": "JOB-RCM", "organisation": "Big Hospital", "job_title": "RN", "state": "NY", "city": "NYC", "specialty": "obgyn", "signal_date": "2026-12-08", "quote": "RN role", "source_url": "https://example.com/4"},
        ])
        conn.execute(signals_accepted.insert(), [
            {"tenant_id": tid, "signal_id": "sig-s20-1", "source_type": "JOB-RCM", "organisation": "Valley Pain PC", "job_title": "Medical Biller", "state": "PA", "city": "Bethlehem", "specialty": "pain_management", "signal_date": "2026-12-09", "quote": "Hiring Medical Biller to fix denied claims.", "source_url": "https://example.com/1"},
            {"tenant_id": tid, "signal_id": "sig-ns-1", "source_type": "JOB-RCM", "organisation": "Summit Clinic", "job_title": "AR Specialist", "state": "TX", "city": "Austin", "specialty": "internal_medicine", "signal_date": "2026-12-09", "quote": "Hiring AR Specialist.", "source_url": "https://example.com/2"},
            {"tenant_id": tid, "signal_id": "sig-excl-1", "source_type": "JOB-RCM", "organisation": "Elite GYN", "job_title": "Medical Biller", "state": "VA", "city": "Annandale", "specialty": "obgyn", "signal_date": "2026-12-08", "quote": "Hiring Medical Biller.", "source_url": "https://example.com/3"},
        ])
        conn.execute(signals_rejected.insert(), [
            {"tenant_id": tid, "signal_id": "sig-rej-1", "source_type": "JOB-RCM", "organisation": "Big Hospital", "reject_code": "too_large", "reject_detail": "Hospital"}
        ])
        conn.execute(leads.insert(), [
            {
                "tenant_id": tid, "signal_id": "sig-s20-1", "source_type": "JOB-RCM", "source_url": "https://example.com/1",
                "signal_date": "2026-12-09", "quote": "Hiring Medical Biller to fix denied claims.", "organisation": "Valley Pain PC",
                "job_title": "Medical Biller", "state": "PA", "city": "Bethlehem", "specialty": "pain_management",
                "npi": "1112223334", "npi_org_name": "VALLEY PAIN PC", "npi_city": "BETHLEHEM", "npi_state": "PA",
                "npi_phone": "6109549040", "phone": "6109549040", "website": "https://valleypain.example/",
                "score": "88", "score_num": 88, "band": "priority", "score_reasons": "+30 Hiring biller; +10 Urgent denial backlog", "signal_strength": "strong",
                "eligibility_tier": "A", "eligibility_reason": "npi_website_phone_verified", "selected": "true",
                "route": "phone", "angle": "A", "stage": "queued", "suppressed": False,
            },
            {
                "tenant_id": tid, "signal_id": "sig-ns-1", "source_type": "JOB-RCM", "source_url": "https://example.com/2",
                "signal_date": "2026-12-09", "quote": "Hiring AR Specialist.", "organisation": "Summit Clinic",
                "job_title": "AR Specialist", "state": "TX", "city": "Austin", "specialty": "internal_medicine",
                "npi": "2223334445", "npi_org_name": "SUMMIT CLINIC", "npi_city": "AUSTIN", "npi_state": "TX",
                "npi_phone": "5125551234", "phone": "5125551234", "website": "",
                "score": "76", "score_num": 76, "band": "high", "score_reasons": "+22 AR hiring signal", "signal_strength": "strong",
                "eligibility_tier": "B", "eligibility_reason": "npi_phone_only_verified", "selected": "false",
                "route": "phone", "angle": "B", "stage": "ready", "suppressed": False,
            },
            {
                "tenant_id": tid, "signal_id": "sig-excl-1", "source_type": "JOB-RCM", "source_url": "https://example.com/3",
                "signal_date": "2026-12-08", "quote": "Hiring Medical Biller.", "organisation": "Elite GYN",
                "job_title": "Medical Biller", "state": "VA", "city": "Annandale", "specialty": "obgyn",
                "npi": "", "npi_org_name": "", "npi_city": "", "npi_state": "", "npi_phone": "",
                "website": "https://elitegyn.example/", "phone": "7035550101", "score": "68", "score_num": 68, "band": "high",
                "score_reasons": "", "signal_strength": "strong", "eligibility_tier": "E", "eligibility_reason": "mso_affiliated:privia", "selected": "false",
                "route": "", "angle": "", "stage": "excluded", "suppressed": True,
            },
        ])
        conn.execute(outreach_log.insert(), [
            {
                "tenant_id": tid, "signal_id": "sig-s20-1", "organisation": "Valley Pain PC", "specialty": "pain_management",
                "state": "PA", "signal_type": "JOB-RCM", "signal_date": "2026-12-09", "score": "88", "potential": "priority",
                "route": "phone", "angle": "A", "phone": "6109549040", "draft_ref": "draft-01-phone-A",
            }
        ])
        conn.execute(call_sheet.insert(), [
            {
                "tenant_id": tid, "list_name": "sprint20", "list_date": "sprint20", "row_order": 1,
                "signal_id": "sig-s20-1", "organisation": "Valley Pain PC", "specialty": "pain_management",
                "city": "Bethlehem", "state": "PA", "timezone": "EST", "best_local_call_window_ist": "20:00-22:30 IST",
                "phone": "6109549040", "signal_job_title": "Medical Biller", "signal_type": "JOB-RCM",
                "signal_date": "2026-12-09", "verbatim_signal_quote": "Hiring Medical Biller to fix denied claims.",
                "tier": "A", "score": "88", "angle": "A", "opener_text": "Hi, saw Valley Pain PC is hiring...", "is_active": True,
            },
            {
                "tenant_id": tid, "list_name": "next_sprint", "list_date": "2026-12-09", "row_order": 1,
                "signal_id": "sig-ns-1", "organisation": "Summit Clinic", "specialty": "internal_medicine",
                "city": "Austin", "state": "TX", "timezone": "CST", "best_local_call_window_ist": "20:30-23:00 IST",
                "phone": "5125551234", "signal_job_title": "AR Specialist", "signal_type": "JOB-RCM",
                "signal_date": "2026-12-09", "verbatim_signal_quote": "Hiring AR Specialist.",
                "tier": "B", "score": "76", "angle": "B", "opener_text": "Hi, saw Summit Clinic is hiring...", "is_active": True,
            },
        ])
        conn.execute(dead_letters.insert(), [
            {
                "tenant_id": tid, "job_name": "process_pipeline", "stage": "stage4:contacts",
                "source": "https://valleypain.example/", "item_id": "sig-ns-1", "error_type": "jina_fetch_error",
                "error_message": "homepage_fetch_failed:http_402", "payload_json": {"website": "https://valleypain.example/"},
                "dedupe_key": f"dl:{tid}:1", "status": "pending",
            }
        ])
        conn.execute(source_quotas.insert(), [
            {
                "tenant_id": tid, "source_name": "adzuna", "period_date": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
                "calls_used": 26, "calls_limit": 26, "status": "paused_cap",
                "last_error": "Paused until tomorrow: daily limit reached",
            }
        ])
        conn.execute(lead_events.insert(), [
            {
                "tenant_id": tid, "signal_id": "sig-s20-1", "event_type": "collected", "event_at": now - timedelta(hours=2),
                "summary": "Found job posting: Medical Biller", "details_json": {}, "event_key": f"ev1:{tid}",
            }
        ])
        conn.execute(
            pg_insert(crm_users)
            .values(
                email=f"owner_{tid}@example.com",
                full_name="Test Owner",
                role="owner",
                allowed_tenants_json=[tid],
                password_hash=hash_password("StrongPassphrase!2026"),
                is_active=True,
            )
            .on_conflict_do_nothing(index_elements=["email"])
        )


def test_fixes_1_2_4_rules_and_mso_detection():
    cfg = load_search_terms()
    # Fix 2: MSO footer detection catches Privia (e.g., Elite Gynecology Center pattern)
    mso_hits = extract_mso_platforms_from_text(
        "Elite Gynecology Center Copyright 2026 Privia Health LLC",
        cfg=cfg,
        footer_text="Copyright © 2026 Privia Medical Group",
        link_hosts=["www.priviahealth.com"],
        practice_org="Elite Gynecology Center",
    )
    assert "mso_platform:privia" in mso_hits
    tier_mso, reason_mso = classify_lead_eligibility(
        {"signal_id": "x1", "organisation": "Elite Gynecology Center", "enterprise_markers": "mso_platform:privia", "website": "https://www.elitegynecologycenter.com/", "phone": "7038440171"},
        cfg=cfg,
    )
    assert tier_mso == "E" and reason_mso == "mso_affiliated:privia"
    assert human_reason_label(reason_mso) == "Part of a larger group that handles billing centrally"

    # Guard: independent clinics & service menus ("Pediatric Care Women's Care Imaging") do not false-match MSO
    no_mso = extract_mso_platforms_from_text(
        "PedIM Healthcare Adult Care Pediatric Care Women's Care Imaging",
        cfg=cfg,
        footer_text="© 2026 PedIM Healthcare",
        practice_org="PedIM Healthcare",
    )
    assert no_mso == []
    wc_mso = extract_mso_platforms_from_text(
        "Clinic website powered by Women's Care",
        cfg=cfg,
        footer_text="Part of Women's Care Florida",
        practice_org="Bayshore OBGYN",
    )
    assert wc_mso == ["mso_platform:women's care"]

    # Fix 1: Swap exclusions stay Tier E pool-wide
    assert classify_lead_eligibility({"organisation": "Utah Hemorrhoid Specialists", "job_title": "Patient Coordinator, Billing and Marketing", "npi": "123", "npi_phone": "8015147100"}, cfg=cfg) == ("E", "specialty_mismatch:colorectal_not_obgyn")
    assert classify_lead_eligibility({"organisation": "The Steadman Clinic", "job_title": "Practice Manager", "npi": "123", "website": "https://www.thesteadmanclinic.com/", "phone": "9704761100"}, cfg=cfg) == ("E", "orthopaedic_enterprise")
    assert classify_lead_eligibility({"organisation": "Sun Pain Management", "source_type": "JOB-RCM", "job_title": "Front Desk/Referral Coordinator", "npi": "123", "phone": "6025890500"}, cfg=cfg) == ("E", "non_billing_signal")
    assert classify_lead_eligibility({"organisation": "Normal Clinic", "eligibility_tier": "E", "eligibility_reason": "entity_location_mismatch"}, cfg=cfg) == ("E", "entity_location_mismatch")

    # Fix 4: Scheduler cron updated to 08:00 & 20:00 IST with process_pipeline 20 mins after
    specs = {s.job_name: s for s in build_job_specs()}
    assert "hour='8,20'" in str(specs["collect_signals"].trigger)
    assert "minute='0'" in str(specs["collect_signals"].trigger)
    assert "hour='8,20'" in str(specs["process_pipeline"].trigger)
    assert "minute='20'" in str(specs["process_pipeline"].trigger)


def test_fix4_daily_cap_and_429_log_cleanly(pg_engine, tmp_path):
    tid = f"cap_{uuid4().hex[:8]}"
    d_dir = tmp_path / "data"
    o_dir = tmp_path / "outreach"
    d_dir.mkdir()
    o_dir.mkdir()
    with pg_engine.begin() as conn:
        conn.execute(pg_insert(tenants).values(tenant_id=tid, name=tid, status="active").on_conflict_do_nothing())
        conn.execute(pg_insert(app_settings).values(tenant_id=tid, key="adzuna_daily_call_cap", value_json={"cap": 26}).on_conflict_do_nothing())
        conn.execute(pg_insert(app_settings).values(tenant_id=tid, key="jobspy_daily_query_cap", value_json={"cap": 208}).on_conflict_do_nothing())

    calls = 0

    def fake_runner(*, data_dir, adapters):
        nonlocal calls
        calls += 1
        return {
            "summaries": {
                "adzuna": {"status": "partial", "rows": 50, "error": "Reached configured ADZUNA_MAX_CALLS_PER_RUN (13)", "calls_made": 13},
                "jobspy": {"status": "partial", "rows": 100, "error": "Reached JOBSPY_MAX_QUERIES (104)", "queries_run": 104, "site_counts": {"indeed": 100, "google": 0}},
            },
            "post_dedupe_batch": 150,
        }

    try:
        r1 = run_collect_signals_job(pg_engine, data_dir=d_dir, outreach_dir=o_dir, adapters=["adzuna", "jobspy"], tenant_id=tid, adapter_runner_fn=fake_runner)
        r2 = run_collect_signals_job(pg_engine, data_dir=d_dir, outreach_dir=o_dir, adapters=["adzuna", "jobspy"], tenant_id=tid, adapter_runner_fn=fake_runner)
        # Third run today hits daily cap (26/208) before even invoking runner!
        r3 = run_collect_signals_job(pg_engine, data_dir=d_dir, outreach_dir=o_dir, adapters=["adzuna", "jobspy"], tenant_id=tid, adapter_runner_fn=fake_runner)
        assert r1["status"] == "ok" and r2["status"] == "ok" and r3["status"] == "ok"
        assert calls == 2

        with pg_engine.connect() as conn:
            q_az = conn.execute(
                source_quotas.select().where(source_quotas.c.tenant_id == tid, source_quotas.c.source_name == "adzuna")
            ).mappings().first()
            dl_cnt = conn.execute(dead_letters.select().where(dead_letters.c.tenant_id == tid)).fetchall()
        assert q_az["calls_used"] == 26
        assert q_az["status"] == "paused_cap"
        assert "Paused until tomorrow: daily limit reached" in q_az["last_error"]
        assert len(dl_cnt) == 0  # Daily cap stop must NOT create dead letters
    finally:
        _cleanup_tenant(pg_engine, tid)


def test_fix8_alerts_policy_and_format(pg_engine, monkeypatch):
    tid = f"alt_{uuid4().hex[:8]}"
    with pg_engine.begin() as conn:
        conn.execute(pg_insert(tenants).values(tenant_id=tid, name=tid, status="active").on_conflict_do_nothing())

    sent_payloads = []

    class FakeResp:
        status_code = 200
        text = '{"ok": true}'

    def fake_post(url, json, timeout):
        sent_payloads.append({"url": url, "json": json})
        return FakeResp()

    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "bot_secret_999")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "1234567")
    try:
        t1 = send_connection_test_alert(pg_engine, tenant_id=tid, post_fn=fake_post)
        t2 = send_connection_test_alert(pg_engine, tenant_id=tid, post_fn=fake_post)
        assert t1["sent"] is True and sent_payloads[0]["json"]["text"] == "DenialsDoctor console connected"
        assert t2["sent"] is False  # One-shot connected ping only

        # Neutral reply must NOT trigger alert
        neut = send_hot_lead_alert(pg_engine, {"signal_id": "s1", "organisation": "Clinic A"}, reply_text="Out of office", reply_class="ooo", tenant_id=tid, post_fn=fake_post)
        assert neut["sent"] is False

        # Positive reply formats Section 1.5 card cleanly
        pos = send_hot_lead_alert(
            pg_engine,
            {"signal_id": "s1", "organisation": "Valley Pain Specialists", "city": "Bethlehem", "state": "PA", "job_title": "Denial Specialist", "signal_date": "2026-12-12", "score": "95", "contact_title": "Office manager", "phone": "610-954-9040"},
            reply_text="Yes, call Thursday",
            reply_class="positive",
            tenant_id=tid,
            post_fn=fake_post,
        )
        assert pos["sent"] is True
        assert "HOT LEAD: Valley Pain Specialists (Bethlehem, PA)" in pos["body"]
        assert "Open: http://localhost:3000/leads/s1" in pos["body"]

        # Guardrail alert throttled once per 6h
        g1 = send_system_guardrail_alert(pg_engine, issue_key="all_sources_failing", message="All failed", tenant_id=tid, post_fn=fake_post)
        g2 = send_system_guardrail_alert(pg_engine, issue_key="all_sources_failing", message="All failed", tenant_id=tid, post_fn=fake_post)
        assert g1["sent"] is True and g2["status"] == "throttled_6h"
    finally:
        _cleanup_tenant(pg_engine, tid)


def test_step3_all_7_screen_endpoints_contract(pg_engine, monkeypatch):
    from src.api.app import app as module_app, create_app

    assert module_app is not None

    tid = f"api_{uuid4().hex[:8]}"
    secret_val = "super_secret_token_do_not_expose_777"
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", secret_val)
    monkeypatch.setenv("ADZUNA_APP_KEY", "secret_adzuna_key_888")

    _seed_contract_tenant(pg_engine, tid)
    app = create_app(enable_scheduler=False, run_catchup_on_start=False, keep_wsl_alive=False, tenant_id=tid, sync_csv=False)
    try:
        with TestClient(app) as client:
            # 0. Security: Unauthenticated access blocked before login
            assert client.get("/api/today").status_code == 401
            r_login = client.post("/api/auth/login", json={"email": f"owner_{tid}@example.com", "password": "StrongPassphrase!2026"})
            assert r_login.status_code == 200
            client.headers.update({"X-CSRF-Token": r_login.json()["csrf_token"]})

            # 1. Screen 1: /api/today
            r_today = client.get("/api/today")
            assert r_today.status_code == 200
            assert secret_val not in r_today.text and "secret_adzuna_key_888" not in r_today.text
            td = r_today.json()
            assert td["tonight_calls"]["active_list_name"] == "sprint20"
            assert td["tonight_calls"]["count"] == 1
            assert td["tonight_calls"]["next_sprint_queued_count"] == 1
            assert any(c["channel"] == "email" and "Manual only:" in c["note"] for c in td["channels"])
            assert all("drilldown_url" in step for step in td["funnel"])

            # 2. Screen 2: /api/leads + plain English + filter chips
            r_leads = client.get("/api/leads?filter=excluded")
            assert r_leads.status_code == 200
            ld_data = r_leads.json()
            assert ld_data["total"] == 1
            assert ld_data["items"][0]["confidence_label"] == human_tier_label("E")
            assert ld_data["items"][0]["reason_label"] == "Part of a larger group that handles billing centrally"

            # 3. Screen 3: /api/leads/{id} + actions
            r_det = client.get("/api/leads/sig-s20-1")
            assert r_det.status_code == 200
            det = r_det.json()
            assert "Valley Pain PC" in det["header"]["organisation"]
            assert len(det["scoring"]["reasons"]) >= 1
            assert "Reply STOP" in det["draft_preview"]["email_preview"]

            r_note = client.post("/api/leads/sig-s20-1/action", json={"action": "add_note", "note": "Spoke to front desk"})
            assert r_note.status_code == 200

            # 4. Screen 4: /api/calls & outcomes (interested, callback, wrong_number, sprint20 completion switch)
            r_calls = client.get("/api/calls")
            assert r_calls.status_code == 200
            cs = r_calls.json()
            assert cs["active_list_name"] == "sprint20"
            assert len(cs["tz_groups"]) == 1
            assert cs["tz_groups"][0]["calls"][0]["signal_id"] == "sig-s20-1"

            # Logging Interested on the only Sprint 20 row flips sprint20_logged == 1/1 -> activates next_sprint!
            r_out = client.post(
                "/api/calls/sig-s20-1/outcome",
                json={"outcome": "interested", "contact_name": "Jane Doe", "contact_role": "Office Manager", "direct_email": "jane@valleypain.example", "notes": "Call Thursday"},
            )
            assert r_out.status_code == 200
            r_calls_after = client.get("/api/calls").json()
            assert r_calls_after["active_list_name"] == "next_sprint"
            assert r_calls_after["tz_groups"][0]["calls"][0]["signal_id"] == "sig-ns-1"

            # Wrong number moves sig-ns-1 to needs_research and clears phone
            r_wrong = client.post("/api/calls/sig-ns-1/outcome", json={"outcome": "wrong_number"})
            assert r_wrong.status_code == 200
            det_ns = client.get("/api/leads/sig-ns-1").json()
            assert det_ns["header"]["phone"] == ""
            assert det_ns["header"]["stage"] == "research"

            # 5. Screen 5: /api/opportunities & 2-won-client stop controller
            r_opp = client.get("/api/opportunities")
            assert r_opp.status_code == 200
            assert any(item["signal_id"] == "sig-s20-1" for item in r_opp.json()["items"])

            # Win client 1, then win client 2 -> stop_controller_triggered
            client.post("/api/opportunities/sig-s20-1/decision", json={"decision": "mark_won", "note": "Signed"})
            r_win2 = client.post("/api/leads/sig-ns-1/action", json={"action": "mark_won", "note": "Signed 2"})
            assert r_win2.status_code == 200
            assert r_win2.json()["stop_controller_triggered"] is True

            # 6. Screen 6: /api/health, dead letters & pause/resume
            r_hlth = client.get("/api/health")
            assert r_hlth.status_code == 200
            assert secret_val not in r_hlth.text
            hd = r_hlth.json()
            assert hd["pending_dead_letters"] == 1
            assert any(s["source"] == "adzuna" and s["status_label"] == "Paused until tomorrow: daily limit reached" for s in hd["sources"])
            dl_id = hd["dead_letters"][0]["id"]
            assert client.post(f"/api/dead-letters/{dl_id}/resolve", json={"note": "Verified ok"}).status_code == 200
            assert client.post("/api/system/resume").status_code == 200

            # 7. Screen 7: /api/settings + /api/meta/glossary
            r_set = client.get("/api/settings")
            assert r_set.status_code == 200
            assert secret_val not in r_set.text
            assert r_set.json()["daily_caps"]["adzuna_daily_call_cap"] == 26
            r_patch = client.patch("/api/settings", json={"daily_list_active": True, "adzuna_daily_call_cap": 30})
            assert r_patch.status_code == 200
            assert r_patch.json()["call_list_mode"]["daily_list_active"] is True
            assert r_patch.json()["daily_caps"]["adzuna_daily_call_cap"] == 30

            r_gl = client.get("/api/meta/glossary")
            assert r_gl.status_code == 200
            assert {g["term"] for g in r_gl.json()["glossary"]} >= {"Signal", "Tier", "NPI", "Catch-all", "Suppression", "Dead letter"}

            # 8. Frontend SPA routes (/, /calls) must serve built HTML while unknown /api/* returns JSON 404
            from src.api.app import FRONTEND_DIST_DIR
            if (FRONTEND_DIST_DIR / "index.html").exists():
                r_root = client.get("/")
                assert r_root.status_code == 200
                assert "DenialsDoctor Outreach Console" in r_root.text
                for spa_route in ("/calls", "/leads", "/leads/sig-s20-1", "/opportunities", "/health", "/settings"):
                    r_spa = client.get(spa_route)
                    assert r_spa.status_code == 200
                    assert "DenialsDoctor Outreach Console" in r_spa.text
                r_missing_api = client.get("/api/not-a-real-route")
                assert r_missing_api.status_code == 404
                assert r_missing_api.json() == {"detail": "Not found"}

            # 9. Review queue removed from /api/today needs_you; Screen 2 holds weekly 10-row batch + signal_strength + 1-per-practice
            assert all(item["type"] != "review_queue" for item in td["needs_you"]["items"])
            r_leads_all = client.get("/api/leads")
            assert r_leads_all.status_code == 200
            assert "review_queue_card" in r_leads_all.json()
            assert r_leads_all.json()["review_queue_card"]["action_label"] == "Review 10 signals"
            assert any(it.get("signal_strength_label") == "Hiring for a billing role" for it in r_leads_all.json()["items"])
            r_leads_dedupe = client.get("/api/leads?one_per_practice=true&signal_strength=strong")
            assert r_leads_dedupe.status_code == 200
            assert all(it.get("signal_strength") == "strong" for it in r_leads_dedupe.json()["items"])
            r_det_check = client.get("/api/leads/sig-s20-1")
            assert r_det_check.status_code == 200
            assert r_det_check.json()["signal_card"]["signal_strength_label"] == "Hiring for a billing role"
            r_alert_ping = client.post("/api/alerts/test-connection")
            assert r_alert_ping.status_code == 200
            assert secret_val not in r_alert_ping.text
    finally:
        _cleanup_tenant(pg_engine, tid)


def test_fixes_1_2_3_4_regression(pg_engine, tmp_path):
    """Test narrowed non_billing_signal, resolver per-lead checkpoint resume, and interrupted vs failed status."""
    from src.common import LEADS_FIELDS, write_csv_rows
    from src.jobs.scheduler import ConsoleScheduler, ScheduledJobSpec, compute_startup_catchups
    from src.pipeline.resolve import run_resolver
    from apscheduler.triggers.interval import IntervalTrigger
    from datetime import timedelta

    cfg = load_search_terms()

    # 1. Narrowed non_billing_signal: keeps front-desk clinic role doing prior auths/RCM, excludes pure front desk
    t_yes, _ = classify_lead_eligibility(
        {
            "source_type": "JOB-RCM",
            "organisation": "Dr Isaac Pain Clinic",
            "job_title": "Front Desk Medical Receptionist",
            "quote": "prior authorizations, insurance calls, and basic RCM/billing-related tasks",
            "specialty": "pain_management",
            "npi": "1234567890",
            "npi_phone": "2015551234",
            "state": "NJ",
            "city": "Englewood Cliffs",
        },
        cfg=cfg,
    )
    assert t_yes == "B"

    t_no, r_no = classify_lead_eligibility(
        {
            "source_type": "JOB-RCM",
            "organisation": "Millie Practice",
            "job_title": "Practice Manager",
            "quote": "All major insurance plans cover our maternity services.",
            "description_excerpt": "Manage office schedule and staff coordination.",
            "specialty": "obgyn",
            "npi": "1234567890",
            "npi_phone": "6505551234",
            "state": "CA",
            "city": "Los Altos",
        },
        cfg=cfg,
    )
    assert t_no == "E" and r_no == "non_billing_signal"

    # 2. Resolver per-lead checkpoint resume skips completed IDs after crash
    write_csv_rows(
        tmp_path / "leads.csv",
        LEADS_FIELDS,
        [
            {"signal_id": "s1", "organisation": "Clinic One", "state": "PA", "city": "Bethlehem"},
            {"signal_id": "s2", "organisation": "Clinic Two", "state": "TX", "city": "Austin"},
        ],
    )
    seen_calls: list[str] = []

    def _flaky_npi(org: str, state: str):
        seen_calls.append(org)
        if org == "Clinic Two" and len(seen_calls) == 2:
            raise RuntimeError("Simulated mid-resolve crash")
        return ([], "")

    with pytest.raises(RuntimeError, match="Simulated mid-resolve crash"):
        run_resolver(
            data_dir=tmp_path,
            npi_fetcher=_flaky_npi,
            website_finder=lambda *a: ("", "no_confident_site"),
            cfg=cfg,
        )
    assert (tmp_path / "resolve_checkpoint.json").exists()

    # Second call resumes from checkpoint and does NOT re-query Clinic One!
    res2 = run_resolver(
        data_dir=tmp_path,
        npi_fetcher=_flaky_npi,
        website_finder=lambda *a: ("", "no_confident_site"),
        cfg=cfg,
    )
    assert res2["resumed_from_checkpoint"] is True
    assert res2["skipped_checkpointed"] == 1
    assert res2["processed_this_run"] == 1
    assert seen_calls == ["Clinic One", "Clinic Two", "Clinic Two"]
    assert not (tmp_path / "resolve_checkpoint.json").exists()

    # 2b. resolve_lead_row with website_finder=None must not fail with NameError on cfg
    from src.pipeline.resolve import resolve_lead_row
    import src.pipeline.resolve as resolve_mod
    orig_fetch = resolve_mod.fetch_site_enterprise_markers
    try:
        resolve_mod.fetch_site_enterprise_markers = lambda url, **kw: ["mso_platform:privia"] if kw.get("cfg") else []
        res_row = resolve_lead_row(
            {"organisation": "Elite GYN", "npi": "123", "website": "https://elitegyn.example/", "city": "Annandale", "state": "VA"},
            cfg=cfg,
        )
        assert "mso_platform:privia" in res_row.get("enterprise_markers", "")
    finally:
        resolve_mod.fetch_site_enterprise_markers = orig_fetch

    # 3. Orphaned worker restarts mark 'interrupted' (not 'failed') and trigger startup catchup resume
    tid = f"test_int_{uuid4().hex[:8]}"
    try:
        _seed_contract_tenant(pg_engine, tid)
        with pg_engine.begin() as conn:
            conn.execute(
                workflow_runs.insert().values(
                    tenant_id=tid,
                    job_name="process_pipeline",
                    stage="stage3:resolve",
                    trigger_type="scheduled",
                    status="running",
                )
            )
        sched = ConsoleScheduler(pg_engine, tenant_id=tid, run_catchup_on_start=False)
        sched._cleanup_orphaned_runs()
        with pg_engine.connect() as conn:
            st = conn.execute(
                workflow_runs.select().where(workflow_runs.c.tenant_id == tid, workflow_runs.c.job_name == "process_pipeline")
            ).mappings().first()
            assert st["status"] == "interrupted"
        specs = [
            ScheduledJobSpec(
                job_name="process_pipeline",
                trigger=IntervalTrigger(hours=12),
                fn=lambda e, **k: {"status": "ok"},
                catchup_lookback=timedelta(hours=1),
                allow_startup_catchup=True,
            )
        ]
        due = compute_startup_catchups(pg_engine, specs=specs, tenant_id=tid)
        assert [s.job_name for s in due] == ["process_pipeline"]
    finally:
        _cleanup_tenant(pg_engine, tid)


def test_plain_english_display_helpers_and_grammar() -> None:
    from src.api.helpers import (
        clean_quote_for_display,
        fix_opener_text,
        format_duration_human,
        humanize_health_note,
        humanize_job_name,
        humanize_timeline_summary,
        smart_display_text,
    )
    from src.pipeline.drafts import render_draft_text

    assert smart_display_text("LEBANON PAIN MANAGEMENT CLINIC, P.C.") == "Lebanon Pain Management Clinic, P.C."
    assert smart_display_text("PEDIATRICS & PAIN") == "Pediatrics & Pain"
    assert smart_display_text("commonwealth management") == "Commonwealth Management"
    assert smart_display_text("PRESIDENT") == "President"
    assert smart_display_text("Valley Pain PC") == "Valley Pain PC"
    assert smart_display_text("IMPB") == "IMPB"
    assert smart_display_text("CARY", is_city=True) == "Cary"
    assert smart_display_text("OB/GYN BILLING COORDINATOR") == "OB/GYN Billing Coordinator"

    assert clean_quote_for_display("Seeking **experienced Insurance Specialist** now") == "Seeking experienced Insurance Specialist now"
    t_sum = humanize_timeline_summary("Qualified JOB-RCM active_hiring_need tier B and (draft-01-phone-A)")
    assert "JOB-RCM" not in t_sum and "active_hiring_need" not in t_sum and "draft-01" not in t_sum
    assert "Angle A script" in t_sum
    assert humanize_job_name("stage1:gate") == "Screen raw signals"
    assert humanize_job_name("reply_reader") == "Reply reader"
    assert format_duration_human(298406) == "4m 58s"
    assert ".env" not in humanize_health_note("Reddit OAuth creds incomplete in .env (REDDIT_CLIENT_ID required)")

    fixed = fix_opener_text(
        "Hi, this is Rajesh with DenialsDoctor. I saw PEDIATRICS & PAIN is hiring a Insurance Verification Specialist.",
        org_raw="PEDIATRICS & PAIN",
        org_display="Pediatrics & Pain",
    )
    assert "Pediatrics & Pain is hiring an Insurance Verification Specialist" in fixed

    row_ins = {"organisation": "Oasis Clinic", "job_title": "Insurance Specialist", "contact_name": "Jane Doe", "city": "Mesa", "state": "AZ"}
    assert "hiring an Insurance Specialist" in render_draft_text(row_ins, "phone", "A", "Rajesh", "1 Main St")
    row_rcm = {**row_ins, "job_title": "RCM Coordinator"}
    assert "hiring an RCM Coordinator" in render_draft_text(row_rcm, "email", "A", "Rajesh", "1 Main St")
    row_uni = {**row_ins, "job_title": "Unified Claims Clerk"}
    assert "hiring a Unified Claims Clerk" in render_draft_text(row_uni, "phone", "A", "Rajesh", "1 Main St")
