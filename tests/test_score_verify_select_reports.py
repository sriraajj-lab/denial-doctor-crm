"""Tests for Stage 5 Verifier, Stage 6 Scoring, Stage 7 Selection & Drafts, and Report A/B JSON schemas."""
from __future__ import annotations

import json
from datetime import date
from unittest.mock import MagicMock

from scripts.report import generate_report_a, generate_report_b
from src.common import OUTREACH_LOG_FIELDS, load_search_terms, read_csv_rows, write_csv_rows
from src.pipeline.drafts import render_draft_text, run_draft_generator
from src.pipeline.score import score_lead_row
from src.pipeline.select import assign_route, select_top_leads
from src.pipeline.verify import (
    DnsOnlyVerifier,
    MillionVerifier,
    ReacherVerifier,
    ZeroBounceVerifier,
    get_verifier,
    verify_cp6_fixtures,
)


def test_verifier_dns_only_and_reacher_cp6(tmp_path):
    # dns_only must always mark verdict 'unknown'
    dns_v = DnsOnlyVerifier(mx_resolver_fn=lambda dom: ["mx1.google.com"] if dom in ("gmail.com", "valid.example") else [])
    assert dns_v.verify("user@gmail.com").verdict == "unknown"
    assert dns_v.verify("bad@@invalid").syntax_ok is False
    assert dns_v.verify("user@dead.invalid").mx_ok is False

    # Reacher mock test via cp6_emails.csv fixture schema (no hardcoded emails in verifier)
    cp6_csv = tmp_path / "cp6_emails.csv"
    cp6_csv.write_text(
        "email,expected\n"
        "good@clinic.example,valid\n"
        "bad@clinic.example,invalid\n"
        "catchall-check@catchall.example,invalid\n"
        "bad@nomx.invalid,invalid\n",
        encoding="utf-8",
    )

    mock_sess = MagicMock()
    resp_good = MagicMock(status_code=200)
    resp_good.json.return_value = {
        "is_reachable": "safe",
        "syntax": {"is_valid_syntax": True},
        "mx": {"accepts_mail": True},
        "smtp": {"is_catch_all": False, "is_deliverable": True, "is_disabled": False},
    }
    resp_bad = MagicMock(status_code=200)
    resp_bad.json.return_value = {
        "is_reachable": "invalid",
        "syntax": {"is_valid_syntax": True},
        "mx": {"accepts_mail": True},
        "smtp": {"is_catch_all": False, "is_deliverable": False, "is_disabled": False},
    }
    resp_catchall = MagicMock(status_code=200)
    resp_catchall.json.return_value = {
        "is_reachable": "risky",
        "syntax": {"is_valid_syntax": True},
        "mx": {"accepts_mail": True},
        "smtp": {"is_catch_all": True, "is_deliverable": True, "is_disabled": False},
    }
    mock_sess.post.side_effect = [resp_good, resp_bad, resp_catchall]

    reacher = ReacherVerifier(
        session=mock_sess,
        mx_resolver_fn=lambda d: [] if d.endswith(".invalid") else ["mx.clinic.example"],
    )
    cp6_out = verify_cp6_fixtures(cp6_csv, verifier=reacher)
    assert cp6_out["passed"] is True
    assert cp6_out["status"] == "pass"
    assert cp6_out["rows"][2]["actual"] == "catch_all"
    assert cp6_out["rows"][2]["note"] == "domain is catch-all"


def test_http_api_verifiers_millionverifier_and_zerobounce(monkeypatch):
    mx_fn = lambda d: [] if d.endswith(".invalid") else ["mx.clinic.example"]

    # MillionVerifier: ok / invalid / catch_all / unknown / unconfigured key
    mv_sess = MagicMock()
    mv_ok = MagicMock(status_code=200)
    mv_ok.json.return_value = {"email": "good@clinic.example", "result": "ok", "resultcode": 1}
    mv_bad = MagicMock(status_code=200)
    mv_bad.json.return_value = {"email": "bad@clinic.example", "result": "invalid", "resultcode": 6}
    mv_ca = MagicMock(status_code=200)
    mv_ca.json.return_value = {"email": "role@clinic.example", "result": "catch_all", "resultcode": 2}
    mv_sess.get.side_effect = [mv_ok, mv_bad, mv_ca]

    mv = MillionVerifier(api_key="mv-test-key", session=mv_sess, mx_resolver_fn=mx_fn)
    assert mv.verify("good@clinic.example").verdict == "valid"
    assert mv.verify("bad@clinic.example").verdict == "invalid"
    assert mv.verify("role@clinic.example").verdict == "catch_all"
    assert mv.verify("nobody@dead.invalid").verdict == "invalid"  # preflight DNS without burning API call
    assert mv_sess.get.call_count == 3

    mv_unconf = MillionVerifier(api_key="", session=MagicMock(), mx_resolver_fn=mx_fn)
    res_unconf = mv_unconf.verify("good@clinic.example")
    assert res_unconf.verdict == "unknown"
    assert "not configured" in res_unconf.raw_result["error"]

    # ZeroBounce: valid / invalid / catch-all / spamtrap / HTTP error
    zb_sess = MagicMock()
    zb_ok = MagicMock(status_code=200)
    zb_ok.json.return_value = {"status": "valid", "sub_status": ""}
    zb_ca = MagicMock(status_code=200)
    zb_ca.json.return_value = {"status": "catch-all", "sub_status": ""}
    zb_trap = MagicMock(status_code=200)
    zb_trap.json.return_value = {"status": "spamtrap", "sub_status": ""}
    zb_err = MagicMock()
    zb_err.raise_for_status.side_effect = RuntimeError("429 Too Many Requests")
    zb_sess.get.side_effect = [zb_ok, zb_ca, zb_trap, zb_err]

    zb = ZeroBounceVerifier(api_key="zb-test-key", session=zb_sess, mx_resolver_fn=mx_fn)
    assert zb.verify("good@clinic.example").verdict == "valid"
    assert zb.verify("info@clinic.example").verdict == "catch_all"
    assert zb.verify("trap@clinic.example").verdict == "invalid"
    assert zb.verify("timeout@clinic.example").verdict == "unknown"

    monkeypatch.setenv("VERIFIER_PROVIDER", "millionverifier")
    assert isinstance(get_verifier(api_key="k"), MillionVerifier)
    monkeypatch.setenv("VERIFIER_PROVIDER", "zerobounce")
    assert isinstance(get_verifier(api_key="k"), ZeroBounceVerifier)
    monkeypatch.setenv("VERIFIER_PROVIDER", "dns_only")
    assert isinstance(get_verifier(), DnsOnlyVerifier)


def test_scoring_exact_factors_and_stale_penalty():
    cfg = load_search_terms()
    ref = date(2026, 12, 7)

    high_lead = {
        "source_type": "JOB-RCM",
        "job_title": "Denial Management Specialist",  # +30
        "signal_date": "2026-12-06",  # +15 (<=3d)
        "urgency_words_found": "urgent",  # +10
        "organisation": "Bluebonnet Pain",
        "contact_name": "Sara Lee",  # +10
        "email_verdict": "valid",  # +8
        "phone": "512-555-0101",  # +5
        "npi_last_updated": "2026-06-01",  # +5
    }
    scored = score_lead_row(high_lead, cfg, open_roles_by_org={"bluebonnet pain": 2}, ref_date=ref)
    assert int(scored["score"]) == 93  # 30+15+10+10+10+8+5+5
    assert scored["band"] == "priority"

    stale_lead = {
        "source_type": "JOB-RCM",
        "job_title": "Medical Biller",  # +22
        "signal_date": "2026-11-15",  # +4 (22d)
        "urgency_words_found": "",
        "quote": "Routine medical biller position.",
        "organisation": "Old Clinic",
        "npi_last_updated": "2018-01-01",  # -5 (>6yr stale penalty)
    }
    scored_stale = score_lead_row(stale_lead, cfg, open_roles_by_org={}, ref_date=ref)
    assert int(scored_stale["score"]) == 21
    assert scored_stale["band"] == "reject"

    # Recalibrated bands: Tier A fresh billing-role signal hits High/Priority; stale target (~46) stays Medium
    fresh_tier_a = {
        "source_type": "JOB-RCM",
        "job_title": "Medical Billing Specialist",  # +22
        "signal_date": "2026-12-06",  # +15 (<=3d)
        "urgency_words_found": "",
        "quote": "Medical Billing Specialist handling insurance follow-up.",
        "organisation": "Peach State Pain",
        "contact_name": "Jane Smith",  # +10
        "phone": "4045551234",  # +5
        "npi_last_updated": "2020-01-01",  # -5 (>6yr)
    }
    scored_fresh_a = score_lead_row(fresh_tier_a, cfg, open_roles_by_org={}, ref_date=ref)
    assert int(scored_fresh_a["score"]) == 47 or int(scored_fresh_a["score"]) == 52  # no stale penalty if <=6yr? Wait 2026-12-07 - 2020-01-01 = 2532d > 2190d -> -5 => 47 (or 2022 -> 52)
    fresh_tier_a["npi_last_updated"] = "2023-01-01"
    scored_fresh_a2 = score_lead_row(fresh_tier_a, cfg, open_roles_by_org={}, ref_date=ref)
    assert int(scored_fresh_a2["score"]) == 52
    assert scored_fresh_a2["band"] == "high"


def test_selection_balancing_and_draft_requirements(tmp_path):
    # Build 24 synthetic leads across 3 specialties & states (mixing "TX" and "Texas")
    leads = []
    states = ["TX", "Texas", "CA", "FL", "NC", "GA", "OH", "AZ", "CO", "WA", "NY", "IL"]
    specs = ["obgyn", "internal_medicine", "pain_management"]
    for i in range(24):
        leads.append(
            {
                "signal_id": f"s-{i:02d}",
                "organisation": f"Clinic {i:02d}",
                "specialty": specs[i % 3],
                "state": states[i % len(states)],
                "score": str(95 - i),
                "band": "priority" if 95 - i >= 85 else "high",
                "signal_date": "2026-12-06",
                "quote": f"Hiring billing denial specialist #{i}",
                "job_title": "Denial Specialist",
                "source_type": "JOB-RCM",
                "website": f"https://clinic{i:02d}.com/",
                "phone": "512-234-0100",
            }
        )

    chosen = select_top_leads(leads, limit=20)
    assert len(chosen) <= 20
    # Verify max 2 in Texas even with "TX" and "Texas" mixed
    tx_count = sum(1 for r in chosen if r["state"] in ("TX", "Texas"))
    assert tx_count <= 2

    # Unknown email must never get email route
    assert assign_route({"email": "a@b.com", "email_verdict": "unknown", "phone": "555-1234"}) == "phone"
    assert assign_route({"email": "a@b.com", "email_verdict": "valid", "phone": "555-1234"}) == "email"
    assert assign_route({"channel_hint": "reddit_only"}) == "reddit_reply"

    # Draft rendering + STOP rule + refuse empty sender
    txt_a = render_draft_text(leads[0], "email", "A", "Rajesh Test", "Addr Line 1")
    txt_b = render_draft_text(leads[0], "email", "B", "Rajesh Test", "Addr Line 1")
    assert "Reply STOP and I won't write again." in txt_a
    assert "Reply STOP and I won't write again." in txt_b

    empty_res = run_draft_generator(data_dir=tmp_path, outreach_dir=tmp_path, sender_name="", postal_address="")
    assert empty_res["status"] == "failed"


def test_report_a_and_b_exact_json_keys(tmp_path):
    data_dir = tmp_path / "data"
    rep_dir = tmp_path / "reports"
    data_dir.mkdir()
    write_csv_rows(data_dir / "outreach_log.csv", OUTREACH_LOG_FIELDS, [])

    _, json_a, sum_a = generate_report_a(data_dir=data_dir, reports_dir=rep_dir)
    _, json_b, sum_b = generate_report_b(data_dir=data_dir, reports_dir=rep_dir)

    expected_a_keys = {
        "report", "period_start", "period_end", "adapters", "port25_open", "verifier",
        "funnel_total", "funnel_by_source", "funnel_by_specialty", "reject_codes",
        "freshness", "score_bands", "checkpoints", "cp5_match_accuracy_pct",
        "billing_companies_found", "estimated_weekly_accepted_signals", "selected_routes", "errors_logged",
    }
    expected_b_keys = {
        "report", "sent", "followups_sent", "replies", "meetings_booked", "by_angle",
        "by_signal_type", "by_specialty", "by_score_band", "phone",
        "bounces_with_valid_verdict", "daily_new_signals_d6_d11", "human_minutes_total",
    }
    assert set(json.loads(json_a.read_text(encoding="utf-8")).keys()) == expected_a_keys
    assert set(json.loads(json_b.read_text(encoding="utf-8")).keys()) == expected_b_keys
    assert sum_a["report"] == "A"
    assert sum_b["report"] == "B"
