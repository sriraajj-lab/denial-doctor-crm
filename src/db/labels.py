"""Plain-language label map for every internal code (Part 1 Section 1.6)."""
from __future__ import annotations

TIER_LABELS: dict[str, str] = {
    "A": "Fully verified (directory, website and phone match)",
    "B": "Phone verified (listed on public medical directory)",
    "C": "Website verified",
    "D": "Needs research",
    "E": "Excluded",
}

CODE_LABELS: dict[str, str] = {
    "too_large": "Too big for us (health system or large group)",
    "too_large_post_resolve": "Too big for us (health system or large group)",
    "enterprise_size_gt_15_locations": "Too big for us (health system or large group)",
    "enterprise_size_gt_50_providers": "Too big for us (more than 50 providers)",
    "enterprise_markers": "Too big for us (multi-site or corporate practice)",
    "staffing_agency": "Posted by a recruiter, not the practice",
    "billing_company": "A billing company (possible partner, not a client)",
    "specialty_unconfirmed": "Not one of our specialties",
    "specialty_mismatch": "Not one of our specialties",
    "specialty_mismatch:orthopaedics": "Orthopaedics practice, not one of our three specialties",
    "specialty_mismatch:chiropractic_orthopaedics": "Chiropractic or orthopaedics clinic, not interventional pain",
    "specialty_mismatch:surgery_center_asc": "Surgery center (excluded)",
    "specialty_mismatch:skilled_nursing": "Skilled nursing or rehab facility (excluded)",
    "specialty_mismatch:pediatrics": "Pediatrics clinic, not one of our three specialties",
    "specialty_mismatch:imaging_center": "Imaging or radiology center (excluded)",
    "specialty_mismatch:colorectal_not_obgyn": "Colorectal clinic, not OB-GYN",
    "specialty_mismatch:fqhc_community_health": "Community health center (excluded)",
    "specialty_mismatch:rural_health_academic": "Rural health or academic training clinic (excluded)",
    "specialty_mismatch:urgent_care": "Urgent care clinic, not one of our three specialties",
    "specialty_mismatch:fertility_ivf": "Fertility or IVF clinic, not OB-GYN",
    "specialty_mismatch:behavioral_health": "Behavioral health clinic, not one of our three specialties",
    "specialty_mismatch:neurology": "Neurology clinic, not interventional pain",
    "specialty_mismatch:family_medicine": "Family medicine clinic without confirmed target department",
    "specialty_mismatch:multi_specialty": "Multi-specialty group without confirmed target department",
    "specialty_mismatch:multi_specialty_asc": "Multi-specialty surgery center, not independent pain practice",
    "specialty_mismatch:physical_medicine_rehab": "Physical medicine clinic without confirmed pain department",
    "specialty_mismatch:unconfirmed": "Specialty could not be confirmed as OB-GYN, Pain Management, or Internal Medicine",
    "not_buyer": "Not someone who buys billing help",
    "no_actor": "Couldn't tell who posted it",
    "phi_risk": "Contained patient data, link saved only",
    "too_old": "Older than 30 days",
    "fqhc": "Community health clinic (excluded)",
    "non_billing_signal": "Not a billing or coding role",
    "mso_affiliated": "Part of a larger group that handles billing centrally",
    "orthopaedic_enterprise": "Too big for us (large orthopaedic group)",
    "entity_location_mismatch": "Practice location did not match the job post",
    "paused_cap": "Paused until tomorrow: daily limit reached",
    "duplicate": "Duplicate listing skipped",
    "no_url": "Missing source link",
    "no_date": "Missing post date",
    "no_quote": "No usable quote found",
    "dead_url": "Source link no longer active",
    "email_verdict_unknown": "Email not confirmed, so we won't send to it",
    "unknown": "Email not confirmed, so we won't send to it",
    "catch_all": "This domain accepts any address, so we can't confirm",
    "valid": "Verified deliverable email",
    "invalid": "Undeliverable email address",
    "dead_letter": "A step failed after retries; needs a look",
    "ambiguous_entity": "Practice location could not be confirmed",
    "city_mismatch": "Registry city did not match the job location",
    "wrong_entity": "Matched a different organisation",
    "unresolved": "Needs manual lookup for registry or website",
    "npi_website_phone_verified": "Registry, website and phone all match",
    "npi_phone_only_verified": "Registry and phone confirmed",
    "website_phone_verified": "Website and phone confirmed",
}

SCORE_REASON_LABELS: dict[str, str] = {
    "job_denial_ar_rcm_role": "Hiring for a denials or accounts receivable role",
    "job_general_biller_role": "Hiring for a medical billing role",
    "social_denial_ar_problem": "Publicly described claim denials or billing pain",
    "fresh_le_3d": "Posted within the last 3 days",
    "fresh_4_14d": "Posted within 4 to 14 days",
    "fresh_15_30d": "Posted within 15 to 30 days",
    "urgency_words": "Job post mentions urgent or backlog needs",
    "multi_open_roles": "Two or more billing roles open at this practice",
    "named_decision_maker": "Named decision-maker found",
    "named_decision_maker_role": "Decision-maker role identified",
    "valid_email": "Verified deliverable email address",
    "phone_confirmed": "Office phone number confirmed",
    "npi_updated_12mo": "Medicare registry record updated within 12 months",
    "npi_stale_gt_6yr": "Medicare registry record older than 6 years",
}

JOB_STATUS_LABELS: dict[str, str] = {
    "ok": "Completed cleanly",
    "partial": "Partial completion",
    "skipped": "Skipped",
    "running": "Running now",
    "interrupted": "Interrupted, resumed automatically",
    "failed": "Failed, needs a look",
}

SIGNAL_STRENGTH_LABELS: dict[str, str] = {
    "strong": "Hiring for a billing role",
    "weak": "Hiring front-desk staff with billing duties",
}


def signal_strength_label(code: str) -> str:
    """Return plain-English label for strong vs weak buying signals."""
    key = (code or "").strip().lower()
    return SIGNAL_STRENGTH_LABELS.get(key, SIGNAL_STRENGTH_LABELS["weak"])


def human_job_status_label(status: str) -> str:
    """Return plain-English label distinguishing interrupted auto-resumed runs from real failures."""
    key = (status or "").strip().lower()
    return JOB_STATUS_LABELS.get(key, key.replace("_", " ").capitalize() or "Unknown")


def human_score_reason_label(code: str) -> str:
    """Return plain-English wording for one score reason key."""
    key = (code or "").strip().lower()
    return SCORE_REASON_LABELS.get(key, key.replace("_", " ").capitalize())


def human_tier_label(tier: str) -> str:
    """Return plain-English label for an eligibility tier A-E."""
    key = (tier or "").strip().upper()
    return TIER_LABELS.get(key, TIER_LABELS["D"] if not key else f"Tier {key}")


def human_reason_label(code: str) -> str:
    """Return plain-English explanation for a reject, exclusion, or verdict code."""
    raw = (code or "").strip().lower()
    if not raw:
        return "Verified"
    if raw in CODE_LABELS:
        return CODE_LABELS[raw]
    prefix = raw.split(":", 1)[0].strip()
    if prefix in CODE_LABELS:
        return CODE_LABELS[prefix]
    for k, label in CODE_LABELS.items():
        if raw.startswith(k):
            return label
    return raw.replace("_", " ").capitalize()
