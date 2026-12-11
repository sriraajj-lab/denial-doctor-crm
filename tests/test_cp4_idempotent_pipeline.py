"""CP4 (Idempotency: Run 1 vs Run 2 exact row counts across every CSV)."""
from __future__ import annotations

import json
from types import SimpleNamespace

from src.adapters.runner import run_all_adapters
from src.common import BILLING_COMPANIES_FIELDS, read_csv_rows, write_csv_rows
from src.pipeline.classify import run_classifier
from src.pipeline.contacts import run_contact_finder
from src.pipeline.drafts import run_draft_generator
from src.pipeline.gate import run_gate
from src.pipeline.resolve import run_resolver
from src.pipeline.score import run_scorer
from src.pipeline.select import run_selection
from src.pipeline.verify import DnsOnlyVerifier, run_email_verifier


def _make_fake_openai_client():
    class FakeCompletions:
        def create(self, **kwargs):
            user_msg = kwargs["messages"][1]["content"]
            if "ambiguous post" in user_msg.lower():
                payload = {
                    "classification": "unclear",
                    "confidence": 55,
                    "buyer_role": "unknown",
                    "pain_summary": "Unclear payer comment",
                    "urgency_words_found": [],
                    "reason": "Too vague to classify",
                }
            else:
                payload = {
                    "classification": "active_hiring_need",
                    "confidence": 92,
                    "buyer_role": "administrator",
                    "pain_summary": "Hiring OB/GYN denial specialist for claim backlog",
                    "urgency_words_found": ["immediately"],
                    "reason": "Direct independent clinic hiring denial staff",
                }
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(payload)))],
                usage=SimpleNamespace(prompt_tokens=150, completion_tokens=60),
            )

    return SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions()))


def _fake_npi(org: str, state: str):
    return [
        {
            "number": "1234567890",
            "basic": {
                "organization_name": org,
                "authorized_official_first_name": "Laura",
                "authorized_official_last_name": "Bennett",
                "authorized_official_title_or_position": "Practice Administrator",
                "last_updated": "2026-08-15",
            },
            "taxonomies": [{"primary": True, "desc": "Obstetrics & Gynecology"}],
            "addresses": [{"address_purpose": "LOCATION", "city": "Austin", "telephone_number": "512-555-0100"}],
        }
    ], ""


def test_cp4_pipeline_run1_vs_run2_identical_csv_counts(tmp_path, monkeypatch):
    # Prepare isolated data + outreach folders
    data_dir = tmp_path / "data"
    outreach_dir = tmp_path / "outreach"
    data_dir.mkdir()
    outreach_dir.mkdir()

    # Empty manual signals + pre-seeded deterministic batch from adapters
    (data_dir / "manual_signals.csv").write_text(
        "source_url,signal_date,quote,organisation,person,role,notes\n"
        "https://www.linkedin.com/posts/unclear1,2026-12-06,Ambiguous post about billing conference today.,Valley Pain Care,Mark Lee,Coordinator,pain management\n",
        encoding="utf-8",
    )

    sample_jobs = [
        {
            "signal_id": "job-1",
            "source_type": "JOB-RCM",
            "source_external_id": "adzuna:1",
            "source_url": "https://example.com/jobs/1",
            "signal_date": "2026-12-06",
            "quote": "Immediately hiring OB/GYN Denial Management Specialist.",
            "organisation": "Magnolia Women's Care",
            "person": "",
            "role": "hiring_employer",
            "job_title": "Denial Management Specialist",
            "state": "TX",
            "city": "Austin",
            "specialty": "obgyn",
            "description_excerpt": "OB/GYN practice handling insurance denials.",
            "channel_hint": "",
            "collected_at": "2026-12-07T14:00:00Z",
            "phi_risk": "false",
        },
        {
            "signal_id": "job-bad-old",
            "source_type": "JOB-RCM",
            "source_external_id": "adzuna:2",
            "source_url": "https://example.com/jobs/old",
            "signal_date": "2026-09-01",
            "quote": "Old pain management medical biller listing.",
            "organisation": "Pine Pain Clinic",
            "person": "",
            "role": "hiring_employer",
            "job_title": "Medical Biller",
            "state": "FL",
            "city": "Tampa",
            "specialty": "pain_management",
            "description_excerpt": "Pain management clinic.",
            "channel_hint": "",
            "collected_at": "2026-12-07T14:00:00Z",
            "phi_risk": "false",
        },
        {
            "signal_id": "bill-co-1",
            "source_type": "JOB-RCM",
            "source_external_id": "adzuna:3",
            "source_url": "https://example.com/jobs/billco",
            "signal_date": "2026-12-06",
            "quote": "Billing company hiring pain management denial specialist.",
            "organisation": "Acme Medical Billing Company",
            "person": "",
            "role": "hiring_employer",
            "job_title": "Denial Specialist",
            "state": "OH",
            "city": "Columbus",
            "specialty": "pain_management",
            "description_excerpt": "Medical billing company.",
            "channel_hint": "",
            "collected_at": "2026-12-07T14:00:00Z",
            "phi_risk": "false",
        },
    ]

    monkeypatch.setattr(
        "src.adapters.runner.collect_adzuna",
        lambda cfg=None: {"adapter": "adzuna", "status": "ok", "rows": sample_jobs, "error": ""},
    )
    monkeypatch.setattr(
        "src.adapters.runner.collect_jobspy",
        lambda cfg=None: {"adapter": "jobspy", "status": "ok", "rows": [], "error": ""},
    )
    monkeypatch.setattr(
        "src.adapters.runner.collect_reddit",
        lambda cfg=None: {"adapter": "reddit", "status": "ok", "rows": [], "error": ""},
    )
    write_csv_rows(data_dir / "billing_companies.csv", BILLING_COMPANIES_FIELDS, [])

    monkeypatch.setenv("MODEL_ID", "test-model")
    monkeypatch.setenv("MODEL_PROVIDER", "test")
    monkeypatch.setenv("MODEL_MIN_DELAY_SECONDS", "0")
    fake_client = _make_fake_openai_client()
    verifier = DnsOnlyVerifier(mx_resolver_fn=lambda d: ["mx.example.com"])

    def execute_once():
        run_all_adapters(data_dir=data_dir)
        run_gate(data_dir=data_dir, verify_urls=False)
        run_classifier(data_dir=data_dir, client=fake_client)
        run_resolver(
            data_dir=data_dir,
            npi_fetcher=_fake_npi,
            website_finder=lambda o, c, s, u: ("https://magnoliaobgyn.example/", "test"),
        )
        run_contact_finder(
            data_dir=data_dir,
            fetcher=lambda u: ("Contact Laura Bennett, Office Manager at laura@magnoliaobgyn.example or 512-555-0100", ""),
        )
        run_email_verifier(data_dir=data_dir, verifier=verifier)
        run_scorer(data_dir=data_dir)
        run_selection(data_dir=data_dir, outreach_dir=outreach_dir)
        run_draft_generator(
            data_dir=data_dir,
            outreach_dir=outreach_dir,
            sender_name="Test Sender",
            postal_address="123 Main St, Austin, TX 78701",
        )

    csv_names = [
        "signals_raw.csv",
        "signals_accepted.csv",
        "signals_rejected.csv",
        "billing_companies.csv",
        "review_queue.csv",
        "leads.csv",
        "outreach_log.csv",
    ]

    execute_once()
    counts_run1 = {name: len(read_csv_rows(data_dir / name)) for name in csv_names}

    # Simulate human logging in outreach_log.csv before Run 2
    olog = read_csv_rows(data_dir / "outreach_log.csv")
    assert len(olog) == 1
    olog[0]["notes (H)"] = "Human note preserved"
    from src.common import OUTREACH_LOG_FIELDS

    write_csv_rows(data_dir / "outreach_log.csv", OUTREACH_LOG_FIELDS, olog)

    execute_once()
    counts_run2 = {name: len(read_csv_rows(data_dir / name)) for name in csv_names}

    assert counts_run1 == counts_run2
    assert counts_run1["signals_raw.csv"] == 4
    assert counts_run1["signals_accepted.csv"] == 2
    assert counts_run1["signals_rejected.csv"] == 2
    assert counts_run1["billing_companies.csv"] == 1
    assert counts_run1["review_queue.csv"] == 1
    assert counts_run1["leads.csv"] == 1
    assert counts_run1["outreach_log.csv"] == 1

    # Verify (H) column was preserved across Run 2!
    assert read_csv_rows(data_dir / "outreach_log.csv")[0]["notes (H)"] == "Human note preserved"
