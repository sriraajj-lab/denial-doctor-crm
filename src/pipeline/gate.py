"""Stage 1: Deterministic Signal Gate (Section 4 Stage 1)."""
from __future__ import annotations

import re
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable

import requests

from src.common import (
    BILLING_COMPANIES_FIELDS,
    DATA_DIR,
    RATE_LIMITER,
    SIGNALS_ACCEPTED_FIELDS,
    SIGNALS_REJECTED_FIELDS,
    append_run_log,
    detect_specialty_bucket,
    has_phi_risk,
    is_billing_company,
    is_hospital_or_too_large,
    is_person_name_actor,
    is_staffing_agency,
    job_dedupe_key,
    load_search_terms,
    log_error,
    read_csv_rows,
    today_iso,
    upsert_csv_rows,
    utc_now_iso,
    write_csv_rows,
)

REDDIT_PERMALINK_RE = re.compile(r"^https?://(?:www\.|old\.)?reddit\.com/r/[^/]+/comments/[a-z0-9]+", re.I)


def default_url_checker(url: str) -> tuple[bool, str]:
    """Check HTTP 200 reachability or valid Reddit permalink / API-verified board URL without bypassing blocks."""
    if not url or not re.match(r"^https?://", url, re.I):
        return False, "invalid_scheme"
    if REDDIT_PERMALINK_RE.match(url):
        return True, "reddit_permalink"
    low_u = url.lower()
    # Adzuna API redirect links and Indeed viewjob links come directly from same-day API responses
    # and enforce anti-bot 401/403 gates against bare requests. Do not hammer or bypass blocks (Rule 7).
    if "adzuna.com/land/ad/" in low_u or "indeed.com/viewjob" in low_u:
        return True, "api_board_provenance"
    try:
        RATE_LIMITER.wait_for_url(url)
        resp = requests.head(url, allow_redirects=True, timeout=15, headers={"User-Agent": "DenialsDoctorPhase0/0.1"})
        if resp.status_code == 405 or resp.status_code == 403:
            RATE_LIMITER.wait_for_url(url)
            resp = requests.get(url, allow_redirects=True, timeout=15, stream=True, headers={"User-Agent": "DenialsDoctorPhase0/0.1"})
        if 200 <= resp.status_code < 300:
            return True, f"http_{resp.status_code}"
        return False, f"http_{resp.status_code}"
    except requests.RequestException as exc:
        return False, f"request_error:{exc}"


def _parse_signal_date(val: str) -> date | None:
    s = (val or "").strip()
    if len(s) < 10:
        return None
    try:
        return datetime.strptime(s[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def _title_is_clinical_or_excluded(job_title: str, cfg: dict[str, Any]) -> bool:
    low = (job_title or "").lower()
    # Rule 5: Keep "billing" roles even if title also says coordinator (when no clinical credential RN/LPN/technologist etc.)
    is_billing_coordinator = ("billing" in low) and ("coordinator" in low)
    clinical_credentials = ("rn", "lpn", "technologist", "sonographer", "ultrasound", "scribe", "phlebotomist", "medical assistant", "nurse", "physician", "nurse practitioner", "physician assistant")
    if is_billing_coordinator and not any(re.search(rf"\b{re.escape(c)}\b", low) for c in clinical_credentials):
        return False

    for phrase in cfg.get("reject_if_title_contains", []):
        p = phrase.lower().strip()
        if re.search(rf"\b{re.escape(p)}\b", low):
            return True
    return False


def _reddit_buyer_confirmed(row: dict[str, Any], cfg: dict[str, Any]) -> bool:
    combined = f"{row.get('quote', '')} {row.get('description_excerpt', '')} {row.get('role', '')}".lower()
    reject_phrases = (cfg.get("reddit") or {}).get("buyer_reject_phrases", [])
    if any(p.lower() in combined for p in reject_phrases):
        return False
    buyer_markers = (
        "owner",
        "practice manager",
        "office manager",
        "administrator",
        "biller",
        "billing manager",
        "billing",
        "clinic",
        "practice",
        "denial",
        "ar ",
        "a/r",
        "prior auth",
        "claim",
        "era",
        "835",
    )
    return any(m in combined for m in buyer_markers)


def evaluate_signal_row(
    row: dict[str, Any],
    cfg: dict[str, Any],
    ref_date: date,
    verify_urls: bool = True,
    url_checker: Callable[[str], tuple[bool, str]] | None = None,
    seen_ids: set[str] | None = None,
    seen_urls: set[str] | None = None,
    seen_job_keys: set[str] | None = None,
) -> tuple[bool, str, str, dict[str, Any]]:
    """Evaluate one raw row against all Stage 1 deterministic gates."""
    cleaned = dict(row)
    src_type = (cleaned.get("source_type") or "").strip()
    src_url = (cleaned.get("source_url") or "").strip()
    sig_date_str = (cleaned.get("signal_date") or "").strip()
    quote = (cleaned.get("quote") or "").strip()
    org = (cleaned.get("organisation") or "").strip()
    person = (cleaned.get("person") or "").strip()
    role = (cleaned.get("role") or "").strip()
    title = (cleaned.get("job_title") or "").strip()
    state = (cleaned.get("state") or "").strip()
    desc = (cleaned.get("description_excerpt") or "").strip()
    sig_id = (cleaned.get("signal_id") or "").strip()

    # 1. PHI check first — strip text immediately if PHI detected
    if (
        str(cleaned.get("phi_risk") or "").lower() == "true"
        or has_phi_risk(quote)
        or has_phi_risk(desc)
    ):
        cleaned["quote"] = ""
        cleaned["description_excerpt"] = ""
        cleaned["phi_risk"] = "true"
        return False, "phi_risk", "PHI/patient identifier detected; text dropped, URL only preserved", cleaned

    # 2. Duplicate checks
    if seen_ids is not None and sig_id in seen_ids:
        return False, "duplicate", f"Duplicate signal_id: {sig_id}", cleaned
    if seen_urls is not None and src_url and src_url.lower() in seen_urls:
        return False, "duplicate", f"Duplicate source_url: {src_url}", cleaned
    if src_type == "JOB-RCM" and seen_job_keys is not None and (org or title):
        jk = job_dedupe_key(org, title, state)
        if jk in seen_job_keys:
            return False, "duplicate", f"Duplicate job key: {jk}", cleaned

    # 3. URL presence check first (cheap)
    if not src_url:
        return False, "no_url", "Missing source_url", cleaned

    # 4. Date check <= 30 days
    if not sig_date_str:
        return False, "no_date", "Missing signal_date", cleaned
    parsed_date = _parse_signal_date(sig_date_str)
    if parsed_date is None:
        return False, "no_date", f"Unparseable signal_date: {sig_date_str}", cleaned
    age_days = (ref_date - parsed_date).days
    if age_days > 30:
        return False, "too_old", f"Signal age {age_days} days > 30", cleaned

    # 5. Quote length check (10-300 chars verbatim)
    if not quote or len(quote) < 10 or len(quote) > 300:
        return False, "no_quote", f"Quote length {len(quote)} outside 10..300 chars", cleaned

    # 6. Missing actor check (non-empty)
    if src_type == "REDDIT-PAIN":
        if not (org or person or role):
            return False, "no_actor", "Missing Reddit author/role/organisation", cleaned
    elif not org:
        return False, "no_actor", "Missing organisation", cleaned

    # 7. Size (employer name only per Rule 2c), staffing & billing company checks BEFORE person-name actor heuristic
    combined_txt = f"{org} {title} {quote} {desc}"
    if is_hospital_or_too_large(org, "", cfg):
        return False, "too_large", "Hospital, health system, or academic centre excluded", cleaned
    if is_staffing_agency(org, f"{title} {desc}", cfg):
        return False, "staffing_agency", "Staffing/recruiting agency without named clinic excluded", cleaned
    if src_type == "JOB-RCM" and is_billing_company(org, desc, cfg):
        return False, "billing_company", "Medical billing company logged separately in billing_companies.csv", cleaned
    if src_type != "REDDIT-PAIN" and is_person_name_actor(org):
        return False, "no_actor", f"Organisation appears to be a person name without practice entity: {org}", cleaned

    # 8. Role & specialty / buyer role checks
    if src_type == "JOB-RCM":
        if _title_is_clinical_or_excluded(title, cfg):
            return False, "not_buyer", f"Excluded non-billing job title: {title}", cleaned
        if any(m in f"{org} {desc}".lower() for m in ("medical device manufacturer", "manufacturer and distributor")):
            return False, "not_buyer", f"Non-practice device/vendor employer: {org}", cleaned
        bucket, matched = detect_specialty_bucket(combined_txt, cfg)
        if bucket == "obgyn" and any(tok in f"{org} {title}".lower() for tok in ("imaging", "radiology", "mammography")):
            return False, "specialty_unconfirmed", "Imaging/radiology/mammography role excluded from obgyn", cleaned
        if not bucket:
            return False, "specialty_unconfirmed", "Target specialty not found in employer, title, or description", cleaned
        cleaned["specialty"] = bucket
    elif src_type == "REDDIT-PAIN":
        if not _reddit_buyer_confirmed(cleaned, cfg):
            return False, "not_buyer", "Reddit post lacks clinic/biller buyer indicators or matches patient/student exclusion", cleaned
        if not cleaned.get("specialty"):
            bucket, _ = detect_specialty_bucket(combined_txt, cfg)
            cleaned["specialty"] = bucket or "unspecified"
    else:
        # LINKEDIN-PAIN / MANUAL-SIGNAL
        bucket, _ = detect_specialty_bucket(combined_txt, cfg)
        if bucket:
            cleaned["specialty"] = bucket

    # 9. Network URL verification runs last (only on rows passing deterministic checks)
    if verify_urls:
        checker = url_checker or default_url_checker
        ok, detail = checker(src_url)
        if not ok:
            return False, "dead_url", f"URL check failed ({detail})", cleaned

    # Final safety barrier: no row (direct or restored) may enter accepted without clearing billing/staffing checks
    vendor_ok, v_code, v_detail = passes_vendor_restore_guard(cleaned, cfg)
    if not vendor_ok:
        return False, v_code, v_detail, cleaned

    return True, "", "", cleaned


def passes_vendor_restore_guard(row: dict[str, Any], cfg: dict[str, Any]) -> tuple[bool, str, str]:
    """Ensure any row entering or restored into accepted clears billing_company and staffing_agency checks."""
    src_type = (row.get("source_type") or "").strip()
    org = (row.get("organisation") or "").strip()
    title = (row.get("job_title") or "").strip()
    desc = (row.get("description_excerpt") or "").strip()
    combined = f"{title} {desc}"
    if is_staffing_agency(org, combined, cfg):
        return False, "staffing_agency", "Staffing/recruiting agency excluded by post-restore guard"
    if src_type != "REDDIT-PAIN" and is_billing_company(org, combined, cfg):
        return False, "billing_company", "Medical billing/coding vendor moved to billing_companies.csv"
    return True, "", ""


def audit_and_purge_accepted_leaks(
    data_dir: Path | None = None,
    cfg: dict[str, Any] | None = None,
    restored_ids: set[str] | None = None,
) -> dict[str, Any]:
    """Re-verify restored/accepted rows against billing_company & staffing_agency, moving leaks cleanly."""
    target_dir = data_dir or DATA_DIR
    cfg = cfg or load_search_terms()
    accepted = read_csv_rows(target_dir / "signals_accepted.csv")
    rejected = read_csv_rows(target_dir / "signals_rejected.csv")
    now = utc_now_iso()

    kept: list[dict[str, Any]] = []
    moved_billing: list[dict[str, Any]] = []
    moved_staffing: list[dict[str, Any]] = []
    rej_upserts: list[dict[str, Any]] = []

    for row in accepted:
        sig_id = (row.get("signal_id") or "").strip()
        if restored_ids is not None and sig_id not in restored_ids:
            kept.append(row)
            continue
        ok, code, detail = passes_vendor_restore_guard(row, cfg)
        if ok:
            kept.append(row)
            continue
        rej_row = {
            "signal_id": sig_id,
            "source_type": row.get("source_type", ""),
            "source_external_id": row.get("source_external_id", ""),
            "source_url": row.get("source_url", ""),
            "signal_date": row.get("signal_date", ""),
            "quote": row.get("quote", ""),
            "organisation": row.get("organisation", ""),
            "job_title": row.get("job_title", ""),
            "state": row.get("state", ""),
            "reject_code": code,
            "reject_detail": detail,
            "checked_at": now,
        }
        rej_upserts.append(rej_row)
        if code == "billing_company":
            moved_billing.append(row)
        else:
            moved_staffing.append(row)

    if rej_upserts:
        write_csv_rows(target_dir / "signals_accepted.csv", SIGNALS_ACCEPTED_FIELDS, kept)
        upsert_csv_rows(target_dir / "signals_rejected.csv", SIGNALS_REJECTED_FIELDS, rej_upserts, "signal_id")
        if moved_billing:
            upsert_csv_rows(target_dir / "billing_companies.csv", BILLING_COMPANIES_FIELDS, moved_billing, "signal_id")

    return {
        "checked": len(accepted) if restored_ids is None else len(restored_ids),
        "kept": len(kept),
        "moved_billing_company": len(moved_billing),
        "moved_staffing_agency": len(moved_staffing),
        "moved_total": len(rej_upserts),
        "billing_orgs": [r.get("organisation", "") for r in moved_billing],
        "staffing_orgs": [r.get("organisation", "") for r in moved_staffing],
    }


def run_gate(
    data_dir: Path | None = None,
    cfg: dict[str, Any] | None = None,
    reference_date: date | None = None,
    verify_urls: bool = True,
    url_checker: Callable[[str], tuple[bool, str]] | None = None,
) -> dict[str, Any]:
    """Deterministically gate all rows in data/signals_raw.csv -> accepted/rejected CSVs."""
    target_dir = data_dir or DATA_DIR
    cfg = cfg or load_search_terms()
    ref_date = reference_date or datetime.strptime(today_iso(), "%Y-%m-%d").date()

    raw_rows = read_csv_rows(target_dir / "signals_raw.csv")
    prev_accepted = {r["signal_id"]: r for r in read_csv_rows(target_dir / "signals_accepted.csv") if r.get("signal_id")}
    prev_rejected = {r["signal_id"]: r for r in read_csv_rows(target_dir / "signals_rejected.csv") if r.get("signal_id")}

    accepted: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    billing_company_rows: list[dict[str, Any]] = []

    seen_ids: set[str] = set()
    seen_urls: set[str] = set()
    seen_job_keys: set[str] = set()

    for raw in raw_rows:
        sig_id = (raw.get("signal_id") or "").strip()
        src_url = (raw.get("source_url") or "").strip().lower()
        src_type = (raw.get("source_type") or "").strip()

        passed, reject_code, reject_detail, cleaned = evaluate_signal_row(
            raw,
            cfg=cfg,
            ref_date=ref_date,
            verify_urls=verify_urls,
            url_checker=url_checker,
            seen_ids=seen_ids,
            seen_urls=seen_urls,
            seen_job_keys=seen_job_keys,
        )

        if sig_id:
            seen_ids.add(sig_id)

        if passed:
            if src_url:
                seen_urls.add(src_url)
            if src_type == "JOB-RCM":
                seen_job_keys.add(job_dedupe_key(cleaned.get("organisation", ""), cleaned.get("job_title", ""), cleaned.get("state", "")))
            cleaned["gate_checked_at"] = (
                prev_accepted.get(sig_id, {}).get("gate_checked_at") or utc_now_iso()
            )
            accepted.append(cleaned)
        else:
            if reject_code == "billing_company":
                billing_company_rows.append(cleaned)
            rejected.append(
                {
                    "signal_id": sig_id,
                    "source_type": src_type,
                    "source_external_id": cleaned.get("source_external_id", ""),
                    "source_url": cleaned.get("source_url", ""),
                    "signal_date": cleaned.get("signal_date", ""),
                    "quote": "" if reject_code == "phi_risk" else cleaned.get("quote", ""),
                    "organisation": cleaned.get("organisation", ""),
                    "job_title": cleaned.get("job_title", ""),
                    "state": cleaned.get("state", ""),
                    "reject_code": reject_code,
                    "reject_detail": reject_detail,
                    "checked_at": prev_rejected.get(sig_id, {}).get("checked_at") or utc_now_iso(),
                }
            )

    write_csv_rows(target_dir / "signals_accepted.csv", SIGNALS_ACCEPTED_FIELDS, accepted)
    write_csv_rows(target_dir / "signals_rejected.csv", SIGNALS_REJECTED_FIELDS, rejected)
    if billing_company_rows:
        upsert_csv_rows(target_dir / "billing_companies.csv", BILLING_COMPANIES_FIELDS, billing_company_rows, "signal_id")

    append_run_log(
        component="stage1:gate",
        status="ok",
        rows_in=len(raw_rows),
        rows_out=len(accepted),
        error="",
        notes=f"rejected={len(rejected)}, billing_companies={len(billing_company_rows)}",
        path=target_dir / "run_log.csv",
    )

    return {
        "raw": len(raw_rows),
        "accepted": len(accepted),
        "rejected": len(rejected),
        "billing_companies": len(billing_company_rows),
    }
