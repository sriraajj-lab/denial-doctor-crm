"""Acceptance tests for Part 1 Steps 1-2: PostgreSQL schema, CSV importer, scheduler & dead letters."""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from src.common import (
    BILLING_COMPANIES_FIELDS,
    DATA_DIR,
    ERRORS_FIELDS,
    LEADS_FIELDS,
    OUTREACH_DIR,
    OUTREACH_LOG_FIELDS,
    RESEARCH_QUEUE_FIELDS,
    REVIEW_QUEUE_FIELDS,
    RUN_LOG_FIELDS,
    SIGNALS_ACCEPTED_FIELDS,
    SIGNALS_RAW_FIELDS,
    SIGNALS_REJECTED_FIELDS,
    SUPPRESSED_LEADS_FIELDS,
    write_csv_rows,
)
from src.db.importer import import_all_csvs, verify_csv_db_counts
from src.db.labels import human_reason_label, human_tier_label
from src.db.schema import (
    billing_companies,
    call_sheet,
    create_schema,
    dead_letters,
    lead_events,
    leads,
    legacy_run_log,
    manual_signals,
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
from src.jobs.pipeline_jobs import (
    run_build_call_list_job,
    run_collect_signals_job,
    run_health_check_job,
    run_morning_digest_job,
    run_weekly_learning_report_job,
)
from src.jobs.scheduler import compute_startup_catchups


def _cleanup_tenant(engine, tenant_id: str) -> None:
    tables = [
        call_sheet,
        dead_letters,
        workflow_runs,
        source_quotas,
        lead_events,
        outreach_log,
        rejected_suppressed,
        research_queue,
        leads,
        review_queue,
        billing_companies,
        signals_rejected,
        signals_accepted,
        signals_raw,
        manual_signals,
        pipeline_errors,
        legacy_run_log,
        tenants,
    ]
    with engine.begin() as conn:
        for tbl in tables:
            conn.execute(delete(tbl).where(tbl.c.tenant_id == tenant_id))


@pytest.fixture()
def pg_engine():
    engine = create_db_engine()
    create_schema(engine)
    yield engine
    engine.dispose()


def test_plain_english_labels_map_section_1_6():
    assert "Fully verified" in human_tier_label("A")
    assert "Phone verified" in human_tier_label("B")
    assert "Website verified" in human_tier_label("C")
    assert "Needs research" in human_tier_label("D")
    assert "Excluded" == human_tier_label("E")
    assert "Too big" in human_reason_label("too_large_post_resolve")
    assert "recruiter" in human_reason_label("staffing_agency")
    assert "billing company" in human_reason_label("billing_company")
    assert "specialties" in human_reason_label("specialty_unconfirmed")
    assert "patient data" in human_reason_label("phi_risk")
    assert "any address" in human_reason_label("catch_all")
    assert "Email not confirmed" in human_reason_label("unknown")
    assert "failed after retries" in human_reason_label("dead_letter")


def test_live_production_db_csv_parity(pg_engine):
    if not (DATA_DIR / "leads.csv").exists():
        pytest.skip("Production CSVs not present")
    verify = verify_csv_db_counts(pg_engine, data_dir=DATA_DIR, outreach_dir=OUTREACH_DIR)
    for tbl in ("signals_raw", "billing_companies", "manual_signals", "research_queue", "rejected_suppressed", "outreach_log", "call_sheet", "pipeline_errors"):
        assert verify["tables"][tbl]["match"], f"Mismatched {tbl}: {verify['tables'][tbl]}"
    assert verify["h_column_mismatches"] == []


def test_csv_importer_exact_parity_and_h_column_preservation(pg_engine, tmp_path):
    tid = f"test_{uuid4().hex[:10]}"
    from sqlalchemy.dialects.postgresql import insert as pg_insert

    with pg_engine.begin() as conn:
        conn.execute(pg_insert(tenants).values(tenant_id=tid, name=tid, status="active").on_conflict_do_nothing())

    data_d = tmp_path / "data"
    out_d = tmp_path / "outreach"
    data_d.mkdir()
    out_d.mkdir()

    try:
        sig1 = {
            "signal_id": "s-h-1",
            "source_type": "JOB-RCM",
            "source_external_id": "ind:1",
            "source_url": "https://example.com/1",
            "signal_date": "2026-12-07",
            "quote": "Hiring OB/GYN Billing Specialist",
            "organisation": "Oak OBGYN Clinic",
            "job_title": "Billing Specialist",
            "state": "GA",
            "city": "Valdosta",
            "specialty": "obgyn",
            "description_excerpt": "Billing specialist role",
            "collected_at": "2026-12-08T10:00:00Z",
            "phi_risk": "false",
            "gate_checked_at": "2026-12-08T10:05:00Z",
        }
        write_csv_rows(data_d / "signals_raw.csv", SIGNALS_RAW_FIELDS, [sig1])
        write_csv_rows(data_d / "signals_accepted.csv", SIGNALS_ACCEPTED_FIELDS, [sig1])
        write_csv_rows(data_d / "signals_rejected.csv", SIGNALS_REJECTED_FIELDS, [])
        write_csv_rows(data_d / "billing_companies.csv", BILLING_COMPANIES_FIELDS, [])
        write_csv_rows(data_d / "review_queue.csv", REVIEW_QUEUE_FIELDS, [])
        write_csv_rows(data_d / "research_queue.csv", RESEARCH_QUEUE_FIELDS, [])
        write_csv_rows(data_d / "rejected_suppressed.csv", SUPPRESSED_LEADS_FIELDS, [])
        write_csv_rows(data_d / "errors.csv", ERRORS_FIELDS, [{"timestamp": "2026-12-08T10:00:00Z", "stage": "test", "source": "adzuna", "item_id": "1", "error_type": "err", "detail": "sample"}])
        write_csv_rows(data_d / "run_log.csv", RUN_LOG_FIELDS, [{"timestamp": "2026-12-08T10:00:00Z", "component": "gate", "status": "ok", "rows_in": "1", "rows_out": "1", "error": "", "notes": "ok"}])
        (data_d / "manual_signals.csv").write_text("source_url,signal_date,quote,organisation,person,role,notes\n", encoding="utf-8")

        lead_row = {**sig1, "classification": "active_hiring_need", "confidence": "92", "phone": "2292412800", "score": "52", "eligibility_tier": "B", "selected": "true", "route": "phone", "angle": "A", "draft_ref": "draft-01-phone-A"}
        write_csv_rows(data_d / "leads.csv", LEADS_FIELDS, [lead_row])

        out_row_populated_h = {
            "signal_id": "s-h-1",
            "organisation": "Oak OBGYN Clinic",
            "specialty": "obgyn",
            "state": "GA",
            "signal_type": "JOB-RCM",
            "signal_date": "2026-12-07",
            "score": "52",
            "potential": "medium",
            "route": "phone",
            "angle": "A",
            "phone": "2292412800",
            "draft_ref": "draft-01-phone-A",
            "sent_at (H)": "2026-12-09T20:15:00Z",
            "channel_used (H)": "phone",
            "call_attempts (H)": "2",
            "call_outcome (H)": "interested",
            "reply_at (H)": "2026-12-09T20:30:00Z",
            "reply_class (H)": "positive",
            "meeting_booked (H)": "yes",
            "human_minutes_spent (H)": "6",
            "notes (H)": "Billing mgr asked for Thursday callback",
        }
        write_csv_rows(data_d / "outreach_log.csv", OUTREACH_LOG_FIELDS, [out_row_populated_h])
        write_csv_rows(
            out_d / "call_sheet.csv",
            [
                "organisation", "specialty", "city", "state", "timezone", "best_local_call_window_ist",
                "phone", "named_contact", "signal_job_title", "signal_type", "signal_date",
                "verbatim_signal_quote", "tier", "score", "angle", "opener_text",
            ],
            [
                {
                    "organisation": "Oak OBGYN Clinic",
                    "specialty": "obgyn",
                    "city": "Valdosta",
                    "state": "GA",
                    "timezone": "EST",
                    "best_local_call_window_ist": "20:00-22:30 IST",
                    "phone": "2292412800",
                    "signal_job_title": "Billing Specialist",
                    "signal_type": "JOB-RCM",
                    "signal_date": "2026-12-07",
                    "verbatim_signal_quote": "Hiring OB/GYN Billing Specialist",
                    "tier": "B",
                    "score": "52",
                    "angle": "A",
                    "opener_text": "Hi...",
                }
            ],
        )

        counts = import_all_csvs(pg_engine, data_dir=data_d, outreach_dir=out_d, tenant_id=tid)
        assert counts["outreach_log"] == 1
        verify = verify_csv_db_counts(pg_engine, data_dir=data_d, outreach_dir=out_d, tenant_id=tid)
        assert verify["all_match"] and verify["h_column_mismatches"] == []

        # Re-import with blank CSV (H) values must NOT wipe DB (H) columns
        out_row_blank_h = {k: v for k, v in out_row_populated_h.items() if not k.endswith("(H)")}
        write_csv_rows(data_d / "outreach_log.csv", OUTREACH_LOG_FIELDS, [out_row_blank_h])
        import_all_csvs(pg_engine, data_dir=data_d, outreach_dir=out_d, tenant_id=tid)
        with pg_engine.connect() as conn:
            db_o = conn.execute(select(outreach_log).where(outreach_log.c.tenant_id == tid, outreach_log.c.signal_id == "s-h-1")).mappings().one()
            assert db_o["call_outcome_h"] == "interested"
            assert db_o["meeting_booked_h"] == "yes"
            assert db_o["notes_h"] == "Billing mgr asked for Thursday callback"
    finally:
        _cleanup_tenant(pg_engine, tid)


def test_collect_failure_isolates_to_dead_letters_and_scrubs_secrets(pg_engine, tmp_path, monkeypatch):
    tid = f"test_{uuid4().hex[:10]}"
    from sqlalchemy.dialects.postgresql import insert as pg_insert

    with pg_engine.begin() as conn:
        conn.execute(pg_insert(tenants).values(tenant_id=tid, name=tid, status="active").on_conflict_do_nothing())

    fake_secret = "supersecret_adzuna_xyz999"
    monkeypatch.setenv("ADZUNA_APP_KEY", fake_secret)
    data_d = tmp_path / "data"
    out_d = tmp_path / "outreach"
    data_d.mkdir()
    out_d.mkdir()
    (data_d / "manual_signals.csv").write_text("source_url,signal_date,quote,organisation,person,role,notes\n", encoding="utf-8")

    def fake_runner(data_dir=None, adapters=None):
        return {
            "summaries": {
                "adzuna": {"status": "failed", "rows": 0, "error": f"HTTP 401 Invalid key {fake_secret}", "calls_made": 1},
                "jobspy": {"status": "ok", "rows": 0, "error": "", "calls_made": 5},
                "manual": {"status": "ok_empty", "rows": 0, "error": "", "calls_made": 0},
            },
            "collected_pre_dedupe": 0,
            "post_dedupe_batch": 0,
        }

    try:
        res = run_collect_signals_job(
            pg_engine,
            data_dir=data_d,
            outreach_dir=out_d,
            trigger_type="manual",
            tenant_id=tid,
            adapter_runner_fn=fake_runner,
        )
        assert res["status"] == "partial"
        assert res["failed_adapters"] == ["adzuna"]

        with pg_engine.connect() as conn:
            dls = list(conn.execute(select(dead_letters).where(dead_letters.c.tenant_id == tid)).mappings())
            assert len(dls) == 1
            assert dls[0]["source"] == "adzuna"
            assert fake_secret not in dls[0]["error_message"]
            assert "[REDACTED:ADZUNA_APP_KEY]" in dls[0]["error_message"]

            runs = {r["job_name"]: r["status"] for r in conn.execute(select(workflow_runs).where(workflow_runs.c.tenant_id == tid)).mappings()}
            assert runs["collect:adzuna"] == "failed"
            assert runs["collect:jobspy"] == "ok"
            assert runs["collect_signals"] == "partial"
    finally:
        _cleanup_tenant(pg_engine, tid)


def test_startup_catchup_runs_only_once_after_missed_slots(pg_engine):
    tid = f"test_{uuid4().hex[:10]}"
    from sqlalchemy.dialects.postgresql import insert as pg_insert

    with pg_engine.begin() as conn:
        conn.execute(pg_insert(tenants).values(tenant_id=tid, name=tid, status="active").on_conflict_do_nothing())
        # Last run was 20 hours ago (5 missed 4h collection slots!)
        old_ts = datetime.now(timezone.utc) - timedelta(hours=20)
        conn.execute(
            workflow_runs.insert().values(
                tenant_id=tid,
                job_name="collect_signals",
                stage="collect",
                trigger_type="scheduled",
                started_at=old_ts,
                finished_at=old_ts,
                status="ok",
            )
        )

    try:
        due = compute_startup_catchups(pg_engine, tenant_id=tid)
        due_names = [s.job_name for s in due]
        assert "collect_signals" in due_names
        assert due_names.count("collect_signals") == 1

        # Simulate executing the single catch-up run
        with pg_engine.begin() as conn:
            now = datetime.now(timezone.utc)
            conn.execute(
                workflow_runs.insert().values(
                    tenant_id=tid,
                    job_name="collect_signals",
                    stage="collect",
                    trigger_type="startup_catchup",
                    started_at=now,
                    finished_at=now,
                    status="ok",
                )
            )
        due_after = [s.job_name for s in compute_startup_catchups(pg_engine, tenant_id=tid)]
        assert "collect_signals" not in due_after
    finally:
        _cleanup_tenant(pg_engine, tid)


def test_daily_call_list_enforces_14d_cooldown_and_tz_sort(pg_engine):
    tid = f"test_{uuid4().hex[:10]}"
    from sqlalchemy.dialects.postgresql import insert as pg_insert

    now = datetime(2026, 12, 9, 13, 0, tzinfo=timezone.utc)  # 18:30 IST
    with pg_engine.begin() as conn:
        conn.execute(pg_insert(tenants).values(tenant_id=tid, name=tid, status="active").on_conflict_do_nothing())
        # Seed 4 leads across PST, CST, EST, plus 1 recently called (<14d) and 1 called 20d ago
        seed_leads = [
            {"tenant_id": tid, "signal_id": "l-pst", "organisation": "Pacific Spine Clinic", "specialty": "pain_management", "state": "CA", "city": "San Jose", "job_title": "Medical Biller", "phone": "4085551234", "score": "80", "score_num": 80, "eligibility_tier": "A", "suppressed": False, "last_called_at": None},
            {"tenant_id": tid, "signal_id": "l-est", "organisation": "Atlantic OBGYN PC", "specialty": "obgyn", "state": "VA", "city": "Fairfax", "job_title": "Denial Specialist", "phone": "7035552233", "score": "50", "score_num": 50, "eligibility_tier": "B", "suppressed": False, "last_called_at": None},
            {"tenant_id": tid, "signal_id": "l-recent", "organisation": "Recent Called Clinic", "specialty": "internal_medicine", "state": "IN", "city": "Carmel", "job_title": "Medical Biller", "phone": "3175559988", "score": "95", "score_num": 95, "eligibility_tier": "A", "suppressed": False, "last_called_at": now - timedelta(days=3)},
            {"tenant_id": tid, "signal_id": "l-old", "organisation": "Old Called Internal Med", "specialty": "internal_medicine", "state": "OH", "city": "Columbus", "job_title": "AR Specialist", "phone": "6145557766", "score": "60", "score_num": 60, "eligibility_tier": "A", "suppressed": False, "last_called_at": now - timedelta(days=20)},
            {"tenant_id": tid, "signal_id": "l-tierd", "organisation": "Unresolved Clinic", "specialty": "obgyn", "state": "NC", "city": "Raleigh", "job_title": "Medical Biller", "phone": "9195551122", "score": "99", "score_num": 99, "eligibility_tier": "D", "suppressed": False, "last_called_at": None},
        ]
        conn.execute(leads.insert(), seed_leads)

    try:
        res = run_build_call_list_job(pg_engine, limit=15, cooldown_days=14, trigger_type="manual", now_utc=now, tenant_id=tid)
        assert res["status"] == "ok"
        assert res["selected_count"] == 3  # l-est, l-old, l-pst (excludes l-recent <14d & l-tierd Tier D)

        with pg_engine.connect() as conn:
            rows = list(
                conn.execute(
                    select(call_sheet).where(call_sheet.c.tenant_id == tid, call_sheet.c.list_name == "next_sprint").order_by(call_sheet.c.row_order)
                ).mappings()
            )
        assert [r["signal_id"] for r in rows] == ["l-old", "l-est", "l-pst"]  # Both EST sorted by score desc (60, 50), then PST (80)
    finally:
        _cleanup_tenant(pg_engine, tid)


def test_fastapi_health_endpoint_no_secrets_and_status_truth(pg_engine, monkeypatch):
    from sqlalchemy import delete
    from sqlalchemy.dialects.postgresql import insert as pg_insert
    from src.api.app import create_app
    from src.crm.auth import hash_password
    from src.db.schema import crm_sessions, crm_users

    secret_marker = "tok_secret_value_do_not_leak"
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", secret_marker)
    email = f"hlth_{uuid4().hex[:8]}@example.com"
    with pg_engine.begin() as conn:
        uid = conn.execute(
            pg_insert(crm_users)
            .values(
                email=email,
                full_name="Health Tester",
                role="owner",
                allowed_tenants_json=["denialsdoctor"],
                password_hash=hash_password("HealthCheckPass!2026"),
                is_active=True,
            )
            .returning(crm_users.c.id)
        ).scalar_one()

    try:
        app = create_app(enable_scheduler=True, run_catchup_on_start=False, keep_wsl_alive=False)
        with TestClient(app) as client:
            assert client.get("/api/health").status_code == 401
            r_in = client.post("/api/auth/login", json={"email": email, "password": "HealthCheckPass!2026"})
            assert r_in.status_code == 200
            resp = client.get("/api/health")
            assert resp.status_code == 200
            body = resp.text
            assert secret_marker not in body
            data = resp.json()
            assert data["database"]["connected"] is True
            assert data["scheduler_running"] is True
            assert len(data["scheduled_jobs"]) == 7
            assert data["channels"]["email"]["state"] == "blocked"
            assert data["channels"]["phone"]["state"] == "on"
    finally:
        with pg_engine.begin() as conn:
            conn.execute(delete(crm_sessions).where(crm_sessions.c.user_id == uid))
            conn.execute(delete(crm_users).where(crm_users.c.id == uid))
