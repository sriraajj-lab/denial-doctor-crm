"""CP1 (environment) and CP2 (adapters & isolation) tests."""
from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pandas as pd

from src.adapters.adzuna import collect_adzuna
from src.adapters.jobspy_adapter import collect_jobspy
from src.adapters.manual import collect_manual
from src.adapters.reddit import collect_reddit
from src.adapters.runner import deduplicate_job_rows, run_all_adapters
from src.common import PHASE0_ROOT, load_env, load_search_terms, read_csv_rows


def test_cp1_env_example_and_gitignore_clean():
    gitignore = (PHASE0_ROOT / ".gitignore").read_text(encoding="utf-8")
    assert ".env" in gitignore

    env_ex = (PHASE0_ROOT / ".env.example").read_text(encoding="utf-8")
    for required_var in (
        "ADZUNA_APP_ID=",
        "ADZUNA_APP_KEY=",
        "MODEL_API_KEY=",
        "MODEL_BASE_URL=",
        "DEEPSEEK_API_KEY=",
        "REDDIT_CLIENT_ID=",
        "JINA_API_KEY=",
        "VERIFIER_PROVIDER=",
        "SENDER_NAME=",
        "MODEL_ID=deepseek-chat",
        "ADZUNA_MAX_PAGES=1",
        "ADZUNA_MAX_CALLS_PER_RUN=13",
        "POSTAL_ADDRESS=",
        "MODEL_DAILY_SPEND_CAP_USD=",
        "MODEL_MAX_CALLS_PER_RUN=",
    ):
        assert required_var in env_ex

    assert "SENDER_ADDRESS" not in env_ex
    assert "api.deepseek.com" not in (PHASE0_ROOT / "src" / "pipeline" / "classify.py").read_text(encoding="utf-8")

    # Verify zero leaked master credentials in .env.example
    assert "50625c86a4368505df7d033ac50be86a" not in env_ex
    assert "sk-46e1c355" not in env_ex
    assert "jina_8155" not in env_ex

    cfg = load_search_terms()
    assert len(cfg["role_terms"]) == 13
    assert len(cfg["specialty_terms"]) == 8


def test_cp1_dotenv_loading(tmp_path, monkeypatch):
    monkeypatch.delenv("SENDER_NAME", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text("SENDER_NAME=Test Sender\nVERIFIER_PROVIDER=dns_only\n", encoding="utf-8")
    loaded = load_env(env_file, override=True)
    assert loaded == env_file
    import os

    assert os.getenv("SENDER_NAME") == "Test Sender"


def test_cp2_adzuna_batched_query_and_429_stop(tmp_path, monkeypatch):
    monkeypatch.setenv("ADZUNA_APP_ID", "test_id")
    monkeypatch.setenv("ADZUNA_APP_KEY", "test_key")
    monkeypatch.setenv("HTTP_MIN_DELAY_SECONDS", "0")
    from src.common import RATE_LIMITER

    RATE_LIMITER.min_delay = 0.0

    mock_session = MagicMock()
    ok_resp = MagicMock(status_code=200)
    ok_resp.json.return_value = {
        "results": [
            {
                "id": "101",
                "title": "Denial Specialist",
                "company": {"display_name": "Sunbelt OB/GYN Care"},
                "description": "Manage OB/GYN insurance denials and AR follow-up.",
                "created": "2026-12-05T10:00:00Z",
                "redirect_url": "https://www.adzuna.com/land/ad/101",
                "location": {"area": ["US", "Florida", "Hillsborough", "Tampa"], "display_name": "Tampa, FL"},
            }
        ]
    }
    rl_resp = MagicMock(status_code=429, headers={}, text="Quota exceeded")
    mock_session.get.side_effect = [ok_resp, rl_resp]

    res = collect_adzuna(cfg=load_search_terms(), max_pages=1, session=mock_session)
    assert res["status"] == "partial"
    assert len(res["rows"]) == 1
    assert res["rows"][0]["specialty"] == "obgyn"

    first_call_params = mock_session.get.call_args_list[0].kwargs["params"]
    assert first_call_params["what"] == "medical biller"
    assert "interventional pain" in first_call_params["what_or"]
    assert "internal medicine" in first_call_params["what_or"]


def test_cp2_jobspy_sets_google_search_term_and_no_linkedin(monkeypatch):
    from src.common import RATE_LIMITER

    RATE_LIMITER.min_delay = 0.0
    monkeypatch.setenv("JOBSPY_DISABLE_GOOGLE", "false")

    seen_kwargs = []

    def fake_scrape(**kwargs):
        seen_kwargs.append(kwargs)
        return pd.DataFrame(
            [
                {
                    "site": "google",
                    "id": "g-1",
                    "job_url": "https://example.org/jobs/1",
                    "title": "Revenue Cycle Specialist",
                    "company": "Heartland Pain Management",
                    "location": "Dallas, TX",
                    "date_posted": "2026-12-06",
                    "description": "Pain management clinic seeking revenue cycle specialist for denials.",
                },
                {
                    "site": "linkedin",  # must be filtered out defensively even if returned
                    "id": "li-ignored",
                    "job_url": "https://linkedin.com/jobs/1",
                    "title": "Biller",
                    "company": "Ignored",
                    "location": "Austin, TX",
                    "date_posted": "2026-12-06",
                    "description": "pain management",
                },
            ]
        )

    res = collect_jobspy(cfg=load_search_terms(), max_queries=1, scrape_fn=fake_scrape)
    assert seen_kwargs[0]["site_name"] == ["indeed", "google"]
    assert seen_kwargs[0]["google_search_term"] == seen_kwargs[0]["search_term"]
    assert seen_kwargs[0]["hours_old"] == 720
    assert seen_kwargs[0]["country_indeed"] == "USA"
    assert len(res["rows"]) == 1
    assert res["rows"][0]["specialty"] == "pain_management"


def test_cp2_reddit_requires_oauth_and_never_falls_back(monkeypatch):
    from src.common import RATE_LIMITER

    RATE_LIMITER.min_delay = 0.0
    monkeypatch.delenv("REDDIT_CLIENT_ID", raising=False)
    monkeypatch.delenv("REDDIT_CLIENT_SECRET", raising=False)
    monkeypatch.delenv("REDDIT_USER_AGENT", raising=False)

    mock_session = MagicMock()
    res_unconf = collect_reddit(cfg=load_search_terms(), session=mock_session)
    assert res_unconf["status"] == "not_configured"
    assert res_unconf["rows"] == []
    mock_session.post.assert_not_called()
    mock_session.get.assert_not_called()

    # OAuth failure must fail cleanly without falling back to .json
    monkeypatch.setenv("REDDIT_CLIENT_ID", "cid")
    monkeypatch.setenv("REDDIT_CLIENT_SECRET", "csec")
    monkeypatch.setenv("REDDIT_USER_AGENT", "windows:denialsdoctor-phase0:v0.1 (by /u/tester)")
    bad_tok = MagicMock(status_code=401, text="Unauthorized")
    mock_session.post.return_value = bad_tok
    res_auth_fail = collect_reddit(cfg=load_search_terms(), session=mock_session)
    assert res_auth_fail["status"] == "failed"
    mock_session.get.assert_not_called()


def test_cp2_reddit_oauth_buyer_filter_and_stops_on_403(monkeypatch):
    from src.common import RATE_LIMITER

    RATE_LIMITER.min_delay = 0.0
    monkeypatch.setenv("REDDIT_CLIENT_ID", "cid")
    monkeypatch.setenv("REDDIT_CLIENT_SECRET", "csec")
    monkeypatch.setenv("REDDIT_USER_AGENT", "windows:denialsdoctor-phase0:v0.1 (by /u/tester)")

    mock_session = MagicMock()
    tok_resp = MagicMock(status_code=200)
    tok_resp.json.return_value = {"access_token": "tok-123"}
    mock_session.post.return_value = tok_resp

    ok_resp = MagicMock(status_code=200)
    ok_resp.json.return_value = {
        "data": {
            "children": [
                {
                    "data": {
                        "id": "patient1",
                        "permalink": "/r/medicalbilling/comments/patient1/help/",
                        "title": "Question about my insurance bill",
                        "selftext": "My doctor billed me twice for an office visit.",
                        "created_utc": 1796500000,
                        "author": "patient_u",
                    }
                },
                {
                    "data": {
                        "id": "buyer1",
                        "permalink": "/r/medicalbilling/comments/buyer1/co197/",
                        "title": "CO-197 denials choking our clinic AR",
                        "selftext": "I manage billing for a 6-doc pain clinic and payer CO-197 denials tripled.",
                        "created_utc": 1796500000,
                        "author": "clinic_mgr",
                    }
                },
            ]
        }
    }
    blocked_resp = MagicMock(status_code=403, headers={}, text="Forbidden")
    mock_session.get.side_effect = [ok_resp, blocked_resp]

    res = collect_reddit(cfg=load_search_terms(), session=mock_session)
    assert res["filtered_non_buyer"] == 1
    assert len(res["rows"]) == 1
    assert res["rows"][0]["channel_hint"] == "reddit_only"
    assert "oauth.reddit.com" in mock_session.get.call_args_list[0].args[0]
    assert "403" in res["error"]


def test_cp2_manual_and_dedupe_and_adapter_isolation(tmp_path, monkeypatch):
    manual_csv = tmp_path / "manual_signals.csv"
    manual_csv.write_text(
        "source_url,signal_date,quote,organisation,person,role,notes\n"
        "https://www.linkedin.com/posts/1,2026-12-06,Pain clinic drowning in CO-197 denials this week.,Oak Spine Clinic,Dr. Rao,Owner,pain management\n",
        encoding="utf-8",
    )
    res = collect_manual(manual_csv)
    assert res["status"] == "ok"
    assert res["rows"][0]["source_type"] == "LINKEDIN-PAIN"

    # Cross-adapter job dedupe: normalized employer + title + state
    rows = [
        {"signal_id": "1", "source_type": "JOB-RCM", "organisation": "Cedar OB/GYN LLC", "job_title": "Denial Specialist", "state": "TX", "description_excerpt": "short"},
        {"signal_id": "2", "source_type": "JOB-RCM", "organisation": "Cedar OB/GYN", "job_title": "Denial Specialist", "state": "TX", "description_excerpt": "much longer description excerpt"},
    ]
    deduped = deduplicate_job_rows(rows)
    assert len(deduped) == 1
    assert deduped[0]["signal_id"] == "2"

    # Adapter failure isolation: break adzuna & jobspy, manual still runs & logs clean rows
    monkeypatch.setattr("src.adapters.runner.collect_adzuna", lambda cfg=None: (_ for _ in ()).throw(RuntimeError("adzuna boom")))
    monkeypatch.setattr("src.adapters.runner.collect_jobspy", lambda cfg=None: {"adapter": "jobspy", "status": "failed", "rows": [], "error": "jobspy err"})
    monkeypatch.setattr("src.adapters.runner.collect_reddit", lambda cfg=None: {"adapter": "reddit", "status": "failed", "rows": [], "error": "reddit 403"})
    out = run_all_adapters(data_dir=tmp_path)
    assert out["summaries"]["adzuna"]["status"] == "failed"
    assert out["summaries"]["manual"]["rows"] == 1
    assert len(read_csv_rows(tmp_path / "errors.csv")) >= 1
    assert len(read_csv_rows(tmp_path / "signals_raw.csv")) == 1
