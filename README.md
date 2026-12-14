# DenialsDoctor Phase 0: Signal Validation Sprint

Local Windows Python 3.11 toolkit to test whether public buying signals supply enough reachable US OB-GYN, internal medicine, and pain management practices, and whether signal-grounded outreach generates replies over a 12-day validation sprint.

## Setup (Windows / Python 3.11)

1. Confirm Python 3.11 virtual environment exists (installed at `.venv`):
   ```powershell
   cd <project-root>   # the folder containing this README
   .\.venv\Scripts\python.exe --version
   ```
   To recreate from scratch:
   ```powershell
   py -3.11 -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
   ```
2. Copy `.env.example` to `.env` (never commit `.env`) and fill in your credentials and sender identity (`SENDER_NAME`, `POSTAL_ADDRESS`).
3. Populate `tests\fixtures\cp6_emails.csv` with your 3 valid + 3 invalid test emails (`email,expected`).
4. Paste any LinkedIn or offline signals into `data\manual_signals.csv` (`source_url,signal_date,quote,organisation,person,role,notes`).

## Verified API & Tool Notes

- **Adzuna:** Uses `GET https://api.adzuna.com/v1/api/jobs/us/search/{page}` with `what=<role_term>` and `what_or=<all specialty terms>` (`ADZUNA_MAX_PAGES=1` and `ADZUNA_MAX_CALLS_PER_RUN=13` in `.env` for test sweeps; stops cleanly on 429/quota). Live account evaluation limits are recorded in Report A.
- **JobSpy:** Runs `site_name=["indeed", "google"]` only with `google_search_term` explicitly set equal to the role+specialty phrase (LinkedIn mode is disabled).
- **Reddit:** Uses OAuth script app credentials (`REDDIT_CLIENT_ID`, `REDDIT_CLIENT_SECRET`, `REDDIT_USER_AGENT`) from `.env`; skipped (`not_configured`) for Sprint 1 until OAuth app access is granted (manual copy-paste goes in `data/manual_signals.csv`; public `.json` fallback is permanently disabled and auth/403/429 errors stop the adapter cleanly).
- **Classifier LLM:** Configured dynamically via `MODEL_PROVIDER`, `MODEL_BASE_URL`, `MODEL_ID`, and `MODEL_API_KEY` in `.env` (supports Groq OpenAI-compatible endpoint `https://api.groq.com/openai/v1`, DeepSeek, or other OpenAI-compatible providers), with `temperature=0`, JSON output enforced, `max_tokens=1024`, plus hard guards `MODEL_DAILY_SPEND_CAP_USD=1.00` and `MODEL_MAX_CALLS_PER_RUN=300`.
- **Email Verifier & Sprint 2 Deferral:** Configured behind `VERIFIER_PROVIDER` (`dns_only` | `reacher` | `millionverifier` | `zerobounce`), `REACHER_BASE_URL`, and `VERIFIER_API_KEY`. Pinned local Reacher image tested via WSL2 Docker Engine `29.3.1`: `reacherhq/backend:v0.11.8` (`sha256:6f05f02980c9bebe894d3fc7d312bf569a39063ad3b789bd510631884c7a8153`) on `-p 8085:8080` (`v0.11.11` crashed on SMTP errors). Because the outbound path is a residential ISP connection (no rDNS PTR, present on shared DNS blocklists) and collected clinic addresses are mostly role accounts (`unknown` / `catch_all`), **outbound email will require an external sending service (not the residential connection) and external verification (`millionverifier` or `zerobounce` via `VERIFIER_API_KEY`, or an external Reacher IP), both deferred to Sprint 2**. Keep `VERIFIER_PROVIDER=dns_only` and `VERIFIER_API_KEY=` unconfigured for Sprint 1.
- **PostgreSQL Containers (Do Not Confuse or Delete):**
  - `denialsdoctor-postgres` (`postgres:17`, mapped `127.0.0.1:5432->5432/tcp`, defined in `phase0/docker-compose.yml`, DB `denialsdoctor`): **LIVE** console & pipeline database for this workspace.
  - `dd-outreach-postgres-1` (`postgres:17`, internal bridge port `5432/tcp` only, Compose project `dd-outreach`, defined in a separate pre-existing `denialsdoctor-outreach` compose stack elsewhere on this machine): **separate** `dd-outreach` / `n8n` stack. Leave both untouched unless explicitly asked to remove.
- **Console Schedule & Daily Caps:** `collect_signals` runs at `08:00` and `20:00` IST (`adzuna_daily_call_cap=26`, `jobspy_daily_query_cap=208`), `process_pipeline` runs `20` minutes after each (`08:20`, `20:20` IST), and `build_call_list` (`18:30` IST) builds `next_sprint` while keeping Sprint 20 active until completed or switched via `daily_list_active=true`.
- **Autostart Pre-Login Trigger:** Run `.\scripts\install_autostart.ps1` once in an elevated **Administrator** PowerShell to activate `-AtStartup` + `-LogonType S4U` (pre-login startup); non-admin shells register `-AtLogOn` fallback cleanly.

## One-Command Run

```powershell
# Run automated tests + full pipeline + Report A
.\scripts\run_all.ps1

# Run checkpoint tests only (safe before .env is populated)
.\scripts\run_all.ps1 -TestOnly

# Generate Report A or Report B explicitly
.\.venv\Scripts\python.exe scripts\report.py --report A
.\.venv\Scripts\python.exe scripts\report.py --report B
```
