"""Stage 7a: Top-20 Balanced Lead Selection, Route Assignment, outreach_log.csv & call_sheet.csv."""
from __future__ import annotations

import csv
import os
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from src.common import (
    CALL_SHEET_FIELDS,
    DATA_DIR,
    LEADS_FIELDS,
    OUTREACH_DIR,
    OUTREACH_LOG_FIELDS,
    append_run_log,
    compute_signal_strength,
    load_env,
    load_search_terms,
    normalize_employer,
    read_csv_rows,
    validate_nanp_phone,
    write_csv_rows,
)
from src.pipeline.drafts import render_draft_text
from src.pipeline.resolve import to_state_abbr
from src.pipeline.tiers import ELIGIBLE_TIERS, apply_eligibility_tiers, classify_lead_eligibility

TARGET_SPECIALTIES = ("obgyn", "internal_medicine", "pain_management")
MAX_SELECTED = 20
PER_SPECIALTY_FLOOR = 5
MAX_PER_STATE = 2

# US state -> (standard timezone label, best morning calling window converted to IST UTC+05:30)
STATE_TIMEZONE_AND_IST = {
    "CT": ("EST", "20:00-22:30 IST (09:30-12:00 EST)"),
    "DC": ("EST", "20:00-22:30 IST (09:30-12:00 EST)"),
    "DE": ("EST", "20:00-22:30 IST (09:30-12:00 EST)"),
    "FL": ("EST", "20:00-22:30 IST (09:30-12:00 EST)"),
    "GA": ("EST", "20:00-22:30 IST (09:30-12:00 EST)"),
    "IN": ("EST", "20:00-22:30 IST (09:30-12:00 EST)"),
    "KY": ("EST", "20:00-22:30 IST (09:30-12:00 EST)"),
    "MA": ("EST", "20:00-22:30 IST (09:30-12:00 EST)"),
    "MD": ("EST", "20:00-22:30 IST (09:30-12:00 EST)"),
    "ME": ("EST", "20:00-22:30 IST (09:30-12:00 EST)"),
    "MI": ("EST", "20:00-22:30 IST (09:30-12:00 EST)"),
    "NC": ("EST", "20:00-22:30 IST (09:30-12:00 EST)"),
    "NH": ("EST", "20:00-22:30 IST (09:30-12:00 EST)"),
    "NJ": ("EST", "20:00-22:30 IST (09:30-12:00 EST)"),
    "NY": ("EST", "20:00-22:30 IST (09:30-12:00 EST)"),
    "OH": ("EST", "20:00-22:30 IST (09:30-12:00 EST)"),
    "PA": ("EST", "20:00-22:30 IST (09:30-12:00 EST)"),
    "RI": ("EST", "20:00-22:30 IST (09:30-12:00 EST)"),
    "SC": ("EST", "20:00-22:30 IST (09:30-12:00 EST)"),
    "VA": ("EST", "20:00-22:30 IST (09:30-12:00 EST)"),
    "VT": ("EST", "20:00-22:30 IST (09:30-12:00 EST)"),
    "WV": ("EST", "20:00-22:30 IST (09:30-12:00 EST)"),
    "AL": ("CST", "20:30-23:00 IST (09:00-11:30 CST)"),
    "AR": ("CST", "20:30-23:00 IST (09:00-11:30 CST)"),
    "IA": ("CST", "20:30-23:00 IST (09:00-11:30 CST)"),
    "IL": ("CST", "20:30-23:00 IST (09:00-11:30 CST)"),
    "KS": ("CST", "20:30-23:00 IST (09:00-11:30 CST)"),
    "LA": ("CST", "20:30-23:00 IST (09:00-11:30 CST)"),
    "MN": ("CST", "20:30-23:00 IST (09:00-11:30 CST)"),
    "MO": ("CST", "20:30-23:00 IST (09:00-11:30 CST)"),
    "MS": ("CST", "20:30-23:00 IST (09:00-11:30 CST)"),
    "ND": ("CST", "20:30-23:00 IST (09:00-11:30 CST)"),
    "NE": ("CST", "20:30-23:00 IST (09:00-11:30 CST)"),
    "OK": ("CST", "20:30-23:00 IST (09:00-11:30 CST)"),
    "SD": ("CST", "20:30-23:00 IST (09:00-11:30 CST)"),
    "TN": ("CST", "20:30-23:00 IST (09:00-11:30 CST)"),
    "TX": ("CST", "20:30-23:00 IST (09:00-11:30 CST)"),
    "WI": ("CST", "20:30-23:00 IST (09:00-11:30 CST)"),
    "AZ": ("MST", "21:00-23:30 IST (08:30-11:00 MST)"),
    "CO": ("MST", "21:00-23:30 IST (08:30-11:00 MST)"),
    "ID": ("MST", "21:00-23:30 IST (08:30-11:00 MST)"),
    "MT": ("MST", "21:00-23:30 IST (08:30-11:00 MST)"),
    "NM": ("MST", "21:00-23:30 IST (08:30-11:00 MST)"),
    "UT": ("MST", "21:00-23:30 IST (08:30-11:00 MST)"),
    "WY": ("MST", "21:00-23:30 IST (08:30-11:00 MST)"),
    "CA": ("PST", "22:00-00:00 IST (08:30-10:30 PST)"),
    "NV": ("PST", "22:00-00:00 IST (08:30-10:30 PST)"),
    "OR": ("PST", "22:00-00:00 IST (08:30-10:30 PST)"),
    "WA": ("PST", "22:00-00:00 IST (08:30-10:30 PST)"),
    "AK": ("AKST", "23:00-01:00 IST (08:30-10:30 AKST)"),
    "HI": ("HST", "00:30-02:30 IST (09:00-11:00 HST)"),
}


def timezone_and_ist_window(state: str) -> tuple[str, str]:
    abbr = to_state_abbr(state) or (state or "").strip().upper()
    return STATE_TIMEZONE_AND_IST.get(abbr, ("US-TZ", "20:30-23:00 IST"))


def assign_route(row: dict[str, Any]) -> str:
    """Determine strict outreach route per Stage 5, Stage 7 & Lead Eligibility Tiers."""
    hint = (row.get("channel_hint") or "").strip().lower()
    src_type = (row.get("source_type") or "").strip()
    tier = (row.get("eligibility_tier") or "").strip().upper()
    if hint == "reddit_only" or (src_type == "REDDIT-PAIN" and not (row.get("npi") or row.get("website"))):
        return "reddit_reply"
    if hint == "linkedin_only" or (src_type == "LINKEDIN-PAIN" and not (row.get("website") or row.get("phone"))):
        return "linkedin_reply"
    if tier == "B":
        return "phone"
    if tier == "C":
        if (row.get("phone") or "").strip():
            return "phone"
        return "contact_form"
    if (row.get("email_verdict") or "").strip().lower() == "valid" and (row.get("email") or "").strip():
        return "email"
    if (row.get("phone") or "").strip():
        return "phone"
    if (row.get("contact_form_url") or "").strip():
        return "contact_form"
    return "reddit_reply" if src_type == "REDDIT-PAIN" else ("linkedin_reply" if src_type == "LINKEDIN-PAIN" else "contact_form")


def _practice_key(row: dict[str, Any]) -> str:
    npi = (row.get("npi") or "").strip()
    if npi:
        return f"npi:{npi}"
    org = normalize_employer(row.get("organisation", ""))
    st = _norm_state(row)
    if org:
        return f"org:{org}|{st}"
    return f"id:{row.get('signal_id', '')}"


def _norm_state(row: dict[str, Any]) -> str:
    s = (row.get("state") or "").strip()
    if not s:
        return ""
    return to_state_abbr(s) or s.upper()


def select_top_leads(
    leads: list[dict[str, Any]],
    limit: int = MAX_SELECTED,
    cfg: dict[str, Any] | None = None,
    phone_only: bool = False,
) -> list[dict[str, Any]]:
    """Select top <=20 eligible (Tier A/B/C) leads honoring >=5/specialty, <=2/state, 1/practice."""
    cfg = cfg or load_search_terms()
    eligible: list[dict[str, Any]] = []
    for r in leads:
        if (r.get("band") or "").strip().lower() == "reject" or int(r.get("score") or 0) < 35:
            continue
        tier = (r.get("eligibility_tier") or "").strip().upper()
        if not tier:
            tier, _ = classify_lead_eligibility(r, cfg=cfg)
        if tier not in ELIGIBLE_TIERS:
            continue
        if phone_only:
            ok_ph, _, _ = validate_nanp_phone(r.get("phone") or "")
            if not ok_ph:
                continue
        eligible.append(r)
    eligible.sort(
        key=lambda r: (
            {"A": 0, "B": 1, "C": 2}.get((r.get("eligibility_tier") or "").strip().upper(), 9),
            0 if (r.get("signal_strength") or compute_signal_strength(r.get("job_title") or "")).strip().lower() == "strong" else 1,
            -int(r.get("score") or 0),
            -(int((r.get("signal_date") or "0000-00-00").replace("-", "")[:8]) if (r.get("signal_date") or "")[:4].isdigit() else 0),
            r.get("signal_id") or "",
        )
    )

    chosen: list[dict[str, Any]] = []
    chosen_ids: set[str] = set()
    used_practices: set[str] = set()
    used_org_states: set[str] = set()
    used_site_states: set[str] = set()
    used_phones: set[str] = set()
    state_counts: dict[str, int] = {}

    def _site_host(row: dict[str, Any]) -> str:
        s = (row.get("website") or "").strip().lower()
        return urlparse(s).netloc.lstrip("www.") if s else ""

    def _phone_digits(row: dict[str, Any]) -> str:
        digits = re.sub(r"\D", "", row.get("phone") or "")
        return digits[-10:] if len(digits) >= 10 else ""

    def can_pick(row: dict[str, Any]) -> bool:
        sid = row.get("signal_id") or ""
        if sid in chosen_ids:
            return False
        pk = _practice_key(row)
        if pk in used_practices:
            return False
        org = normalize_employer(row.get("organisation", ""))
        st = _norm_state(row)
        if org and f"{org}|{st}" in used_org_states:
            return False
        host = _site_host(row)
        if host and f"{host}|{st}" in used_site_states:
            return False
        ph = _phone_digits(row)
        if ph and ph in used_phones:
            return False
        if st and state_counts.get(st, 0) >= MAX_PER_STATE:
            return False
        return True

    def pick(row: dict[str, Any]) -> None:
        sid = row.get("signal_id") or ""
        chosen.append(row)
        chosen_ids.add(sid)
        used_practices.add(_practice_key(row))
        org = normalize_employer(row.get("organisation", ""))
        st = _norm_state(row)
        if org:
            used_org_states.add(f"{org}|{st}")
        host = _site_host(row)
        if host:
            used_site_states.add(f"{host}|{st}")
        ph = _phone_digits(row)
        if ph:
            used_phones.add(ph)
        if st:
            state_counts[st] = state_counts.get(st, 0) + 1

    # Pass 1: specialty balance within tier and signal_strength (never let lower-tier weak steal state slots from strong Tier A)
    spec_counts = {sp: 0 for sp in TARGET_SPECIALTIES}
    for t_band in ("A", "B", "C"):
        for s_band in ("strong", "weak"):
            for sp in TARGET_SPECIALTIES:
                for row in eligible:
                    if spec_counts[sp] >= PER_SPECIALTY_FLOOR or len(chosen) >= limit:
                        break
                    r_tier = (row.get("eligibility_tier") or "D").strip().upper()
                    r_str = (row.get("signal_strength") or compute_signal_strength(row.get("job_title") or "")).strip().lower()
                    if r_tier == t_band and r_str == s_band and (row.get("specialty") or "").strip().lower() == sp and can_pick(row):
                        pick(row)
                        spec_counts[sp] += 1

    # Pass 2: fill remaining slots in sorted order (tier -> strong -> score desc)
    for row in eligible:
        if len(chosen) >= limit:
            break
        if can_pick(row):
            pick(row)

    # Preserve tier -> strong-before-weak -> score desc -> freshness desc
    chosen.sort(
        key=lambda r: (
            {"A": 0, "B": 1, "C": 2}.get((r.get("eligibility_tier") or "").strip().upper(), 9),
            0 if (r.get("signal_strength") or compute_signal_strength(r.get("job_title") or "")).strip().lower() == "strong" else 1,
            -int(r.get("score") or 0),
            -(int((r.get("signal_date") or "0000-00-00").replace("-", "")[:8]) if (r.get("signal_date") or "")[:4].isdigit() else 0),
            r.get("signal_id") or "",
        )
    )
    return chosen


def run_selection(
    data_dir: Path | None = None,
    outreach_dir: Path | None = None,
    cfg: dict[str, Any] | None = None,
    phone_only: bool = True,
) -> dict[str, Any]:
    """Select top 20 Tier A/B/C leads, export Tier D research queue & Tier E suppressed, write logs & call_sheet."""
    load_env()
    target_data = data_dir or DATA_DIR
    target_outreach = outreach_dir or OUTREACH_DIR
    target_outreach.mkdir(parents=True, exist_ok=True)
    cfg = cfg or load_search_terms()

    tiers_res = apply_eligibility_tiers(data_dir=target_data, cfg=cfg)
    leads = read_csv_rows(target_data / "leads.csv")
    selected_rows = select_top_leads(leads, cfg=cfg, phone_only=phone_only)
    selected_map: dict[str, tuple[str, str, str]] = {}
    route_counts = {"email": 0, "phone": 0, "contact_form": 0, "reddit_reply": 0, "linkedin_reply": 0}
    sender_name = (os.getenv("SENDER_NAME") or "Rajesh").strip()
    postal_address = (os.getenv("POSTAL_ADDRESS") or "").strip()

    for idx, row in enumerate(selected_rows):
        sid = row["signal_id"]
        route = "phone" if phone_only else assign_route(row)
        angle = "A" if idx % 2 == 0 else "B"
        draft_ref = f"draft-{idx + 1:02d}-{route}-{angle}"
        selected_map[sid] = (route, angle, draft_ref)
        route_counts[route] = route_counts.get(route, 0) + 1

    # Update leads.csv cleanly
    updated_leads: list[dict[str, Any]] = []
    for row in leads:
        sid = row.get("signal_id") or ""
        if sid in selected_map:
            route, angle, draft_ref = selected_map[sid]
            row["selected"] = "true"
            row["route"] = route
            row["angle"] = angle
            row["draft_ref"] = draft_ref
        else:
            row["selected"] = "false"
            row["route"] = row.get("route", "")
            row["angle"] = row.get("angle", "")
            row["draft_ref"] = ""
        updated_leads.append(row)
    write_csv_rows(target_data / "leads.csv", LEADS_FIELDS, updated_leads)

    # Preserve existing human-entered (H) tracker columns on re-runs!
    existing_outreach = {
        r["signal_id"]: r for r in read_csv_rows(target_data / "outreach_log.csv") if r.get("signal_id")
    }
    human_cols = [c for c in OUTREACH_LOG_FIELDS if c.endswith("(H)")]

    outreach_rows: list[dict[str, Any]] = []
    call_sheet_rows: list[dict[str, Any]] = []
    for row in selected_rows:
        sid = row["signal_id"]
        route, angle, draft_ref = selected_map[sid]
        prev = existing_outreach.get(sid, {})
        rec = {
            "signal_id": sid,
            "organisation": row.get("organisation", ""),
            "specialty": row.get("specialty", ""),
            "state": row.get("state", ""),
            "signal_type": row.get("source_type", ""),
            "signal_date": row.get("signal_date", ""),
            "score": row.get("score", ""),
            "potential": row.get("band", ""),
            "route": route,
            "angle": angle,
            "contact_name": row.get("contact_name") or row.get("authorized_official_name") or "",
            "email": row.get("email", "") if route == "email" else "",
            "email_verdict": row.get("email_verdict", ""),
            "phone": row.get("phone", ""),
            "draft_ref": draft_ref,
        }
        for hc in human_cols:
            rec[hc] = prev.get(hc, "")
        outreach_rows.append(rec)

        if route == "phone" or ((row.get("phone") or "").strip() and (row.get("eligibility_tier") or "A") in ELIGIBLE_TIERS):
            tz_label, ist_win = timezone_and_ist_window(row.get("state", ""))
            opener = render_draft_text(row, "phone", angle, sender_name, postal_address)
            call_sheet_rows.append(
                {
                    "organisation": row.get("organisation", ""),
                    "specialty": row.get("specialty", ""),
                    "city": row.get("city", ""),
                    "state": row.get("state", ""),
                    "timezone": tz_label,
                    "best_local_call_window_ist": ist_win,
                    "phone": row.get("phone", ""),
                    "named_contact": row.get("contact_name") or row.get("authorized_official_name") or "",
                    "signal_job_title": row.get("job_title", ""),
                    "signal_strength": row.get("signal_strength") or compute_signal_strength(row.get("job_title") or ""),
                    "signal_type": row.get("source_type", ""),
                    "signal_date": row.get("signal_date", ""),
                    "verbatim_signal_quote": row.get("quote", ""),
                    "tier": row.get("eligibility_tier", ""),
                    "score": row.get("score", ""),
                    "angle": angle,
                    "opener_text": opener,
                }
            )

    write_csv_rows(target_data / "outreach_log.csv", OUTREACH_LOG_FIELDS, outreach_rows)

    with (target_outreach / "call_sheet.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=CALL_SHEET_FIELDS)
        w.writeheader()
        for r in call_sheet_rows:
            w.writerow(r)

    append_run_log(
        component="stage7:select",
        status="ok",
        rows_in=len(leads),
        rows_out=len(outreach_rows),
        error="",
        notes=f"{route_counts} | tiers={tiers_res['tier_counts']}",
        path=target_data / "run_log.csv",
    )
    return {
        "selected": len(outreach_rows),
        "routes": route_counts,
        "call_sheet": len(call_sheet_rows),
        "tier_counts": tiers_res["tier_counts"],
    }
