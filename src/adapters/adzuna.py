"""Adzuna Jobs API adapter (Rule 1 + Section 3.1)."""
from __future__ import annotations

import os
import time
from typing import Any

import requests

from src.common import (
    RATE_LIMITER,
    detect_specialty_bucket,
    extract_verbatim_quote,
    load_env,
    load_search_terms,
    log_error,
    redact_if_phi,
    sha256_signal_id,
    utc_now_iso,
)

ADZUNA_ENDPOINT = "https://api.adzuna.com/v1/api/jobs/{country}/search/{page}"


def _extract_state_city(location_obj: dict[str, Any]) -> tuple[str, str]:
    area = location_obj.get("area") or []
    display = (location_obj.get("display_name") or "").strip()
    state = ""
    city = ""
    if isinstance(area, list):
        # Typical US format: ["US", "Texas", "Dallas County", "Dallas"]
        if len(area) >= 2:
            state = str(area[1]).strip()
        if len(area) >= 3:
            city = str(area[-1]).strip()
    if not city and "," in display:
        parts = [p.strip() for p in display.split(",")]
        city = parts[0]
        if not state and len(parts) > 1:
            state = parts[1]
    return state, city


def collect_adzuna(
    cfg: dict[str, Any] | None = None,
    max_pages: int | None = None,
    max_calls: int | None = None,
    session: requests.Session | None = None,
) -> dict[str, Any]:
    """Fetch US RCM job signals from Adzuna using 13 calls/page via what + what_or."""
    load_env()
    cfg = cfg or load_search_terms()
    app_id = (os.getenv("ADZUNA_APP_ID") or "").strip()
    app_key = (os.getenv("ADZUNA_APP_KEY") or "").strip()
    if not app_id or not app_key:
        err = "ADZUNA_APP_ID or ADZUNA_APP_KEY not set in environment/.env"
        log_error("collect", "adzuna", "", "missing_credentials", err)
        return {"adapter": "adzuna", "status": "not_configured", "rows": [], "error": err, "calls_made": 0}

    country = (os.getenv("ADZUNA_COUNTRY") or "us").strip().lower()
    pages_cap = min(max_pages or int(os.getenv("ADZUNA_MAX_PAGES", "1")), 3)
    per_page = min(int(os.getenv("ADZUNA_RESULTS_PER_PAGE", "50")), 50)
    calls_cap = max_calls
    if calls_cap is None and os.getenv("ADZUNA_MAX_CALLS_PER_RUN"):
        calls_cap = int(os.environ["ADZUNA_MAX_CALLS_PER_RUN"])

    role_terms: list[str] = cfg.get("role_terms", [])
    specialty_terms: list[str] = cfg.get("specialty_terms", [])
    what_or = " ".join(specialty_terms)
    http = session or requests.Session()

    rows: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    calls_made = 0
    stop_error = ""

    for role_term in role_terms:
        for page in range(1, pages_cap + 1):
            if calls_cap is not None and calls_made >= calls_cap:
                stop_error = f"Reached configured ADZUNA_MAX_CALLS_PER_RUN ({calls_cap})"
                log_error("collect", "adzuna", role_term, "call_cap_reached", stop_error)
                return {
                    "adapter": "adzuna",
                    "status": "partial",
                    "rows": rows,
                    "error": stop_error,
                    "calls_made": calls_made,
                }

            url = ADZUNA_ENDPOINT.format(country=country, page=page)
            params = {
                "app_id": app_id,
                "app_key": app_key,
                "what": role_term,
                "what_or": what_or,
                "results_per_page": per_page,
                "max_days_old": 30,
                "content-type": "application/json",
            }
            RATE_LIMITER.wait_for_url(url)
            calls_made += 1
            try:
                resp = http.get(url, params=params, headers={"Accept": "application/json"}, timeout=30)
            except requests.RequestException as exc:
                err = f"Request failed for role='{role_term}' page={page}: {exc}"
                log_error("collect", "adzuna", f"{role_term}:{page}", "request_error", err)
                stop_error = err
                break

            if resp.status_code == 429:
                retry_after = resp.headers.get("Retry-After", "")
                if retry_after.isdigit() and int(retry_after) <= 10:
                    time.sleep(int(retry_after))
                    RATE_LIMITER.wait_for_url(url)
                    calls_made += 1
                    resp = http.get(url, params=params, headers={"Accept": "application/json"}, timeout=30)
                if resp.status_code == 429:
                    err = f"HTTP 429 rate/quota limit hit on role='{role_term}' page={page}: {resp.text[:200]}"
                    log_error("collect", "adzuna", f"{role_term}:{page}", "http_429", err)
                    return {
                        "adapter": "adzuna",
                        "status": "failed" if not rows else "partial",
                        "rows": rows,
                        "error": err,
                        "calls_made": calls_made,
                    }

            if resp.status_code in (401, 402, 403) or resp.status_code >= 400:
                err = f"HTTP {resp.status_code} on role='{role_term}' page={page}: {resp.text[:250]}"
                log_error("collect", "adzuna", f"{role_term}:{page}", f"http_{resp.status_code}", err)
                return {
                    "adapter": "adzuna",
                    "status": "failed" if not rows else "partial",
                    "rows": rows,
                    "error": err,
                    "calls_made": calls_made,
                }

            try:
                payload = resp.json()
            except ValueError as exc:
                err = f"Invalid JSON from Adzuna on role='{role_term}' page={page}: {exc}"
                log_error("collect", "adzuna", f"{role_term}:{page}", "json_error", err)
                stop_error = err
                break

            if isinstance(payload, dict) and payload.get("exception"):
                err = f"Adzuna API exception: {payload.get('exception')} {payload.get('display', '')}"
                log_error("collect", "adzuna", f"{role_term}:{page}", "api_exception", err)
                return {
                    "adapter": "adzuna",
                    "status": "failed" if not rows else "partial",
                    "rows": rows,
                    "error": err,
                    "calls_made": calls_made,
                }

            results = payload.get("results") or []
            for item in results:
                ext_id = str(item.get("id") or item.get("redirect_url") or "")
                sig_id = sha256_signal_id("JOB-RCM", f"adzuna:{ext_id}")
                if sig_id in seen_ids:
                    continue
                seen_ids.add(sig_id)

                title = (item.get("title") or "").strip()
                org = ((item.get("company") or {}).get("display_name") or "").strip()
                desc = (item.get("description") or "").strip()
                created = (item.get("created") or "")[:10]
                src_url = (item.get("redirect_url") or "").strip()
                state, city = _extract_state_city(item.get("location") or {})
                spec_bucket, _ = detect_specialty_bucket(f"{org} {title} {desc}", cfg)

                kws = cfg.get("role_terms", []) + cfg.get("pain_keywords", [])
                bp = cfg.get("quote_boilerplate_denylist", [])
                quote_source = desc if len(desc) >= 10 else title
                raw_quote = extract_verbatim_quote(
                    quote_source,
                    keywords=kws,
                    job_title=title,
                    boilerplate_phrases=bp,
                )
                quote, phi1 = redact_if_phi(raw_quote)
                desc_safe, phi2 = redact_if_phi(desc[:5000])
                phi_risk = phi1 or phi2

                rows.append(
                    {
                        "signal_id": sig_id,
                        "source_type": "JOB-RCM",
                        "source_external_id": f"adzuna:{ext_id}",
                        "source_url": src_url,
                        "signal_date": created,
                        "quote": quote,
                        "organisation": org,
                        "person": "",
                        "role": "hiring_employer",
                        "job_title": title,
                        "state": state,
                        "city": city,
                        "specialty": spec_bucket,
                        "description_excerpt": "" if phi_risk else desc_safe,
                        "channel_hint": "",
                        "collected_at": utc_now_iso(),
                        "phi_risk": "true" if phi_risk else "false",
                    }
                )

            if len(results) < per_page:
                break

        if stop_error:
            break

    status = "ok" if not stop_error else ("partial" if rows else "failed")
    return {
        "adapter": "adzuna",
        "status": status,
        "rows": rows,
        "error": stop_error,
        "calls_made": calls_made,
    }
