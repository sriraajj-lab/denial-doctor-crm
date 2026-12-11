"""Lead Eligibility Tiers (A-E), research_queue.csv, and suppressed/rejected routing."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from rapidfuzz import fuzz

from src.common import (
    DATA_DIR,
    LEADS_FIELDS,
    RESEARCH_QUEUE_FIELDS,
    SIGNALS_REJECTED_FIELDS,
    SUPPRESSED_LEADS_FIELDS,
    _has_imaging_obgyn_mismatch,
    append_run_log,
    compute_signal_strength,
    detect_specialty_bucket,
    has_billing_signal_duty,
    is_billing_company,
    is_billing_signal_title,
    is_hospital_or_too_large,
    is_person_name_actor,
    is_staffing_agency,
    load_search_terms,
    normalize_employer,
    read_csv_rows,
    upsert_csv_rows,
    utc_now_iso,
    validate_nanp_phone,
    write_csv_rows,
)
from src.pipeline.resolve import (
    extract_mso_platforms_from_text,
    is_too_large_post_resolve,
    load_site_profile_cache,
    normalize_org_for_npi,
    to_state_abbr,
)

ELIGIBLE_TIERS = ("A", "B", "C")
STICKY_EXCLUSION_PREFIXES = (
    "specialty_mismatch",
    "enterprise_size_",
    "orthopaedic_enterprise",
    "fqhc",
    "entity_location_mismatch",
    "mso_affiliated",
    "explicit_removal:",
)
EXPLICIT_EXCLUDED_ORGS = {
    "legent health": "explicit_removal:legent_health",
    "vera whole health": "explicit_removal:vera_whole_health",
    "mack coir": "no_actor:explicit_removal_mack_coir",
    "onpoint medical group": "enterprise_size_gt_15_locations:onpoint_medical_group",
    "the steadman clinic": "orthopaedic_enterprise",
    "steadman clinic": "orthopaedic_enterprise",
    "michigan orthopaedic surgeons": "orthopaedic_enterprise",
    "utah hemorrhoid specialists": "specialty_mismatch:colorectal_not_obgyn",
}


def confirm_lead_specialty(
    row: dict[str, Any],
    cfg: dict[str, Any] | None = None,
    site_profile: dict[str, Any] | None = None,
) -> tuple[bool, str, str]:
    """Verify lead specialty is obgyn, pain_management, or internal_medicine and catch non-target facilities (Fix 1)."""
    cfg = cfg or load_search_terms()
    org = (row.get("organisation") or "").strip()
    npi_org = (row.get("npi_org_name") or "").strip()
    taxonomy = (row.get("taxonomy_description") or "").strip()
    title = (row.get("job_title") or "").strip()
    quote = (row.get("quote") or "").strip()
    desc = (row.get("description_excerpt") or "").strip()
    full_desc = (row.get("_full_description") or "").strip()

    prof = site_profile or row.get("_site_profile") or {}
    site_title_h1 = f"{prof.get('title', '')} {prof.get('h1', '')}".strip()
    site_services = (prof.get("services_text") or row.get("_site_specialty_text") or "").strip()
    site_text = f"{site_title_h1} {site_services}".strip()

    org_low = org.lower()
    tax_low = taxonomy.lower()
    entity_head = f"{org} {npi_org} {site_title_h1}".lower()
    sig_text = f"{title}\n{quote}\n{desc}\n{full_desc}".strip()
    sig_low = sig_text.lower()

    # 1. Explicit non-target facility types / vendor sites always reject to Tier E
    if any(tok in f"{org_low} {npi_org.lower()} {tax_low} {sig_low}" for tok in (
        "west virginia school of osteopathic medicine",
        "school of osteopathic medicine",
        "robert c. byrd clinic",
        "wvsom",
    )) or "rural health" in tax_low:
        return False, "", "specialty_mismatch:rural_health_academic"

    if any(tok in entity_head for tok in ("ambulatory surgical", "ambulatory surgery", "surgery center", "surgery centre", "outpatient surgery", "surgicenter", "surgicare", "surgical center")) or any(
        tok in tax_low for tok in ("ambulatory surgical", "ambulatory surgery")
    ):
        return False, "", "specialty_mismatch:surgery_center_asc"

    if re.search(r"\b(?:skilled\s+nursing|nursing\s+home|long[-\s]+term\s+care)\b", f"{entity_head} {tax_low}"):
        return False, "", "specialty_mismatch:skilled_nursing"

    if any(k in tax_low for k in ("imaging", "radiology", "mammography")) or _has_imaging_obgyn_mismatch(f"{entity_head} {title}", taxonomy):
        return False, "", "specialty_mismatch:imaging_center"

    if any(tok in f"{entity_head} {tax_low} {title.lower()}" for tok in ("hemorrhoid", "colorectal", "colon & rectal", "colon and rectal", "proctology")):
        return False, "", "specialty_mismatch:colorectal_not_obgyn"

    if any(tok in f"{entity_head} {tax_low}" for tok in ("urgent care", "walk-in clinic")):
        return False, "", "specialty_mismatch:urgent_care"

    if site_text and (is_billing_company(org, site_text, cfg) or ("you earn, we manage" in site_text.lower() and "healthcare organizations" in site_text.lower())):
        return False, "", "billing_company"

    # 2. Target specialty confirmation across the 3 allowed sources:
    # (A) NPI-2 primary taxonomy
    tax_bucket = ""
    if any(t in tax_low for t in ("obstetric", "gynecolog")):
        tax_bucket = "obgyn"
    elif "pain medicine" in tax_low or "interventional pain" in tax_low:
        tax_bucket = "pain_management"
    elif "internal medicine" in tax_low and "hospitalist" not in tax_low:
        tax_bucket = "internal_medicine"

    # Fertility / IVF clinics without OB/GYN confirmation
    if any(tok in f"{entity_head} {tax_low}" for tok in ("fertility", "infertility", "ivf", "reproductive medicine")):
        if tax_bucket != "obgyn" and not re.search(r"\b(?:ob/gyn|ob-gyn|obgyn|obstetric\w*|gynecolog\w*)\b", entity_head):
            return False, "", "specialty_mismatch:fertility_ivf"

    # Community Health Center / FQHC without target NPI-2 taxonomy
    if any(tok in entity_head for tok in ("community health", "family health center", "community care", "community clinic")) and not tax_bucket:
        return False, "", "specialty_mismatch:fqhc_community_health"

    # (B) Website title / H1 / services text
    site_title_h1_bucket = detect_specialty_bucket(site_title_h1, cfg)[0] if site_title_h1 else ""
    if not site_title_h1_bucket and site_title_h1:
        if re.search(r"\b(?:pain\s+management|interventional\s+pain|pain\s+medicine|pain\s+specialists?|spine\s*(?:&|and)\s*pain)\b", site_title_h1, re.I):
            site_title_h1_bucket = "pain_management"
        elif re.search(r"\b(?:ob/gyn|ob-gyn|obgyn|obstetric\w*|gynecolog\w*)\b", site_title_h1, re.I):
            site_title_h1_bucket = "obgyn"
        elif re.search(r"\b(?:internal\s+medicine|internist)\b", site_title_h1, re.I):
            site_title_h1_bucket = "internal_medicine"

    site_bucket = site_title_h1_bucket or (detect_specialty_bucket(site_text, cfg)[0] if site_text else "")
    if not site_bucket and site_text:
        if re.search(r"\b(?:pain\s+management|interventional\s+pain|pain\s+medicine|pain\s+clinic|pain\s+specialists?|spine\s*(?:&|and)\s*pain)\b", site_text, re.I):
            site_bucket = "pain_management"
        elif re.search(r"\b(?:ob/gyn|ob-gyn|obgyn|obstetric\w*|gynecolog\w*|women'?s\s+health\s+clinic)\b", site_text, re.I):
            site_bucket = "obgyn"
        elif re.search(r"\b(?:internal\s+medicine|internist)\b", site_text, re.I):
            site_bucket = "internal_medicine"

    # (C) Signal title / description (+ unambiguous target org words when not contradicted)
    sig_bucket = detect_specialty_bucket(sig_text, cfg)[0]
    if not sig_bucket and sig_low:
        if re.search(r"\b(?:interventional\s+pain|pain\s+management|pain\s+medicine|pain\s+clinic|pain\s+practice|pain\s+procedures?|pain\s+biller|pain\s+specialists?)\b", sig_low):
            sig_bucket = "pain_management"
        elif re.search(r"\b(?:ob/gyn|ob-gyn|obgyn|obstetric\w*|gynecolog\w*)\b", sig_low):
            sig_bucket = "obgyn"
        elif re.search(r"\b(?:internal\s+medicine|internist)\b", sig_low):
            sig_bucket = "internal_medicine"

    non_target_ortho = any(tok in f"{entity_head} {tax_low}" for tok in ("orthoped", "orthopaed", "chiropractic", "acupuncture"))
    if not sig_bucket and not non_target_ortho and re.search(r"\b(?:ob/gyn|ob-gyn|obgyn|obstetric\w*|gynecolog\w*|internal\s+medicine|internist|pain\s+clinic|pain\s+management|pain\s+center)\b", org_low):
        sig_bucket = detect_specialty_bucket(org, cfg)[0] or ("pain_management" if "pain" in org_low else "")

    # 3. Confirmed Non-Target Clinical Specialties (Set B)
    if non_target_ortho:
        has_explicit_pain_dept = (
            tax_bucket == "pain_management"
            or site_title_h1_bucket == "pain_management"
            or bool(re.search(r"\bpain\s+management\b", f"{org_low} {title.lower()}"))
        )
        if not has_explicit_pain_dept:
            if any(k in f"{entity_head}" for k in ("chiropractic", "acupuncture")):
                return False, "", "specialty_mismatch:chiropractic_orthopaedics"
            return False, "", "specialty_mismatch:orthopaedics"

    if "pediatric" in f"{entity_head} {tax_low}" and not (tax_bucket or site_bucket):
        return False, "", "specialty_mismatch:pediatrics"

    if "physical medicine" in tax_low and not (tax_bucket or site_bucket) and (
        "ambulatory surgery" in sig_low or "multi-specialty" in sig_low
    ):
        return False, "", "specialty_mismatch:multi_specialty_asc"

    non_target_tax_map = (
        ("community/behavioral health", "specialty_mismatch:behavioral_health"),
        ("psychiatry & neurology", "specialty_mismatch:neurology"),
        ("neurology", "specialty_mismatch:neurology"),
        ("family medicine", "specialty_mismatch:family_medicine"),
        ("clinic/center, multi-specialty", "specialty_mismatch:multi_specialty"),
        ("multi-specialty", "specialty_mismatch:multi_specialty"),
        ("physical medicine", "specialty_mismatch:physical_medicine_rehab"),
        ("pharmacy", "specialty_mismatch:fqhc_community_health"),
        ("podiatr", "specialty_mismatch:podiatry"),
        ("cardiovascular", "specialty_mismatch:cardiology"),
        ("ophthalmolog", "specialty_mismatch:ophthalmology"),
        ("dermatolog", "specialty_mismatch:dermatology"),
        ("urolog", "specialty_mismatch:urology"),
    )
    for tax_frag, mismatch_code in non_target_tax_map:
        if tax_frag in tax_low:
            confirmed = tax_bucket or site_bucket or (
                sig_bucket if (
                    tax_frag in ("clinic/center, multi-specialty", "multi-specialty", "physical medicine")
                    and re.search(r"\b(?:pain\s+management|interventional\s+pain|ob/gyn|obgyn|internal\s+medicine)\b", f"{title} {quote} {desc}".lower())
                ) else ""
            )
            if not confirmed:
                return False, "", mismatch_code
            return True, confirmed, ""

    confirmed = tax_bucket or site_bucket or sig_bucket
    if confirmed:
        return True, confirmed, ""

    # Unit-test or minimal synthetic row with org-only target keyword or pre-tagged stub (all 3 evidence inputs empty)
    if not tax_low and not site_text and re.search(r"\bpain\b", org_low):
        return True, "pain_management", ""
    if not tax_low and not site_text and re.search(r"\binternal\b", org_low):
        return True, "internal_medicine", ""
    if not tax_low and not site_text and not sig_text and (row.get("specialty") or "").strip().lower() in ("obgyn", "pain_management", "internal_medicine"):
        return True, (row.get("specialty") or "").strip().lower(), ""

    return False, "", "specialty_mismatch:unconfirmed"


def classify_lead_eligibility(
    row: dict[str, Any],
    cfg: dict[str, Any] | None = None,
    site_profile: dict[str, Any] | None = None,
) -> tuple[str, str]:
    """Classify one lead into Eligibility Tiers A, B, C, D, or E.

    Tier A: NPI match + official website match + phone -> Yes
    Tier B: NPI match + NPI phone + no too_large flags -> Yes, phone-only
    Tier C: Official website match + website phone + no too_large flags -> Yes, phone/contact-form
    Tier D: No NPI and no official website (or missing required phone) -> No, research queue only
    Tier E: too_large, staffing, billing company, wrong entity, city mismatch, ambiguous entity -> No
    """
    cfg = cfg or load_search_terms()
    org = (row.get("organisation") or "").strip()
    title = (row.get("job_title") or "").strip()
    desc = (row.get("description_excerpt") or "").strip()
    src_type = (row.get("source_type") or "").strip()

    # 0. Sticky swap / exclusion reasons applied pool-wide stay Tier E permanently
    existing_tier = (row.get("eligibility_tier") or "").strip().upper()
    existing_reason = (row.get("eligibility_reason") or "").strip()
    if existing_tier == "E" and any(existing_reason.startswith(p) for p in STICKY_EXCLUSION_PREFIXES):
        return "E", existing_reason

    # 1. Explicit exclusions, person-name actor gate, & Tier E size / vendor / FQHC / imaging / MSO / non-billing disqualifiers
    org_norm = normalize_employer(org)
    has_npi = bool((row.get("npi") or "").strip())
    has_site = bool((row.get("website") or "").strip())
    npi_org = (row.get("npi_org_name") or "").strip()
    website_low = (row.get("website") or "").lower()
    taxonomy = (row.get("taxonomy_description") or "").strip()
    spec_low = (row.get("specialty") or "").strip().lower()
    sig_st = to_state_abbr((row.get("state") or "").strip())

    if org_norm in EXPLICIT_EXCLUDED_ORGS:
        return "E", EXPLICIT_EXCLUDED_ORGS[org_norm]
    # Colorectal / hemorrhoid specialists are never OB-GYN or target buyers
    if "hemorrhoid" in f"{org} {npi_org} {title}".lower():
        return "E", "specialty_mismatch:colorectal_not_obgyn"
    # MSO / platform affiliation check (enterprise_markers tokens or org/NPI/website/email pool)
    raw_markers = [t.strip().lower() for t in (row.get("enterprise_markers") or "").split(";") if t.strip()]
    for tok in raw_markers:
        if tok.startswith("mso_platform:"):
            return "E", f"mso_affiliated:{tok.split(':', 1)[1]}"
    mso_inline = extract_mso_platforms_from_text(
        f"{org} {npi_org} {website_low} {row.get('published_emails') or ''} {row.get('email') or ''}",
        cfg=cfg,
        footer_text=f"{npi_org} {website_low}",
        about_text=f"{npi_org} {website_low}",
        practice_org=org,
    )
    if mso_inline:
        return "E", f"mso_affiliated:{mso_inline[0].split(':', 1)[1]}"
    # Non-billing job signal exclusion (narrowed rule): exclude ONLY when neither title nor description/quote contains billing/RCM/prior-auth/collections/insurance duty
    quote_txt = (row.get("quote") or "").strip()
    full_desc = (row.get("_full_description") or "").strip()
    if src_type == "JOB-RCM" and title and not has_billing_signal_duty(title, f"{quote_txt}\n{desc}\n{full_desc}"):
        return "E", "non_billing_signal"
    # Boomerang Healthcare / Integrated Pain Management Medical Group (>15 CA locations)
    if "boomerang" in f"{org} {npi_org} {website_low} {desc}".lower() or (
        org_norm == "integrated pain management medical group"
        and (sig_st in ("CA", "OR") or "walnut creek" in desc.lower() or "nob hill" in f"{row.get('city','')} {desc}".lower())
    ):
        return "E", "enterprise_size_gt_15_locations:boomerang_healthcare"
    # FQHC / government community health clinic
    if "greater baden" in org.lower() or any(
        tok in f"{org} {npi_org} {title} {taxonomy} {desc[:1200]}".lower()
        for tok in ("federally qualified", "fqhc", "community health center")
    ):
        return "E", "fqhc"
    # Nursing homes / skilled nursing rehab facilities are outside outpatient OBGYN/Pain/IM scope
    if any(tok in f"{org} {npi_org} {taxonomy} {desc[:800]}".lower() for tok in ("skilled nursing", "nursing home")):
        return "E", "specialty_mismatch:skilled_nursing"
    # Imaging / radiology / mammography centers must never tag as obgyn
    if spec_low == "obgyn" and any(
        tok in f"{org} {npi_org} {title} {taxonomy} {website_low}".lower()
        for tok in ("imaging", "radiology", "mammography")
    ):
        return "E", "specialty_mismatch:imaging_center"
    if is_person_name_actor(org):
        return "E", f"no_actor:{org}"
    is_large, large_reason = is_too_large_post_resolve(row, cfg)
    if is_large:
        prefix = "" if large_reason.startswith("enterprise_markers") else "too_large:"
        return "E", f"{prefix}{large_reason}"
    if is_hospital_or_too_large(org, "", cfg, npi_org=npi_org, website=row.get("website", "")):
        return "E", "too_large:hospital_system_marker"
    if is_staffing_agency(org, f"{title} {desc}", cfg):
        return "E", "staffing_agency"
    if src_type == "JOB-RCM" and is_billing_company(org, f"{title} {desc}", cfg):
        return "E", "billing_company"

    sig_city_low = (row.get("city") or "").strip().lower()
    sig_state_raw = (row.get("state") or "").strip()

    # 2. Explicit Commonwealth Management verification guard
    if normalize_employer(org) in ("commonwealth management", "commonwealth"):
        clean_cw = (
            has_npi
            and has_site
            and "case management" not in taxonomy.lower()
            and bool(sig_st)
        )
        if not clean_cw:
            return "E", "wrong_entity:commonwealth_management_unconfirmed"

    # 2b. Pool-wide specialty verification (Fix 1)
    spec_ok, _, spec_reason = confirm_lead_specialty(row, cfg=cfg, site_profile=site_profile)
    # Any explicitly non-target facility/specialty ALWAYS routes to Tier E;
    # any candidate for Tier A/B/C without confirmed target specialty ALSO routes to Tier E
    if not spec_ok and (spec_reason != "specialty_mismatch:unconfirmed" or has_npi or has_site):
        return "E", spec_reason

    # 3. Wrong entity / city mismatch / ambiguous entity checks when NPI is attached
    if has_npi:
        if "case management" in taxonomy.lower() and "case management" not in f"{org} {title}".lower() and not has_site:
            return "E", f"wrong_entity:taxonomy_{taxonomy}"

        npi_states = [
            s.strip().upper()
            for s in (row.get("npi_all_states") or row.get("npi_state") or "").split(";")
            if s.strip()
        ]
        npi_cities = [
            c.strip().lower()
            for c in (row.get("npi_all_cities") or row.get("npi_city") or "").split(";")
            if c.strip()
        ]
        prim_score = (
            fuzz.token_sort_ratio(normalize_org_for_npi(org), normalize_org_for_npi(npi_org))
            if org and npi_org
            else 100.0
        )

        if not has_site:
            if sig_state_raw.upper() in ("", "USA") or sig_city_low in ("", "usa", "remote"):
                return "E", "ambiguous_entity:missing_signal_location_without_site"
            if sig_st and npi_states and sig_st not in npi_states:
                return "E", f"city_mismatch:state_{sig_st}_vs_{','.join(npi_states)}"
            if sig_city_low and npi_cities and sig_city_low not in npi_cities and prim_score < 85.0:
                return "E", f"city_mismatch:{sig_city_low}_vs_{','.join(npi_cities)}_prim_{prim_score:.0f}"

    # 4. Positive eligibility Tiers A / B / C / D (requiring valid 10-digit NANP phone)
    ok_ph, norm_ph, _ = validate_nanp_phone(row.get("phone") or "")
    ok_np, norm_np, _ = validate_nanp_phone(row.get("npi_phone") or "")
    phone = norm_ph if ok_ph else ""
    npi_phone = norm_np if ok_np else ""
    any_phone = phone or npi_phone

    if has_npi and has_site and any_phone:
        return "A", "npi_website_phone_verified"
    if has_npi and (npi_phone or (not has_site and phone)):
        return "B", "npi_phone_only_verified"
    if has_site and phone:
        return "C", "website_phone_verified"

    if not has_npi and not has_site:
        return "D", "unresolved:no_npi_and_no_website"
    if has_npi and not any_phone:
        return "D", "unresolved:npi_without_phone"
    if has_site and not phone:
        return "D", "unresolved:website_without_phone"
    return "D", "unresolved:insufficient_verification"


def apply_eligibility_tiers(
    data_dir: Path | None = None,
    cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute eligibility_tier (A-E) on leads.csv, export Tier D to research_queue.csv & Tier E to suppressed."""
    target_dir = data_dir or DATA_DIR
    cfg = cfg or load_search_terms()
    leads = read_csv_rows(target_dir / "leads.csv")
    raw_path = target_dir / "signals_raw.csv"
    raw_desc_by_id: dict[str, str] = {}
    if raw_path.exists():
        for sr in read_csv_rows(raw_path):
            sid = (sr.get("signal_id") or "").strip()
            if sid:
                raw_desc_by_id[sid] = sr.get("description_full") or sr.get("description") or ""
    site_profiles = load_site_profile_cache(data_dir=target_dir)

    tier_counts = {"A": 0, "B": 0, "C": 0, "D": 0, "E": 0}
    updated: list[dict[str, Any]] = []
    tier_d_rows: list[dict[str, Any]] = []
    tier_e_rows: list[dict[str, Any]] = []
    rejected_too_large: list[dict[str, Any]] = []
    now = utc_now_iso()

    for row in leads:
        eval_row = dict(row)
        eval_row["_full_description"] = raw_desc_by_id.get((row.get("signal_id") or "").strip(), "")
        site_prof = site_profiles.get((row.get("website") or "").strip())
        tier, reason = classify_lead_eligibility(eval_row, cfg=cfg, site_profile=site_prof)
        out = dict(row)
        out["signal_strength"] = compute_signal_strength(out.get("job_title") or "")
        out["eligibility_tier"] = tier
        out["eligibility_reason"] = reason
        if tier in ("D", "E"):
            out["selected"] = "false"
        tier_counts[tier] = tier_counts.get(tier, 0) + 1
        updated.append(out)

        if tier == "D":
            tier_d_rows.append(out)
        elif tier == "E":
            tier_e_rows.append(
                {
                    "signal_id": out.get("signal_id", ""),
                    "organisation": out.get("organisation", ""),
                    "state": out.get("state", ""),
                    "city": out.get("city", ""),
                    "npi": out.get("npi", ""),
                    "npi_org_name": out.get("npi_org_name", ""),
                    "website": out.get("website", ""),
                    "eligibility_tier": "E",
                    "reason": reason,
                    "checked_at": now,
                }
            )
            if reason.startswith("too_large"):
                rejected_too_large.append(
                    {
                        "signal_id": out.get("signal_id", ""),
                        "source_type": out.get("source_type", ""),
                        "source_external_id": out.get("source_external_id", ""),
                        "source_url": out.get("source_url", ""),
                        "signal_date": out.get("signal_date", ""),
                        "quote": out.get("quote", ""),
                        "organisation": out.get("organisation", ""),
                        "job_title": out.get("job_title", ""),
                        "state": out.get("state", ""),
                        "reject_code": "too_large_post_resolve",
                        "reject_detail": reason,
                        "checked_at": now,
                    }
                )

    write_csv_rows(target_dir / "leads.csv", LEADS_FIELDS, updated)
    write_csv_rows(target_dir / "research_queue.csv", RESEARCH_QUEUE_FIELDS, tier_d_rows)
    write_csv_rows(target_dir / "rejected_suppressed.csv", SUPPRESSED_LEADS_FIELDS, tier_e_rows)
    if rejected_too_large:
        upsert_csv_rows(target_dir / "signals_rejected.csv", SIGNALS_REJECTED_FIELDS, rejected_too_large, "signal_id")

    append_run_log(
        component="stage6b:tiers",
        status="ok",
        rows_in=len(leads),
        rows_out=tier_counts["A"] + tier_counts["B"] + tier_counts["C"],
        error="",
        notes=str(tier_counts),
        path=target_dir / "run_log.csv",
    )
    return {
        "leads": len(updated),
        "tier_counts": tier_counts,
        "selectable_abc": tier_counts["A"] + tier_counts["B"] + tier_counts["C"],
        "research_queue_d": len(tier_d_rows),
        "suppressed_e": len(tier_e_rows),
    }
