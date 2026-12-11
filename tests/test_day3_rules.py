"""Unit tests covering Day 3 fixes: post-resolve size, strict website matcher, quote boilerplate, clinical roles, direct contacts, dedupe, and review queue."""
from __future__ import annotations

import json
from datetime import date
from unittest.mock import MagicMock

from scripts.report import generate_report_a
from src.common import (
    LEADS_FIELDS,
    OUTREACH_LOG_FIELDS,
    SIGNALS_RAW_FIELDS,
    extract_verbatim_quote,
    load_search_terms,
    read_csv_rows,
    write_csv_rows,
)
from src.pipeline.contacts import _fetch_direct_then_jina, find_contacts_for_site
from src.pipeline.gate import evaluate_signal_row
from src.pipeline.resolve import (
    apply_post_resolve_filter,
    evaluate_website_candidate,
    is_too_large_post_resolve,
    pick_best_npi_match,
)
from src.pipeline.select import select_top_leads


def test_rule2_post_resolve_too_large_triggers(tmp_path):
    cfg = load_search_terms()
    leads = [
        {"signal_id": "s1", "organisation": "WashU Fertility Center", "npi_org_name": "", "taxonomy_description": "Clinic", "website": "https://fertility.wustl.edu/", "source_url": "https://u1", "signal_date": "2026-12-06", "quote": "q", "source_type": "JOB-RCM"},
        {"signal_id": "s2", "organisation": "Saint Luke Clinic", "npi_org_name": "BJC HEALTHCARE", "taxonomy_description": "Multi-specialty", "website": "https://stlukes.com/", "source_url": "https://u2", "signal_date": "2026-12-06", "quote": "q", "source_type": "JOB-RCM"},
        {"signal_id": "s3", "organisation": "Apex Regional Clinic", "npi_org_name": "APEX CLINIC", "taxonomy_description": "General Acute Care Hospital", "website": "https://apexclinic.com/", "source_url": "https://u3", "signal_date": "2026-12-06", "quote": "q", "source_type": "JOB-RCM"},
        {"signal_id": "s4", "organisation": "Sunshine Pain Center", "npi_org_name": "SUNSHINE PAIN PLLC", "taxonomy_description": "Pain Medicine", "website": "https://sunshinepain.com/", "source_url": "https://u4", "signal_date": "2026-12-06", "quote": "q", "source_type": "JOB-RCM"},
    ]
    write_csv_rows(tmp_path / "leads.csv", LEADS_FIELDS, leads)
    res = apply_post_resolve_filter(data_dir=tmp_path, cfg=cfg)
    assert res["rejected_post_resolve"] == 3
    assert res["kept"] == 1
    rej = read_csv_rows(tmp_path / "signals_rejected.csv")
    assert all(r["reject_code"] == "too_large_post_resolve" for r in rej)


def test_rule3_website_matcher_strict_denylist_tokens_and_location():
    # Denylisted ATS portal rejected cleanly
    ok_adp, r_adp = evaluate_website_candidate("https://workforcenow.adp.com/jobs", "Pinehurst Medical Clinic", city="Pinehurst", state="NC", html_text="<html></html>")
    assert not ok_adp and "denylisted_domain" in r_adp

    # Charity .org mismatch (she-rocks.org for Advanced GYN Solutions)
    ok_org, r_org = evaluate_website_candidate(
        "https://she-rocks.org/",
        "Advanced GYN Solutions",
        city="Wilmington",
        state="NC",
        html_text="<html><title>She ROCKS Ovarian Cancer Research</title><body>501(c)(3) Donate now in Wilmington NC</body></html>",
    )
    assert not ok_org and "charity_org_mismatch" in r_org

    # Insufficient tokens (<2 tokens in title/H1/domain)
    ok_tok, _ = evaluate_website_candidate(
        "https://randomsite.com/",
        "Grand Valley Medical Specialists",
        city="Grand Rapids",
        state="MI",
        html_text="<html><title>Grand Clinic</title><body>Grand Rapids MI</body></html>",
    )
    assert not ok_tok

    # Valid clinic website (>=2 tokens in title/H1/domain AND city/state on page)
    ok_good, _ = evaluate_website_candidate(
        "https://agapepain.com/",
        "Agape Pain Management",
        city="Albuquerque",
        state="NM",
        html_text="<html><title>Agape Pain Management</title><h1>Interventional Pain</h1><body>Serving Albuquerque, New Mexico</body></html>",
    )
    assert ok_good


def test_rule4_quote_boilerplate_skip_and_fallback():
    desc = (
        "Learn more about the benefits offered for this job. Pay range $20-$25/hr.\n"
        "Apply now at our portal. Equal opportunity employer.\n"
        "Responsible for working OB/GYN claim denials, CO-197 prior authorizations, and appeals."
    )
    q = extract_verbatim_quote(desc, keywords=["denial", "billing", "medical biller"], job_title="Denial Specialist")
    assert "benefits offered" not in q.lower()
    assert "denial" in q.lower()

    # Fallback: no sentence has role/pain keyword -> job title + first non-boilerplate sentence
    desc_no_kw = "Learn more about benefits offered.\nJoin a busy 6-physician clinic in Austin TX."
    q_fb = extract_verbatim_quote(desc_no_kw, keywords=["denial", "billing"], job_title="Revenue Cycle Specialist")
    assert q_fb == "Revenue Cycle Specialist: Join a busy 6-physician clinic in Austin TX."


def test_rule5_clinical_roles_and_billing_coordinator_exception():
    cfg = load_search_terms()
    ref = date(2026, 12, 8)
    bad = {
        "signal_id": "c1", "source_type": "JOB-RCM", "source_url": "https://example.com/1",
        "signal_date": "2026-12-06", "quote": "OB/GYN Ultrasound Technologist performing scans.",
        "organisation": "Care Clinic", "job_title": "OB/GYN Ultrasound Technologist", "specialty": "obgyn",
    }
    ok, code, _, _ = evaluate_signal_row(bad, cfg, ref_date=ref, verify_urls=False)
    assert not ok and code == "not_buyer"

    good_coord = {
        "signal_id": "c2", "source_type": "JOB-RCM", "source_url": "https://example.com/2",
        "signal_date": "2026-12-06", "quote": "Manage OB/GYN billing denials and coordination.",
        "organisation": "Women's Clinic", "job_title": "Billing Coordinator", "specialty": "obgyn",
    }
    ok2, _, _, _ = evaluate_signal_row(good_coord, cfg, ref_date=ref, verify_urls=False)
    assert ok2


def test_rule6_contacts_direct_http_primary_no_fail_on_402(monkeypatch):
    from src.common import RATE_LIMITER

    RATE_LIMITER.min_delay = 0.0
    sess = MagicMock()
    html_ok = MagicMock(
        status_code=200,
        text=(
            "<html><body><a href='mailto:billing@clinic.com'>Email</a> "
            "Career in Healthcare, Practice Manager "
            "Jane Smith, Practice Administrator (512) 555-0199</body></html>"
        ),
    )
    sess.get.return_value = html_ok
    res = find_contacts_for_site("https://clinic.example/", session=sess)
    assert "billing@clinic.com" in res["emails"]
    assert res["staff"] == [("Jane Smith", "Practice Administrator")]

    # Direct fails + Jina fallback returns 402 -> must not crash or raise
    fail_direct = MagicMock(status_code=403, text="")
    fail_jina_402 = MagicMock(status_code=402, text="Payment Required")
    sess2 = MagicMock()
    sess2.get.side_effect = [fail_direct, fail_jina_402]
    txt, mailtos, links, has_form = _fetch_direct_then_jina("https://blocked.example/", sess2)
    assert txt == "" and mailtos == []


def test_rule7_dedupe_practice_key_org_plus_state():
    leads = [
        {"signal_id": "1", "organisation": "Pelvic Rehab", "state": "TN", "website": "https://pelvicrehab.com/", "phone": "615-555-0100", "specialty": "obgyn", "score": "80", "band": "high"},
        {"signal_id": "2", "organisation": "Pelvic Rehab", "state": "TN", "npi": "999", "npi_phone": "615-555-0100", "phone": "615-555-0100", "specialty": "obgyn", "score": "75", "band": "high"},
        {"signal_id": "3", "organisation": "Pelvic Rehab", "state": "FL", "website": "https://pelvicrehab.com/", "phone": "813-555-0100", "specialty": "obgyn", "score": "74", "band": "high"},
        {"signal_id": "4", "organisation": "Bone and Joint Center, S.C.", "state": "Wisconsin", "website": "https://bonejoint.net/", "phone": "800.445.6442", "specialty": "pain_management", "score": "70", "band": "high"},
        {"signal_id": "5", "organisation": "Bone & Joint", "state": "WI", "website": "https://bonejoint.net/", "phone": "800.445.6442", "specialty": "pain_management", "score": "69", "band": "high"},
    ]
    chosen = select_top_leads(leads, limit=20)
    tn_chosen = [r for r in chosen if r["state"] == "TN"]
    wi_chosen = [r for r in chosen if r["state"] in ("Wisconsin", "WI")]
    assert len(tn_chosen) == 1  # Same practice in same state deduped cleanly
    assert len(wi_chosen) == 1  # Same site/phone under variant org names deduped cleanly
    assert len(chosen) == 3  # Distinct state & practice allowed


def test_rule8_report_a_includes_review_queue_samples(tmp_path):
    d = tmp_path / "data"
    rep = tmp_path / "reports"
    d.mkdir()
    write_csv_rows(d / "outreach_log.csv", OUTREACH_LOG_FIELDS, [])
    (d / "review_queue.csv").write_text(
        "signal_id,source_type,source_external_id,source_url,signal_date,quote,organisation,person,role,job_title,state,city,specialty,description_excerpt,channel_hint,collected_at,phi_risk,gate_checked_at,classification,confidence,buyer_role,pain_summary,urgency_words_found,reason,classified_at\n"
        "r1,JOB-RCM,e1,https://u,2026-12-06,Ambiguous role quote,Test Clinic,,,Surgical Coordinator,TX,Austin,obgyn,,,,false,,unclear,55,unknown,Unclear,,Not clear if billing,2026-12-07\n",
        encoding="utf-8",
    )
    md_p, _, _ = generate_report_a(data_dir=d, reports_dir=rep)
    txt = md_p.read_text(encoding="utf-8")
    assert "## 12. Review queue samples" in txt
    assert "Surgical Coordinator" in txt


def test_quote_divider_skip_and_npi_acronym_matching():
    # Divider-only lines like ==== must never be chosen as fallback quote
    desc = "====================\nSeeking an OB/GYN reimbursement coordinator in Austin."
    q = extract_verbatim_quote(desc, keywords=["nonexistent"], job_title="Coordinator")
    assert "====" not in q
    assert "reimbursement coordinator" in q.lower()

    # OB/GYN and P.A. punctuation differences match >= 85 in NPPES matching
    results = [
        {"number": "1427258912", "basic": {"organization_name": "WOMANKIND OB/GYN PA"}, "addresses": [{"city": "MCALLEN"}]},
        {"number": "1295607836", "basic": {"organization_name": "INTERMED, PA"}, "addresses": [{"city": "SOUTH PORTLAND"}]},
    ]
    m1, sc1 = pick_best_npi_match("Womankind OBGYN", "McAllen", results)
    assert m1 and m1["number"] == "1427258912" and sc1 >= 85.0
    m2, sc2 = pick_best_npi_match("InterMed, P.A.", "South Portland", results)
    assert m2 and m2["number"] == "1295607836" and sc2 >= 85.0

    cfg = load_search_terms()
    assert is_too_large_post_resolve({"organisation": "MedStar Health"}, cfg)[0]
    assert is_too_large_post_resolve({"organisation": "Baystate Health"}, cfg)[0]
    assert is_too_large_post_resolve({"organisation": "Mercy"}, cfg)[0]
    assert is_too_large_post_resolve({"organisation": "Summit Health"}, cfg)[0]
    assert is_too_large_post_resolve({"organisation": "Covenant Health"}, cfg)[0]
    assert is_too_large_post_resolve({"organisation": "Parkview Physicians Group - OB/GYN"}, cfg)[0]
    assert is_too_large_post_resolve({"organisation": "Health Clinic", "website": "https://www.citymd.net/"}, cfg)[0]
    assert not is_too_large_post_resolve({"organisation": "Summit Pain Management"}, cfg)[0]


def test_obgyn_slash_not_split_and_eligibility_tiers_a_to_e(tmp_path):
    from src.pipeline.drafts import run_draft_generator
    from src.pipeline.select import assign_route, run_selection
    from src.pipeline.tiers import classify_lead_eligibility

    # OB/GYN must never split into "GYN" and match "GYN LTD"
    bad_gyn = [{"number": "1497826804", "basic": {"organization_name": "GYN LTD"}, "addresses": [{"city": "RICHMOND"}]}]
    m, _ = pick_best_npi_match("Springfield Medical - OB/GYN", "Logansport", bad_gyn)
    assert m is None

    cfg = load_search_terms()
    row_a = {"signal_id": "ta", "organisation": "Agape Pain", "state": "NM", "city": "Las Cruces", "specialty": "pain_management", "npi": "111", "npi_org_name": "AGAPE PAIN", "npi_phone": "575-555-0100", "website": "https://agape.example/", "phone": "575-555-0100", "score": "80", "band": "high", "signal_date": "2026-12-06", "quote": "Hiring pain biller"}
    row_b = {"signal_id": "tb", "organisation": "Grand Valley Clinic", "state": "MI", "city": "Grand Rapids", "specialty": "internal_medicine", "npi": "222", "npi_org_name": "GRAND VALLEY CLINIC", "npi_phone": "616-555-0100", "npi_state": "MI", "npi_city": "GRAND RAPIDS", "website": "", "phone": "616-555-0100", "score": "75", "band": "high", "signal_date": "2026-12-06", "quote": "Hiring internal medicine biller"}
    row_c = {"signal_id": "tc", "organisation": "Fox Valley OBGYN", "state": "WI", "city": "Appleton", "specialty": "obgyn", "npi": "", "website": "https://foxvalleyobgyn.com/", "phone": "920-555-0100", "score": "70", "band": "high", "signal_date": "2026-12-06", "quote": "Hiring OBGYN biller"}
    row_d = {"signal_id": "td", "organisation": "Unresolved Practice", "state": "TX", "city": "Austin", "specialty": "obgyn", "npi": "", "website": "", "phone": "512-555-0199", "score": "90", "band": "priority", "signal_date": "2026-12-06", "quote": "Unresolved clinic"}
    row_e_cw = {"signal_id": "te1", "organisation": "commonwealth management", "state": "KY", "city": "Pikeville", "specialty": "pain_management", "npi": "1801308887", "npi_org_name": "COLUMBUS MEDICAL SERVICES, LLC", "npi_phone": "800-229-5116", "npi_state": "KY", "npi_city": "LEXINGTON", "taxonomy_description": "Case Management", "website": "", "phone": "800-229-5116", "score": "85", "band": "priority", "signal_date": "2026-12-06", "quote": "CW pain"}
    row_e_sh = {"signal_id": "te2", "organisation": "Summit Health", "state": "NJ", "city": "Florham Park", "specialty": "obgyn", "npi": "1881620425", "npi_org_name": "SUMMIT HEALTH", "npi_phone": "856-325-5800", "website": "https://www.summithealth.com/", "phone": "856-325-5800", "score": "90", "band": "priority", "signal_date": "2026-12-06", "quote": "Summit Health"}
    row_e_cm = {"signal_id": "te3", "organisation": "Local Clinic", "state": "FL", "city": "Miami", "specialty": "obgyn", "npi": "333", "npi_org_name": "DIFFERENT ENTITY DBA", "npi_phone": "305-555-0100", "npi_state": "OH", "npi_city": "CLEVELAND", "website": "", "phone": "305-555-0100", "score": "80", "band": "high", "signal_date": "2026-12-06", "quote": "Mismatch"}

    assert classify_lead_eligibility(row_a, cfg)[0] == "A"
    assert classify_lead_eligibility(row_b, cfg)[0] == "B"
    assert classify_lead_eligibility(row_c, cfg)[0] == "C"
    assert classify_lead_eligibility(row_d, cfg)[0] == "D"
    assert classify_lead_eligibility(row_e_cw, cfg)[0] == "E"
    assert classify_lead_eligibility(row_e_sh, cfg)[0] == "E"
    assert classify_lead_eligibility(row_e_cm, cfg)[0] == "E"

    data_d = tmp_path / "data"
    out_d = tmp_path / "outreach"
    data_d.mkdir()
    write_csv_rows(data_d / "leads.csv", LEADS_FIELDS, [row_a, row_b, row_c, row_d, row_e_cw, row_e_sh, row_e_cm])
    sel = run_selection(data_dir=data_d, outreach_dir=out_d, cfg=cfg)
    assert sel["selected"] == 3
    assert sel["tier_counts"] == {"A": 1, "B": 1, "C": 1, "D": 1, "E": 3}
    assert assign_route({**row_b, "eligibility_tier": "B", "email": "x@y.com", "email_verdict": "valid"}) == "phone"

    rq = read_csv_rows(data_d / "research_queue.csv")
    sup = read_csv_rows(data_d / "rejected_suppressed.csv")
    assert [r["signal_id"] for r in rq] == ["td"]
    assert {r["signal_id"] for r in sup} == {"te1", "te2", "te3"}

    dr = run_draft_generator(data_dir=data_d, outreach_dir=out_d, sender_name="Sender", postal_address="123 Main")
    assert dr["drafts"] == 3
    drafts_txt = (out_d / "drafts.md").read_text(encoding="utf-8")
    assert "Unresolved Practice" not in drafts_txt
    assert "Summit Health" not in drafts_txt
    assert "commonwealth management" not in drafts_txt

    cs_rows = read_csv_rows(out_d / "call_sheet.csv")
    assert len(cs_rows) == 3
    assert set(cs_rows[0].keys()) == {
        "organisation", "specialty", "city", "state", "timezone", "best_local_call_window_ist",
        "phone", "named_contact", "signal_job_title", "signal_strength", "signal_type", "signal_date", "verbatim_signal_quote",
        "tier", "score", "angle", "opener_text",
    }


def test_cleaning_pass_nanp_enterprise_actor_phi_and_call_sheet():
    from src.common import has_phi_risk, is_person_name_actor, validate_nanp_phone
    from src.pipeline.resolve import extract_enterprise_markers_from_text

    # 1a. NANP phone validation
    assert validate_nanp_phone("(904) 223-3321") == (True, "9042233321", "")
    assert validate_nanp_phone("800.445.6442") == (True, "8004456442", "")
    assert validate_nanp_phone("6668662081") == (False, "", "invalid_nanp")
    assert validate_nanp_phone("212-111-4567") == (False, "", "invalid_nanp")
    assert validate_nanp_phone("911-234-5678") == (False, "", "invalid_nanp")

    # 1b. Enterprise markers (>15 locations, >50 providers, ASC only with another marker)
    from src.pipeline.resolve import evaluate_enterprise_markers, normalize_org_for_npi
    from src.common import detect_specialty_bucket, is_hospital_or_too_large, is_staffing_agency

    assert "ambulatory_surgery" in extract_enterprise_markers_from_text("We operate 18 ambulatory surgery centers nationwide.")
    assert "18_locations" in extract_enterprise_markers_from_text("Serving 18 locations across Texas.")
    assert not evaluate_enterprise_markers({"enterprise_markers": "ambulatory surgery"})[0]
    assert not evaluate_enterprise_markers({"enterprise_markers": "14_locations"})[0]
    assert evaluate_enterprise_markers({"enterprise_markers": "ambulatory surgery; 18_locations"})[0]
    assert evaluate_enterprise_markers({"npi_location_count": "16"})[0]

    # 1c. Person name actor gate
    assert is_person_name_actor("Mack Coir")
    assert not is_person_name_actor("Bone & Joint")
    assert not is_person_name_actor("Agape Pain")
    assert not is_person_name_actor("Columbia University")
    assert not is_person_name_actor("Planned Parenthood")
    assert not is_person_name_actor("Ensource RCM")

    # Rule 1f + 2a + 2c + 2e checks
    cfg = load_search_terms()
    assert detect_specialty_bucket("Women's health pelvic floor female care clinic", cfg)[0] == ""
    assert detect_specialty_bucket("OB/GYN medical biller needed", cfg)[0] == "obgyn"
    assert detect_specialty_bucket("Clinic billing", cfg, taxonomy="Obstetrics & Gynecology")[0] == "obgyn"
    assert not is_staffing_agency("Every Womans Ob-gyn Llc", "Applications kept strictly confidential.", cfg)
    assert is_staffing_agency("Apex Recruiting", "Hiring on behalf of client clinic.", cfg)
    assert not is_hospital_or_too_large("CHOICES Center for Reproductive Health", "Must have hospital surgical privileges.", cfg)
    assert is_hospital_or_too_large("Memorial Hospital", "", cfg)
    assert normalize_org_for_npi("Southern OB/GYN Associates PC") == normalize_org_for_npi("SOUTHERN OB GYN ASSOCIATES P C")
    assert normalize_org_for_npi("Bone and Joint Center, S.C.") == normalize_org_for_npi("BONE AND JOINT CENTER SC")

    # 2. Value-only PHI check
    assert not has_phi_risk("Verify patient DOB, MRN, and member ID in Epic before scheduling.")
    assert has_phi_risk("Patient Name: John Doe DOB: 04/12/1982")
    assert has_phi_risk("Member ID: ABC123456 denied")


def test_provider_count_regex_boundaries():
    from src.pipeline.resolve import (
        evaluate_enterprise_markers,
        extract_enterprise_markers_from_text,
        find_provider_count_mentions,
    )

    # Required negatives
    assert find_provider_count_mentions("4411 Providers Way") == []
    assert find_provider_count_mentions("Visit us at 411 Providers Way, Suite 200") == []
    assert find_provider_count_mentions("(441) 1-providers") == []
    assert find_provider_count_mentions("Call 262-544-4411 Providers Services today") == []
    assert find_provider_count_mentions("In 2019 providers expanded telemedicine access") == []
    assert find_provider_count_mentions("2019 providers across clinic") == []
    assert extract_enterprise_markers_from_text("Pay Now My Chart 262-544-4411 Providers Services") == []
    assert not evaluate_enterprise_markers({"enterprise_markers": "4411_providers"})[0]

    # Required positive + valid phrasing
    assert find_provider_count_mentions("our 48 providers") == [48]
    assert find_provider_count_mentions("Over 65 physicians serve our clinic.") == [65]
    assert find_provider_count_mentions("Team of 120 clinicians") == [120]
    assert "65_providers" in extract_enterprise_markers_from_text("With over 65 physicians across Florida")


def test_sprint_fixes_imaging_leaks_and_tiers(tmp_path):
    from datetime import date
    from src.common import (
        SIGNALS_ACCEPTED_FIELDS,
        SIGNALS_REJECTED_FIELDS,
        detect_specialty_bucket,
        is_billing_company,
        is_staffing_agency,
        load_search_terms,
        read_csv_rows,
        write_csv_rows,
    )
    from src.pipeline.gate import audit_and_purge_accepted_leaks, evaluate_signal_row
    from src.pipeline.tiers import classify_lead_eligibility

    cfg = load_search_terms()
    # 1. Imaging / radiology / mammography must never tag obgyn
    assert detect_specialty_bucket("Women's Imaging Specialists medical biller mammography", cfg)[0] == ""
    assert detect_specialty_bucket("Women's Health Radiology Center billing", cfg)[0] == ""
    assert detect_specialty_bucket("OB/GYN practice billing denials", cfg)[0] == "obgyn"
    tier_img, reason_img = classify_lead_eligibility(
        {"organisation": "Women's Imaging Specialists", "specialty": "obgyn", "state": "GA", "website": "https://wis.com/", "phone": "4045551234"},
        cfg=cfg,
    )
    assert tier_img == "E" and "specialty_mismatch:imaging_center" in reason_img

    # 2. Boomerang Healthcare, Greater Baden (FQHC), and OnPoint Medical Group -> Tier E
    t_b, r_b = classify_lead_eligibility(
        {"organisation": "Integrated Pain Management Medical Group", "specialty": "pain_management", "state": "CA", "city": "Walnut Creek", "npi": "1922198779", "npi_phone": "9255551234"},
        cfg=cfg,
    )
    assert t_b == "E" and "boomerang" in r_b
    t_gb, r_gb = classify_lead_eligibility(
        {"organisation": "Greater Baden Medical Services, Inc.", "specialty": "obgyn", "state": "MD", "job_title": "Data Analyst", "npi": "1234567890", "npi_phone": "3015551234"},
        cfg=cfg,
    )
    assert t_gb == "E" and r_gb == "fqhc"
    t_op, _ = classify_lead_eligibility(
        {"organisation": "OnPoint Medical Group", "specialty": "obgyn", "state": "CO", "npi": "1699360313", "npi_phone": "3035551234"},
        cfg=cfg,
    )
    assert t_op == "E"

    # 3. Billing/staffing leak guard + audit_and_purge_accepted_leaks
    assert is_billing_company("Gebbs Healthcare Solutions Inc", "GeBBS is a leading provider of Revenue Cycle Management (RCM) services.", cfg)
    assert is_billing_company("Healthcare Coding & Consulting Services", "provider of Health Information Management coding, auditing, and consulting services.", cfg)
    assert is_staffing_agency("Next Move Healthcare", "Medical Billing Specialist", cfg)

    ok_img, code_img, _, _ = evaluate_signal_row(
        {
            "signal_id": "img1",
            "source_type": "JOB-RCM",
            "source_url": "https://indeed.com/viewjob?jk=img1",
            "signal_date": "2026-12-08",
            "quote": "Women's Imaging Specialists seeking Medical Biller for claims.",
            "organisation": "Women's Imaging Specialists",
            "job_title": "Medical Biller",
            "state": "GA",
            "description_excerpt": "Women's Imaging Specialists mammography center biller",
        },
        cfg=cfg,
        ref_date=date(2026, 12, 9),
        verify_urls=False,
    )
    assert not ok_img and code_img == "specialty_unconfirmed"

    write_csv_rows(
        tmp_path / "signals_accepted.csv",
        SIGNALS_ACCEPTED_FIELDS,
        [
            {"signal_id": "g1", "source_type": "JOB-RCM", "source_url": "https://u/g1", "signal_date": "2026-12-08", "quote": "q", "organisation": "Gebbs Healthcare Solutions Inc", "job_title": "ProFee Coder", "state": "NY", "description_excerpt": "GeBBS Healthcare Solutions is a leading provider of Revenue Cycle Management (RCM) and Risk Adjustment services.", "specialty": "internal_medicine", "gate_checked_at": "2026-12-09T14:00:00Z"},
            {"signal_id": "h1", "source_type": "JOB-RCM", "source_url": "https://u/h1", "signal_date": "2026-12-08", "quote": "q", "organisation": "Healthcare Coding & Consulting Services", "job_title": "Coder", "state": "TX", "description_excerpt": "provider of Health Information Management (HIM) coding, auditing, and consulting services.", "specialty": "pain_management", "gate_checked_at": "2026-12-09T14:00:00Z"},
            {"signal_id": "n1", "source_type": "JOB-RCM", "source_url": "https://u/n1", "signal_date": "2026-12-08", "quote": "q", "organisation": "Next Move Healthcare", "job_title": "Medical Billing Specialist", "state": "GA", "description_excerpt": "Atlanta billing role", "specialty": "obgyn", "gate_checked_at": "2026-12-09T14:00:00Z"},
            {"signal_id": "c1", "source_type": "JOB-RCM", "source_url": "https://u/c1", "signal_date": "2026-12-08", "quote": "q", "organisation": "Summit Pain Management", "job_title": "CPC", "state": "IN", "description_excerpt": "Busy pain management clinic in Fort Wayne", "specialty": "pain_management", "gate_checked_at": "2026-12-09T14:00:00Z"},
        ],
    )
    write_csv_rows(tmp_path / "signals_rejected.csv", SIGNALS_REJECTED_FIELDS, [])
    purge = audit_and_purge_accepted_leaks(data_dir=tmp_path, cfg=cfg)
    assert purge["moved_billing_company"] == 2
    assert purge["moved_staffing_agency"] == 1
    assert len(read_csv_rows(tmp_path / "signals_accepted.csv")) == 1
    assert len(read_csv_rows(tmp_path / "billing_companies.csv")) == 2
    rej_codes = {r["signal_id"]: r["reject_code"] for r in read_csv_rows(tmp_path / "signals_rejected.csv")}
    assert rej_codes == {"g1": "billing_company", "h1": "billing_company", "n1": "staffing_agency"}


def test_pool_wide_specialty_verification_and_signal_strength(tmp_path):
    from src.common import LEADS_FIELDS, compute_signal_strength, load_search_terms, read_csv_rows, write_csv_rows
    from src.pipeline.select import select_top_leads
    from src.pipeline.tiers import classify_lead_eligibility, confirm_lead_specialty

    cfg = load_search_terms()

    # Fix 1 negatives: non-target clinical specialties & facilities -> Tier E specialty_mismatch:*
    assert classify_lead_eligibility(
        {"organisation": "Orthopedic Associates of Lancaster, LTD", "state": "PA", "city": "Lancaster", "npi": "1", "npi_phone": "7175551234", "taxonomy_description": "Orthopaedic Surgery", "job_title": "Call Center Representative", "description_excerpt": "expert orthopedic care across Central PA"},
        cfg=cfg,
    ) == ("E", "specialty_mismatch:orthopaedics")
    assert classify_lead_eligibility(
        {"organisation": "Lebanon Center for Outpatient Surgery", "npi": "2", "npi_phone": "6035551234", "taxonomy_description": "Clinic/Center, Ambulatory Surgical", "job_title": "Business Office Supervisor"},
        cfg=cfg,
    ) == ("E", "specialty_mismatch:surgery_center_asc")
    assert classify_lead_eligibility(
        {"organisation": "Robert C. Byrd Clinic", "npi": "3", "npi_org_name": "WEST VIRGINIA SCHOOL OF OSTEOPATHIC MEDICINE CLINIC INC", "npi_phone": "3045551234", "taxonomy_description": "Clinic/Center, Rural Health", "job_title": "Billing Coordinator"},
        cfg=cfg,
    ) == ("E", "specialty_mismatch:rural_health_academic")
    assert classify_lead_eligibility(
        {"organisation": "After Hours Urgent Care", "npi": "4", "npi_phone": "7065551234", "taxonomy_description": "Clinic/Center, Urgent Care", "job_title": "Medical Biller/Coder"},
        cfg=cfg,
    ) == ("E", "specialty_mismatch:urgent_care")
    assert classify_lead_eligibility(
        {"organisation": "HRC Fertility", "npi": "5", "npi_phone": "6265551234", "taxonomy_description": "Clinical Medical Laboratory", "website": "https://www.hrcfertility.com/", "phone": "6265551234", "job_title": "Financial Care Specialist"},
        cfg=cfg,
        site_profile={"title": "HRC Fertility", "h1": "Fertility Clinics Serving SoCal", "services_text": "Egg freezing and IVF"},
    ) == ("E", "specialty_mismatch:fertility_ivf")
    assert classify_lead_eligibility(
        {"organisation": "Greater Lawrence Family Health Center", "npi": "6", "npi_phone": "9785551234", "taxonomy_description": "Pharmacy, Community/Retail Pharmacy", "job_title": "Patient Service Representative"},
        cfg=cfg,
    ) == ("E", "specialty_mismatch:fqhc_community_health")

    # Fix 1 positives: Bone & Joint (Title/H1 confirms Pain Management), PedIM (NPI taxonomy Internal Medicine), Coastal Health (Website Spine & Pain)
    assert classify_lead_eligibility(
        {"organisation": "Bone & Joint", "website": "https://bonejoint.net/", "phone": "7155551234", "job_title": "Accounts Receivable Specialist", "state": "WI", "city": "Wausau"},
        cfg=cfg,
        site_profile={"title": "Home - Bone & Joint", "h1": "Central Wisconsin's Orthopedic and Pain Management Specialists", "services_text": "Pain Management"},
    )[0] == "C"
    assert classify_lead_eligibility(
        {"organisation": "PedIM Healthcare", "npi": "7", "npi_phone": "3525551234", "taxonomy_description": "Internal Medicine", "website": "https://www.pedimhealthcare.com/", "phone": "3525551234", "job_title": "Medical Billing Specialist"},
        cfg=cfg,
    )[0] == "A"
    ok_spec, bkt, _ = confirm_lead_specialty(
        {"organisation": "Coastal Health", "job_title": "Certified Medical Coder", "website": "https://coastalhealth.com/"},
        cfg=cfg,
        site_profile={"title": "Spine & Pain - Coastal Health", "h1": "Spine & Pain", "services_text": "Interventional Pain Management"},
    )
    assert ok_spec and bkt == "pain_management"
    # Word-boundary guard: 'long-term career' must never false-trigger 'long-term care' / skilled_nursing
    assert classify_lead_eligibility(
        {"organisation": "Lovely OB/GYN", "state": "GA", "city": "Lawrenceville", "website": "https://www.lovelyobgyn.com/", "phone": "6784308144", "job_title": "Medical Front Desk Receptionist", "description_excerpt": "building a long-term career in healthcare verifying insurance and prior auth"},
        cfg=cfg,
        site_profile={"title": "Lovely OBGYN | Obstetrician & Gynecologist", "h1": "Welcome to Lovely OBGYN", "services_text": "Obstetrics Gynecology"},
    )[0] == "C"

    # Fix 3: signal_strength + strong before weak within same tier + 1 per practice
    assert compute_signal_strength("Medical Billing Specialist") == "strong"
    assert compute_signal_strength("Prior Authorization Liaison") == "strong"
    assert compute_signal_strength("Insurance Verification Coordinator") == "strong"
    assert compute_signal_strength("Payment Posting Specialist") == "strong"
    assert compute_signal_strength("Front Desk Receptionist") == "weak"

    pool = [
        {"signal_id": "w1", "organisation": "Clinic Alpha", "specialty": "pain_management", "state": "FL", "city": "Tampa", "npi": "101", "website": "https://a.example/", "phone": "8135551111", "job_title": "Front Desk Receptionist", "score": "85", "band": "priority", "eligibility_tier": "A", "signal_strength": "weak", "signal_date": "2026-12-09"},
        {"signal_id": "s1", "organisation": "Clinic Beta", "specialty": "pain_management", "state": "TX", "city": "Austin", "npi": "102", "website": "https://b.example/", "phone": "5125551111", "job_title": "Medical Biller", "score": "65", "band": "priority", "eligibility_tier": "A", "signal_strength": "strong", "signal_date": "2026-12-08"},
        {"signal_id": "s2", "organisation": "Clinic Beta", "specialty": "pain_management", "state": "TX", "city": "Austin", "npi": "102", "website": "https://b.example/", "phone": "5125551111", "job_title": "Accounts Receivable Specialist", "score": "64", "band": "priority", "eligibility_tier": "A", "signal_strength": "strong", "signal_date": "2026-12-08"},
        {"signal_id": "b1", "organisation": "Clinic Gamma", "specialty": "obgyn", "state": "PA", "city": "York", "npi": "103", "website": "", "phone": "7175551111", "job_title": "Prior Authorization Specialist", "score": "90", "band": "priority", "eligibility_tier": "B", "signal_strength": "strong", "signal_date": "2026-12-09"},
    ]
    top = select_top_leads(pool, limit=10, cfg=cfg)
    assert [r["signal_id"] for r in top] == ["s1", "w1", "b1"]  # s2 dropped by 1-per-practice; s1 (A strong) before w1 (A weak) before b1 (B strong)
