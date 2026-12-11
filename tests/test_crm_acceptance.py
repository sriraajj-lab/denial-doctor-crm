"""Full 7-suite Acceptance Tests for Manual-First Multi-Subdomain AI Sales CRM."""
from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from src.common import load_env
from src.crm.auth import hash_password
from src.db.schema import (
    DEFAULT_TENANT_ID,
    DHARMA_TENANT_ID,
    approval_requests,
    create_schema,
    crm_sessions,
    crm_users,
    daily_reports,
    document_claims,
    lead_events,
    leads,
    login_attempts,
    manual_call_logs,
    manual_email_logs,
    manual_social_logs,
    opportunities,
    outreach_tasks,
    profile_documents,
    quality_flags,
    tool_registry,
    workflow_runs,
)
from src.jobs.pipeline_jobs import run_collect_signals_job


@pytest.fixture(scope="module")
def pg_engine():
    load_env()
    if not (os.getenv("DATABASE_URL") or "").strip():
        pytest.skip("DATABASE_URL not configured")
    from src.db.session import create_db_engine

    eng = create_db_engine()
    create_schema(eng)
    return eng


def test_crm_full_7_acceptance_suites(pg_engine, tmp_path, monkeypatch):
    from src.api.app import create_app

    secret_val = "crm_ultra_secret_value_999"
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", secret_val)
    monkeypatch.setenv("MODEL_API_KEY", secret_val)

    owner_email = f"crm_owner_{uuid4().hex[:8]}@example.com"
    emp_email = f"crm_emp_{uuid4().hex[:8]}@example.com"
    strong_pw = "ManualCRM!Owner2026#"
    created_sids: list[str] = []

    with pg_engine.begin() as conn:
        owner_id = conn.execute(
            pg_insert(crm_users)
            .values(
                email=owner_email,
                full_name="CRM Owner",
                role="owner",
                allowed_tenants_json=[DEFAULT_TENANT_ID, DHARMA_TENANT_ID],
                password_hash=hash_password(strong_pw),
                is_active=True,
            )
            .returning(crm_users.c.id)
        ).scalar_one()
        emp_id = conn.execute(
            pg_insert(crm_users)
            .values(
                email=emp_email,
                full_name="Dharma Employee",
                role="employee",
                allowed_tenants_json=[DHARMA_TENANT_ID],
                password_hash=hash_password(strong_pw),
                is_active=True,
            )
            .returning(crm_users.c.id)
        ).scalar_one()

    app = create_app(
        enable_scheduler=False,
        run_catchup_on_start=False,
        keep_wsl_alive=False,
        sync_csv=False,
        strict_host_routing=True,
        data_dir=tmp_path,
    )

    test_marker = uuid4().hex[:8]
    dd_lead_name = f"DenialsDoc Isolated Clinic {test_marker}"
    dh_lead_name = f"Dharma Isolated Enterprise {test_marker}"

    try:
        with TestClient(app) as client, TestClient(app) as dh_client:
            dd_headers = {"Host": "crm.denialsdoctor.com"}
            dh_headers = {"Host": "crm.dharmasolutions.com"}

            # ------------------------------------------------------------------
            # SUITE 6 & 7: Subdomain Routing, Unknown Hosts, Spoof Prevention & Auth
            # ------------------------------------------------------------------
            assert client.get("/api/today", headers={"Host": "evil.example.com"}).status_code == 403
            assert client.get("/api/today", headers={"Host": "denialsdoctor.com"}).status_code == 403
            assert dh_client.get("/api/today", headers={**dh_headers}, params={"tenant_id": "denialsdoctor"}).status_code == 403
            assert client.get("/api/leads", headers={**dd_headers}, params={"profile": "dharmasolutions"}).status_code == 403
            assert client.get("/api/leads", headers={**dd_headers, "X-Tenant-Id": "dharmasolutions"}).status_code == 403

            # Unauthenticated access blocked before login
            assert client.get("/api/today", headers=dd_headers).status_code == 401
            assert dh_client.get("/api/leads", headers=dh_headers).status_code == 401

            # Dharma employee cannot log into DenialsDoctor host (403)
            r_wrong_host_login = client.post(
                "/api/auth/login",
                headers=dd_headers,
                json={"email": emp_email, "password": strong_pw},
            )
            assert r_wrong_host_login.status_code == 403

            # Log in as owner on DenialsDoctor host & verify CSRF protection on POST
            r_dd_in = client.post("/api/auth/login", headers=dd_headers, json={"email": owner_email, "password": strong_pw})
            assert r_dd_in.status_code == 200
            dd_csrf = r_dd_in.json()["csrf_token"]
            assert r_dd_in.json()["profile"]["tenant_id"] == DEFAULT_TENANT_ID

            # Missing CSRF on mutation must be blocked 403
            assert client.post("/api/workspace/tasks", headers=dd_headers, json={"signal_id": "x"}).status_code == 403

            # Weak password rejection & manual-only hard guardrail
            r_weak_u = client.post(
                "/api/users",
                headers={**dd_headers, "X-CSRF-Token": dd_csrf},
                json={"email": f"weak_{test_marker}@example.com", "full_name": "Weak", "password": "short"},
            )
            assert r_weak_u.status_code == 400
            r_auto = client.post("/api/automation/send", headers={**dd_headers, "X-CSRF-Token": dd_csrf})
            assert r_auto.status_code == 403 and "no_automatic_outreach" in r_auto.text

            # Dharma host must show Needs business information banner & skip lead collection
            r_dh_me = dh_client.get("/api/auth/me", headers=dh_headers)
            assert r_dh_me.status_code == 200
            assert "Dharma Solutions needs business information before lead generation can begin." in r_dh_me.json()["profile"]["needs_business_info_message"]
            dh_in = dh_client.post("/api/auth/login", headers=dh_headers, json={"email": owner_email, "password": strong_pw})
            assert dh_in.status_code == 200
            dh_csrf = dh_in.json()["csrf_token"]

            skip_res = run_collect_signals_job(pg_engine, data_dir=tmp_path, outreach_dir=tmp_path, tenant_id=DHARMA_TENANT_ID)
            assert skip_res["status"] == "skipped" and skip_res["reason"] == "needs_business_info"

            # ------------------------------------------------------------------
            # SUITE 1: Strict Profile Separation (DenialsDoctor vs Dharma Solutions)
            # ------------------------------------------------------------------
            r_dd_lead = client.post(
                "/api/leads",
                headers={**dd_headers, "X-CSRF-Token": dd_csrf},
                json={
                    "organisation": dd_lead_name,
                    "website": "https://ddclinic.example.com",
                    "location": "Austin, TX",
                    "specialty": "pain_management",
                    "source": "Indeed",
                    "source_url": "https://indeed.com/job/dd1",
                    "quote": "Hiring Billing Specialist for insurance denials backlog.",
                    "why_matches_icp": "Independent TX pain clinic hiring billing staff",
                    "phone": "5125550199",
                    "contact_name": "Pat Smith",
                },
            )
            assert r_dd_lead.status_code == 200
            dd_sid = r_dd_lead.json()["signal_id"]
            created_sids.append(dd_sid)

            r_dh_lead = dh_client.post(
                "/api/leads",
                headers={**dh_headers, "X-CSRF-Token": dh_csrf},
                json={
                    "organisation": dh_lead_name,
                    "website": "https://dharmatarget.example.com",
                    "location": "Chicago, IL",
                    "specialty": "b2b_services",
                    "source": "Manual LinkedIn",
                    "source_url": "https://linkedin.com/in/dharmalead",
                    "quote": "Expanding finance operations and ERP workflow.",
                    "why_matches_icp": "Mid-market ops prospect",
                    "phone": "3125550188",
                    "contact_name": "Alex Rao",
                },
            )
            assert r_dh_lead.status_code == 200
            dh_sid = r_dh_lead.json()["signal_id"]
            created_sids.append(dh_sid)

            # Confirm zero cross-contamination between subdomains
            dd_leads_list = client.get("/api/leads", headers=dd_headers, params={"q": test_marker}).json()["items"]
            dh_leads_list = dh_client.get("/api/leads", headers=dh_headers, params={"q": test_marker}).json()["items"]
            assert [x["signal_id"] for x in dd_leads_list] == [dd_sid]
            assert [x["signal_id"] for x in dh_leads_list] == [dh_sid]
            assert dh_client.get(f"/api/leads/{dd_sid}", headers=dh_headers).status_code == 404
            assert client.get(f"/api/leads/{dh_sid}", headers=dd_headers).status_code == 404

            # Lead missing evidence stays "needs_research" and blocks outreach task assignment
            r_no_ev = dh_client.post(
                "/api/leads",
                headers={**dh_headers, "X-CSRF-Token": dh_csrf},
                json={"organisation": f"Unverified Co {test_marker}", "source": "", "quote": ""},
            )
            assert r_no_ev.status_code == 200
            no_ev_sid = r_no_ev.json()["signal_id"]
            created_sids.append(no_ev_sid)
            assert r_no_ev.json()["enrichment_status"] == "needs_research"
            r_bad_assign = dh_client.post(
                "/api/workspace/tasks",
                headers={**dh_headers, "X-CSRF-Token": dh_csrf},
                json={"signal_id": no_ev_sid, "task_type": "email", "suggested_action": "Send first email"},
            )
            assert r_bad_assign.status_code == 400

            # ------------------------------------------------------------------
            # SUITE 2: Manual Activity Logging -> Auto-Opportunity -> Daily Report
            # ------------------------------------------------------------------
            r_em1 = client.post(
                "/api/workspace/log-email",
                headers={**dd_headers, "X-CSRF-Token": dd_csrf},
                json={
                    "signal_id": dd_sid,
                    "contact_name": "Pat Smith",
                    "contact_email": "pat@ddclinic.example.com",
                    "email_type": "first_email",
                    "subject": "Denial backlog help",
                    "message_or_template": "Sent manually from outreach inbox",
                    "outcome": "sent",
                    "next_step": "Follow up in 3 days",
                },
            )
            assert r_em1.status_code == 200 and r_em1.json()["opportunity_created"] is False

            r_call1 = client.post(
                "/api/workspace/log-call",
                headers={**dd_headers, "X-CSRF-Token": dd_csrf},
                json={
                    "signal_id": dd_sid,
                    "number_called": "5125550199",
                    "outcome": "connected",
                    "contact_name": "Pat Smith",
                    "contact_role": "Office Manager",
                    "notes": "Confirmed denial queue open; requested email follow-up",
                },
            )
            assert r_call1.status_code == 200

            r_soc1 = client.post(
                "/api/workspace/log-social",
                headers={**dd_headers, "X-CSRF-Token": dd_csrf},
                json={
                    "signal_id": dd_sid,
                    "platform": "LinkedIn",
                    "profile_url": "https://www.linkedin.com/in/patsmith",
                    "action": "sent_connection_request",
                    "message_or_template": "Intro connection note",
                    "outcome": "no_response",
                    "next_step": "Wait 4 days",
                },
            )
            assert r_soc1.status_code == 200

            # Positive email reply automatically creates an Opportunity
            r_em_pos = client.post(
                "/api/workspace/log-email",
                headers={**dd_headers, "X-CSRF-Token": dd_csrf},
                json={
                    "signal_id": dd_sid,
                    "contact_name": "Pat Smith",
                    "contact_email": "pat@ddclinic.example.com",
                    "email_type": "reply",
                    "subject": "Re: Denial backlog help",
                    "outcome": "replied",
                    "reply_text": "Yes, please send pricing and let's schedule a call.",
                    "sentiment": "positive",
                    "next_step": "Owner call tomorrow at 10 AM CT",
                },
            )
            assert r_em_pos.status_code == 200 and r_em_pos.json()["opportunity_created"] is True

            r_opps = client.get("/api/opportunities", headers=dd_headers).json()["items"]
            assert any(o["signal_id"] == dd_sid for o in r_opps)
            assert not any(o["signal_id"] == dd_sid for o in dh_client.get("/api/opportunities", headers=dh_headers).json()["items"])

            # ------------------------------------------------------------------
            # SUITE 3: Employee Quality Checks (Blockers + Flags)
            # ------------------------------------------------------------------
            t_res = dh_client.post(
                "/api/workspace/tasks",
                headers={**dh_headers, "X-CSRF-Token": dh_csrf},
                json={"signal_id": dh_sid, "task_type": "call", "suggested_action": "Call Alex Rao"},
            )
            assert t_res.status_code == 200
            task_id = t_res.json()["task"]["id"]

            # Closing task without outcome must block (400) + create quality flag
            assert dh_client.post(
                f"/api/workspace/tasks/{task_id}/complete",
                headers={**dh_headers, "X-CSRF-Token": dh_csrf},
                json={"outcome": ""},
            ).status_code == 400

            # Logging positive reply without next step must block (400)
            assert dh_client.post(
                "/api/workspace/log-email",
                headers={**dh_headers, "X-CSRF-Token": dh_csrf},
                json={
                    "signal_id": dh_sid,
                    "contact_email": "alex@dharmatarget.example.com",
                    "subject": "Positive reply",
                    "outcome": "replied",
                    "sentiment": "positive",
                    "reply_text": "Interested",
                    "next_step": "",
                },
            ).status_code == 400

            # Disqualifying lead without reason must block (400)
            assert dh_client.post(
                f"/api/leads/{dh_sid}/action",
                headers={**dh_headers, "X-CSRF-Token": dh_csrf},
                json={"action": "exclude", "reason": ""},
            ).status_code == 400

            dh_flags = dh_client.get("/api/quality/flags", headers=dh_headers).json()["items"]
            flag_codes = {f["flag_code"] for f in dh_flags}
            assert {"task_closed_without_outcome", "missing_next_step", "lead_disqualified_without_reason"} <= flag_codes

            # ------------------------------------------------------------------
            # SUITE 4: Daily Reports (Profile 1, Profile 2, Combined Owner) + CSV/PDF
            # ------------------------------------------------------------------
            dd_rep = client.get("/api/reports/daily", headers=dd_headers).json()
            dh_rep = dh_client.get("/api/reports/daily", headers=dh_headers).json()
            comb_rep = client.get("/api/reports/owner-combined", headers=dd_headers).json()

            assert dd_rep["metrics"]["emails_manually_sent"] >= 2
            assert dd_rep["metrics"]["email_replies"] >= 1
            assert dd_rep["metrics"]["positive_email_replies"] >= 1
            assert dd_rep["metrics"]["calls_attempted"] >= 1
            assert dd_rep["metrics"]["social_touches"] >= 1
            assert dd_rep["metrics"]["opportunities_created"] >= 1
            assert comb_rep["metrics"]["verified_leads_added"] == (
                dd_rep["metrics"]["verified_leads_added"] + dh_rep["metrics"]["verified_leads_added"]
            )
            assert comb_rep["metrics"]["opportunities_created"] == (
                dd_rep["metrics"]["opportunities_created"] + dh_rep["metrics"]["opportunities_created"]
            )

            # CSV & PDF exports + zero secret leaks
            r_csv = client.get("/api/reports/daily/export.csv", headers=dd_headers)
            assert r_csv.status_code == 200 and "text/csv" in r_csv.headers["content-type"]
            r_pdf = client.get("/api/reports/daily/export.pdf", headers=dd_headers)
            assert r_pdf.status_code == 200 and r_pdf.content.startswith(b"%PDF")
            assert secret_val not in r_csv.text

            # Dharma employee cannot view Combined Owner Report (403)
            dh_client.post("/api/auth/logout", headers={**dh_headers, "X-CSRF-Token": dh_csrf})
            emp_in = dh_client.post("/api/auth/login", headers=dh_headers, json={"email": emp_email, "password": strong_pw}).json()
            assert dh_client.get("/api/reports/owner-combined", headers=dh_headers).status_code == 403

            # ------------------------------------------------------------------
            # SUITE 5: Isolated Document Uploads & Traceable Claims
            # ------------------------------------------------------------------
            r_up_dh = dh_client.post(
                "/api/documents/upload",
                headers={**dh_headers, "X-CSRF-Token": emp_in["csrf_token"]},
                files={"file": ("dharma_notes.txt", b"Our target customer is regional manufacturing.\nExclude solo freelancers.", "text/plain")},
                data={"doc_category": "website_notes", "notes": "Dharma ICP notes"},
            )
            assert r_up_dh.status_code == 200
            dh_doc = r_up_dh.json()["document"]
            assert dh_doc["claims"] and Path(dh_doc["stored_path"]).parent == (tmp_path / "profiles" / "dharmasolutions" / "documents")

            # Dharma employee triggers research candidate scan cleanly (no spend/install)
            r_res = dh_client.post(
                "/api/research/discover",
                headers={**dh_headers, "X-CSRF-Token": emp_in["csrf_token"]},
                json={"query": "company enrichment", "category": "lead_enrichment_tools", "allow_live_github": False},
            )
            assert r_res.status_code == 200 and r_res.json()["new_candidates"] >= 1

            # DenialsDoctor does NOT see Dharma's uploaded doc
            dd_docs = client.get("/api/documents", headers=dd_headers).json()["items"]
            assert not any(d["filename"] == "dharma_notes.txt" for d in dd_docs)
    finally:
        with pg_engine.begin() as conn:
            for sid in created_sids:
                conn.execute(delete(manual_email_logs).where(manual_email_logs.c.signal_id == sid))
                conn.execute(delete(manual_call_logs).where(manual_call_logs.c.signal_id == sid))
                conn.execute(delete(manual_social_logs).where(manual_social_logs.c.signal_id == sid))
                conn.execute(delete(opportunities).where(opportunities.c.signal_id == sid))
                conn.execute(delete(outreach_tasks).where(outreach_tasks.c.signal_id == sid))
                conn.execute(delete(lead_events).where(lead_events.c.signal_id == sid))
                conn.execute(delete(leads).where(leads.c.signal_id == sid))
            if created_sids:
                conn.execute(delete(quality_flags).where(quality_flags.c.entity_id.in_(created_sids)))
            conn.execute(delete(quality_flags).where(quality_flags.c.employee_name.in_(["CRM Owner", "Dharma Staff"])))
            conn.execute(delete(document_claims).where(document_claims.c.tenant_id == DEFAULT_TENANT_ID))
            conn.execute(delete(profile_documents).where(profile_documents.c.tenant_id == DEFAULT_TENANT_ID))
            conn.execute(delete(quality_flags).where(quality_flags.c.tenant_id == DHARMA_TENANT_ID))
            conn.execute(delete(document_claims).where(document_claims.c.tenant_id == DHARMA_TENANT_ID))
            conn.execute(delete(profile_documents).where(profile_documents.c.tenant_id == DHARMA_TENANT_ID))
            conn.execute(delete(tool_registry).where(tool_registry.c.tenant_id == DHARMA_TENANT_ID))
            conn.execute(delete(daily_reports).where(daily_reports.c.tenant_id == DHARMA_TENANT_ID))
            conn.execute(delete(daily_reports).where(daily_reports.c.tenant_id == DEFAULT_TENANT_ID, daily_reports.c.report_date == datetime.now(timezone.utc).strftime("%Y-%m-%d")))
            conn.execute(delete(workflow_runs).where(workflow_runs.c.tenant_id == DHARMA_TENANT_ID))
            conn.execute(delete(crm_sessions).where(crm_sessions.c.user_id.in_([owner_id, emp_id])))
            conn.execute(delete(crm_users).where(crm_users.c.id.in_([owner_id, emp_id])))
            conn.execute(delete(login_attempts))
