"""Stage 6: Deterministic Lead Scoring (Section 4 Stage 6)."""
from __future__ import annotations

import re
from datetime import date, datetime
from pathlib import Path
from typing import Any

from src.common import (
    DATA_DIR,
    LEADS_FIELDS,
    append_run_log,
    compute_signal_strength,
    load_search_terms,
    normalize_employer,
    read_csv_rows,
    today_iso,
    write_csv_rows,
)
from src.pipeline.tiers import apply_eligibility_tiers

URGENCY_RE = re.compile(r"\b(immediately|urgent|urgently|asap|backlog|overdue|critical|behind|swamped)\b", re.I)


def _parse_any_date(val: str) -> date | None:
    s = (val or "").strip()
    if not s:
        return None
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(s[:10], fmt).date()
        except ValueError:
            continue
    return None


def score_lead_row(
    row: dict[str, Any],
    cfg: dict[str, Any],
    open_roles_by_org: dict[str, int],
    ref_date: date,
) -> dict[str, Any]:
    """Compute exact score (capped at 100), band, and readable score_reasons."""
    out = dict(row)
    points = 0
    reasons: list[str] = []

    src_type = (row.get("source_type") or "").strip()
    job_title = (row.get("job_title") or "").lower()
    quote = row.get("quote") or ""
    high_role_kws = [k.lower() for k in cfg.get("denial_high_signal_role_keywords", [])]

    # 1. Signal type & role points
    if src_type == "JOB-RCM":
        if any(k in job_title for k in high_role_kws):
            points += 30
            reasons.append("+30 job_denial_ar_rcm_role")
        else:
            points += 22
            reasons.append("+22 job_general_biller_role")
    elif src_type in ("REDDIT-PAIN", "LINKEDIN-PAIN", "MANUAL-SIGNAL"):
        points += 30
        reasons.append("+30 social_denial_ar_problem")

    # 2. Signal freshness
    sig_date = _parse_any_date(row.get("signal_date", ""))
    if sig_date is not None:
        age = max(0, (ref_date - sig_date).days)
        if age <= 3:
            points += 15
            reasons.append("+15 fresh_le_3d")
        elif age <= 14:
            points += 10
            reasons.append("+10 fresh_4_14d")
        elif age <= 30:
            points += 4
            reasons.append("+4 fresh_15_30d")

    # 3. Urgency words in quote / classifier output
    urg = (row.get("urgency_words_found") or "").strip()
    if urg or URGENCY_RE.search(quote):
        points += 10
        reasons.append("+10 urgency_words")

    # 4. Two or more billing roles open at same practice
    org_norm = normalize_employer(row.get("organisation", ""))
    if org_norm and open_roles_by_org.get(org_norm, 0) >= 2:
        points += 10
        reasons.append("+10 multi_open_roles")

    # 5. Named decision-maker
    buyer_role = (row.get("buyer_role") or "").strip().lower()
    contact_name = (row.get("contact_name") or row.get("authorized_official_name") or row.get("person") or "").strip()
    if contact_name and (
        src_type != "REDDIT-PAIN" or buyer_role in ("owner", "administrator", "practice_manager", "billing_manager")
    ):
        if contact_name.lower() not in ("unknown", "team", "admin"):
            points += 10
            reasons.append("+10 named_decision_maker")
    elif buyer_role in ("owner", "administrator", "practice_manager", "billing_manager"):
        points += 10
        reasons.append("+10 named_decision_maker_role")

    # 6. Valid email
    if (row.get("email_verdict") or "").strip().lower() == "valid":
        points += 8
        reasons.append("+8 valid_email")

    # 7. Office phone confirmed
    if (row.get("phone") or row.get("npi_phone") or "").strip():
        points += 5
        reasons.append("+5 phone_confirmed")

    # 8. NPI freshness / staleness
    npi_dt = _parse_any_date(row.get("npi_last_updated", ""))
    if npi_dt is not None:
        npi_age = (ref_date - npi_dt).days
        if npi_age <= 365:
            points += 5
            reasons.append("+5 npi_updated_12mo")
        elif npi_age > 365 * 6:
            points -= 5
            reasons.append("-5 npi_stale_gt_6yr")

    score = max(0, min(100, points))
    # Bands calibrated to single-JOB-RCM-signal reality (effective verified ceiling ~70)
    if score >= 60:
        band = "priority"
    elif score >= 48:
        band = "high"
    elif score >= 36:
        band = "medium"
    elif score >= 24:
        band = "low"
    else:
        band = "reject"

    out["score"] = str(score)
    out["band"] = band
    out["score_reasons"] = "; ".join(reasons)
    out["signal_strength"] = compute_signal_strength(row.get("job_title") or "")
    return out


def run_scorer(
    data_dir: Path | None = None,
    cfg: dict[str, Any] | None = None,
    reference_date: date | None = None,
) -> dict[str, Any]:
    """Score all leads in data/leads.csv cleanly and deterministically."""
    target_dir = data_dir or DATA_DIR
    cfg = cfg or load_search_terms()
    ref_date = reference_date or datetime.strptime(today_iso(), "%Y-%m-%d").date()

    accepted = read_csv_rows(target_dir / "signals_accepted.csv")
    leads = read_csv_rows(target_dir / "leads.csv")

    open_roles_by_org: dict[str, int] = {}
    for r in accepted:
        if r.get("source_type") == "JOB-RCM":
            org_k = normalize_employer(r.get("organisation", ""))
            if org_k:
                open_roles_by_org[org_k] = open_roles_by_org.get(org_k, 0) + 1

    bands = {"priority": 0, "high": 0, "medium": 0, "low": 0, "reject": 0}
    scored: list[dict[str, Any]] = []
    for row in leads:
        res = score_lead_row(row, cfg=cfg, open_roles_by_org=open_roles_by_org, ref_date=ref_date)
        bands[res["band"]] = bands.get(res["band"], 0) + 1
        scored.append(res)

    write_csv_rows(target_dir / "leads.csv", LEADS_FIELDS, scored)
    tiers_res = apply_eligibility_tiers(data_dir=target_dir, cfg=cfg)
    append_run_log(
        component="stage6:score",
        status="ok",
        rows_in=len(leads),
        rows_out=len(scored),
        error="",
        notes=f"{bands} | tiers={tiers_res['tier_counts']}",
        path=target_dir / "run_log.csv",
    )
    return {
        "leads": len(scored),
        "bands": bands,
        "tier_counts": tiers_res["tier_counts"],
        "selectable_abc": tiers_res["selectable_abc"],
        "research_queue_d": tiers_res["research_queue_d"],
        "suppressed_e": tiers_res["suppressed_e"],
    }
