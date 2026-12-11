"""CP3 (10 fixture rows: 5 good, 5 bad) and Stage 1 PHI/edge-case tests."""
from __future__ import annotations

from datetime import date
from pathlib import Path

from src.common import FIXTURES_DIR, load_search_terms, read_csv_rows, write_csv_rows, SIGNALS_RAW_FIELDS, sha256_signal_id
from src.pipeline.gate import evaluate_signal_row, run_gate


def test_cp3_ten_fixture_rows_exact_gate_classification(tmp_path):
    cfg = load_search_terms()
    fixtures = read_csv_rows(FIXTURES_DIR / "cp3_gate_fixtures.csv")
    assert len(fixtures) == 10

    raw_rows = []
    expected_map = {}
    for row in fixtures:
        sid = sha256_signal_id(row["source_type"], row["source_external_id"])
        expected_map[sid] = (row["row_id"], row["expected"], row["expected_code"])
        r = dict(row)
        r["signal_id"] = sid
        r["collected_at"] = "2026-12-07T14:00:00Z"
        raw_rows.append(r)

    write_csv_rows(tmp_path / "signals_raw.csv", SIGNALS_RAW_FIELDS, raw_rows)

    summary = run_gate(
        data_dir=tmp_path,
        cfg=cfg,
        reference_date=date(2026, 12, 7),
        verify_urls=True,
        url_checker=lambda url: (True, "http_200"),
    )

    assert summary == {"raw": 10, "accepted": 5, "rejected": 5, "billing_companies": 0}

    accepted = read_csv_rows(tmp_path / "signals_accepted.csv")
    rejected = read_csv_rows(tmp_path / "signals_rejected.csv")

    for a in accepted:
        row_id, exp_status, _ = expected_map[a["signal_id"]]
        assert exp_status == "accepted", f"Fixture {row_id} unexpectedly accepted"
        assert a["source_url"] and a["signal_date"] and a["quote"]

    for r in rejected:
        row_id, exp_status, exp_code = expected_map[r["signal_id"]]
        assert exp_status == "rejected", f"Fixture {row_id} unexpectedly rejected with {r['reject_code']}"
        assert r["reject_code"] == exp_code, f"Fixture {row_id}: expected {exp_code}, got {r['reject_code']}"


def test_gate_phi_redaction_dead_url_and_billing_company(tmp_path):
    cfg = load_search_terms()
    ref = date(2026, 12, 7)

    phi_row = {
        "signal_id": "phi-1",
        "source_type": "REDDIT-PAIN",
        "source_url": "https://www.reddit.com/r/medicalbilling/comments/xyz999/test/",
        "signal_date": "2026-12-05",
        "quote": "Patient Name: John Doe claim #987654 denied for OB/GYN consult.",
        "person": "biller1",
        "description_excerpt": "Member ID: ABC123456 denied",
    }
    ok, code, _, cleaned = evaluate_signal_row(phi_row, cfg, ref_date=ref, verify_urls=False)
    assert not ok
    assert code == "phi_risk"
    assert cleaned["quote"] == ""
    assert cleaned["description_excerpt"] == ""
    assert cleaned["source_url"] == phi_row["source_url"]

    billing_row = {
        "signal_id": "bill-1",
        "source_type": "JOB-RCM",
        "source_url": "https://example.com/billco",
        "signal_date": "2026-12-05",
        "quote": "Hiring denial specialist for OB/GYN client portfolio at our billing company.",
        "organisation": "MedCare Billing Services LLC",
        "job_title": "Denial Specialist",
        "description_excerpt": "Outsourced medical billing company serving OB/GYN clinics.",
    }
    write_csv_rows(tmp_path / "signals_raw.csv", SIGNALS_RAW_FIELDS, [billing_row])
    res = run_gate(data_dir=tmp_path, cfg=cfg, reference_date=ref, verify_urls=False)
    assert res["accepted"] == 0
    assert res["billing_companies"] == 1
    assert read_csv_rows(tmp_path / "signals_rejected.csv")[0]["reject_code"] == "billing_company"
    assert len(read_csv_rows(tmp_path / "billing_companies.csv")) == 1
