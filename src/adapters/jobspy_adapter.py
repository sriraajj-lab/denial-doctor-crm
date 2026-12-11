"""JobSpy adapter (Indeed + Google Jobs only; NEVER LinkedIn)."""
from __future__ import annotations

import os
import re
from typing import Any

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

ALLOWED_SITES = ["indeed", "google"]


def _split_location(loc_str: str) -> tuple[str, str]:
    txt = (loc_str or "").strip()
    if not txt:
        return "", ""
    parts = [p.strip() for p in txt.split(",")]
    if len(parts) >= 2:
        city = parts[0]
        state = re.sub(r"\d+.*$", "", parts[1]).strip()
        return state, city
    return "", txt


def collect_jobspy(
    cfg: dict[str, Any] | None = None,
    max_queries: int | None = None,
    scrape_fn: Any | None = None,
    sites: list[str] | None = None,
) -> dict[str, Any]:
    """Query Indeed (& optionally Google Jobs) for role_term + specialty_term combinations."""
    load_env()
    cfg = cfg or load_search_terms()
    disable_google = os.getenv("JOBSPY_DISABLE_GOOGLE", "").strip().lower() in ("1", "true", "yes")
    active_sites = [s for s in (sites or ALLOWED_SITES) if s in ALLOWED_SITES and not (s == "google" and disable_google)]
    if not active_sites:
        active_sites = ["indeed"]

    if scrape_fn is None:
        try:
            from jobspy import scrape_jobs  # type: ignore

            scrape_fn = scrape_jobs
        except Exception as exc:
            err = f"Failed to import python-jobspy: {exc}"
            log_error("collect", "jobspy", "", "import_error", err)
            return {"adapter": "jobspy", "status": "failed", "rows": [], "error": err, "queries_run": 0}

    role_terms: list[str] = cfg.get("role_terms", [])
    specialty_terms: list[str] = cfg.get("specialty_terms", [])
    results_wanted = min(int(os.getenv("JOBSPY_MAX_RESULTS", "50")), 50)
    q_cap = max_queries
    if q_cap is None and os.getenv("JOBSPY_MAX_QUERIES"):
        q_cap = int(os.environ["JOBSPY_MAX_QUERIES"])

    rows: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    site_counts: dict[str, int] = {"indeed": 0, "google": 0}
    queries_run = 0
    errors: list[str] = []

    for role_term in role_terms:
        for spec_term in specialty_terms:
            if q_cap is not None and queries_run >= q_cap:
                return {
                    "adapter": "jobspy",
                    "status": "partial",
                    "rows": rows,
                    "site_counts": site_counts,
                    "error": f"Reached JOBSPY_MAX_QUERIES ({q_cap})",
                    "queries_run": queries_run,
                }

            phrase = f"{role_term} {spec_term}".strip()
            # Rate limit Indeed + Google cleanly (>=2s per host)
            RATE_LIMITER.wait_for_url("https://www.indeed.com/jobs")
            RATE_LIMITER.wait_for_url("https://www.google.com/search")
            queries_run += 1

            try:
                # Rule 11: explicitly pass google_search_term matching the exact phrase,
                # keep site_name strictly ["indeed", "google"] (never LinkedIn).
                df = scrape_fn(
                    site_name=active_sites,
                    search_term=phrase,
                    google_search_term=phrase,
                    location="USA",
                    results_wanted=results_wanted,
                    hours_old=720,
                    country_indeed="USA",
                )
            except Exception as exc:
                err_txt = str(exc)
                log_error("collect", "jobspy", phrase, "scrape_error", err_txt)
                errors.append(f"{phrase}: {err_txt}")
                if "429" in err_txt or "rate limit" in err_txt.lower() or "blocked" in err_txt.lower():
                    return {
                        "adapter": "jobspy",
                        "status": "failed" if not rows else "partial",
                        "rows": rows,
                        "error": f"Stopped on rate-limit/block: {err_txt[:220]}",
                        "queries_run": queries_run,
                    }
                continue

            if df is None or getattr(df, "empty", True):
                continue

            for rec in df.to_dict(orient="records"):
                site = str(rec.get("site") or "").lower()
                if "linkedin" in site:
                    continue
                job_url = str(rec.get("job_url") or rec.get("job_url_direct") or "").strip()
                raw_id = str(rec.get("id") or job_url)
                if not raw_id:
                    continue
                sig_id = sha256_signal_id("JOB-RCM", f"jobspy:{site}:{raw_id}")
                if sig_id in seen_ids:
                    continue
                seen_ids.add(sig_id)
                if site in site_counts:
                    site_counts[site] += 1

                title = str(rec.get("title") or "").strip()
                org = str(rec.get("company") or "").strip()
                desc = str(rec.get("description") or "").strip()
                posted = rec.get("date_posted")
                signal_date = ""
                if posted is not None and str(posted).lower() not in ("nan", "nat", "none", ""):
                    signal_date = str(posted)[:10]

                loc_str = str(rec.get("location") or "")
                state, city = _split_location(loc_str)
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
                        "source_external_id": f"jobspy:{site}:{raw_id}",
                        "source_url": job_url,
                        "signal_date": signal_date,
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

    status = "ok" if not errors else ("partial" if rows else "failed")
    return {
        "adapter": "jobspy",
        "status": status,
        "rows": rows,
        "site_counts": site_counts,
        "error": "; ".join(errors[:5]),
        "queries_run": queries_run,
    }
