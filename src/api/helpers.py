"""Shared API serializers, plain-English mappers, drill-down builders, and CSV sync helpers."""
from __future__ import annotations

import os
import re
from datetime import datetime, time as dt_time, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import Engine, func, select

from src.common import DATA_DIR, LEADS_FIELDS, OUTREACH_LOG_FIELDS, compute_signal_strength, read_csv_rows, write_csv_rows
from src.db.importer import H_COLUMN_MAP
from src.crm.tenancy import resolve_request_tenant
from src.db.labels import human_reason_label, human_score_reason_label, human_tier_label, signal_strength_label
from src.db.schema import DEFAULT_TENANT_ID, app_settings, call_sheet, lead_events, leads, outreach_log
from src.jobs.tracking import get_app_setting
from src.pipeline.resolve import to_state_abbr
from src.pipeline.select import STATE_TIMEZONE_AND_IST

IST_TZ = ZoneInfo("Asia/Kolkata")

_KEEP_UPPER_WORDS: frozenset[str] = frozenset({
    "LLC", "PLLC", "PA", "PC", "SC", "PLC", "LP", "LLP", "MD", "DO", "DPM", "DDS", "DMD",
    "NP", "RN", "LPN", "OB", "GYN", "OBGYN", "OB/GYN", "RCM", "AR", "IMPB", "MANA", "HCA",
    "BJC", "EVMS", "US", "USA", "NW", "NE", "SW", "SE", "II", "III", "IV", "VI", "ER",
    "ASC", "FQHC", "CPC", "HR", "IVF", "ENT", "GI", "MRI", "CT", "PT", "OT", "ID", "TX",
})

_LOWER_CONNECTIVES: frozenset[str] = frozenset({"AND", "OF", "IN", "AT", "FOR", "THE", "TO", "OR", "BY", "WITH"})
_DOTTED_ACRONYM_RE = re.compile(r"^([A-Za-z]\.){2,}[,]?$")


def _title_subtoken(sub: str, *, is_first: bool, was_all_upper: bool = True) -> str:
    if not sub:
        return ""
    m = re.match(r"^([^A-Za-z0-9]*)(.*?)([^A-Za-z0-9]*)$", sub)
    if not m:
        return sub
    lead, core, trail = m.groups()
    if not core:
        return sub
    up = core.upper()
    if up in _LOWER_CONNECTIVES and not is_first:
        return f"{lead}{up.lower()}{trail}"
    if _DOTTED_ACRONYM_RE.match(core + ("," if trail == "," else "")):
        return f"{lead}{up}{trail}"
    if (was_all_upper and up in _KEEP_UPPER_WORDS) or up in {"LLC", "PLLC", "PA", "PC", "SC", "PLC", "LP", "LLP", "MD", "DO", "OB/GYN", "OBGYN", "CPC"}:
        return f"{lead}{up}{trail}"
    if up == "INC":
        return f"{lead}Inc{trail}"
    if up.startswith("MC") and len(up) >= 5 and up[2:].isalpha():
        return f"{lead}Mc{up[2:].capitalize()}{trail}"
    return f"{lead}{up.capitalize()}{trail}"


def smart_display_text(val: Any, *, is_city: bool = False) -> str:
    """Normalize shouting ALL-CAPS or all-lowercase strings while keeping acronyms and mixed case intact."""
    raw = str(val or "").strip()
    if not raw:
        return ""
    alphas = [c for c in raw if c.isalpha()]
    if not alphas:
        return raw
    is_all_upper = all(c.isupper() for c in alphas)
    is_all_lower = all(c.islower() for c in alphas)
    if not (is_all_upper or is_all_lower):
        return raw
    if not ((is_city and len(alphas) >= 3) or len(alphas) >= 5):
        return raw

    words = raw.split()
    out_words: list[str] = []
    for idx, w in enumerate(words):
        up_clean = w.strip(".,;:()").upper()
        if (is_all_upper and up_clean in _KEEP_UPPER_WORDS) or _DOTTED_ACRONYM_RE.match(w.strip(";:()")):
            if not (up_clean in _LOWER_CONNECTIVES and idx > 0):
                out_words.append(w)
                continue
        if "/" in w:
            parts = w.split("/")
            if is_all_upper and w.upper().strip(".,()") in _KEEP_UPPER_WORDS:
                out_words.append(w)
            else:
                out_words.append("/".join(_title_subtoken(p, is_first=(idx == 0 and j == 0), was_all_upper=is_all_upper) for j, p in enumerate(parts)))
        elif "-" in w:
            parts = w.split("-")
            out_words.append("-".join(_title_subtoken(p, is_first=(idx == 0 and j == 0), was_all_upper=is_all_upper) for j, p in enumerate(parts)))
        else:
            out_words.append(_title_subtoken(w, is_first=(idx == 0), was_all_upper=is_all_upper))
    return " ".join(out_words)


def clean_quote_for_display(text: Any) -> str:
    """Strip inline Markdown emphasis markers so stored excerpts read cleanly in UI copy."""
    clean = str(text or "").strip()
    if not clean:
        return ""
    clean = re.sub(r"\*\*|__|~~|`", "", clean)
    clean = re.sub(r"\s{2,}", " ", clean)
    return clean.strip()


def humanize_timeline_summary(summary: str) -> str:
    """Replace internal codes (JOB-RCM, active_hiring_need, tier B, draft-01-phone-A) with plain English."""
    s = str(summary or "").strip()
    if not s:
        return ""
    s = re.sub(r"\(draft-\d+-phone-([AB])\)", r"(Angle \1 script)", s, flags=re.I)
    s = re.sub(r"\(draft-\d+-email-([AB])\)", r"(Angle \1 email script)", s, flags=re.I)
    s = re.sub(r"\bJOB-RCM\b", "job posting signal", s)
    s = re.sub(r"\bREDDIT-PAIN\b", "Reddit community signal", s)
    s = re.sub(r"\bLINKEDIN-PAIN\b", "LinkedIn signal", s)
    s = re.sub(r"\bactive_hiring_need\b", "active billing hiring need", s)
    for t_code in ("A", "B", "C", "D", "E"):
        s = re.sub(rf"\btier\s+{t_code}\b", human_tier_label(t_code), s, flags=re.I)
    s = s.replace(" (excluded))", ")")
    return s


_JOB_NAME_LABELS: dict[str, str] = {
    "health_check": "System health check",
    "collect_signals": "Collect new signals",
    "collect:adzuna": "Collect Adzuna job board",
    "collect:jobspy": "Collect Public job boards (Indeed)",
    "collect:reddit": "Collect Reddit community",
    "collect:manual": "Import manual signals",
    "process_pipeline": "Check and score leads",
    "stage1:gate": "Screen raw signals",
    "stage2:classify": "Classify billing need",
    "stage3:resolve": "Verify clinic identity",
    "stage4:contacts": "Check clinic websites",
    "stage5:verify": "Check email deliverability",
    "stage6:score": "Score leads",
    "stage7:select": "Build call list",
    "stage8:drafts": "Prepare outreach scripts",
    "build_call_list": "Build next call list",
    "morning_digest": "Morning summary",
    "reply_reader": "Reply reader",
    "weekly_learning_report": "Weekly learning report",
}


def humanize_job_name(job_name: str) -> str:
    k = str(job_name or "").strip()
    if not k:
        return "Background task"
    if k in _JOB_NAME_LABELS:
        return _JOB_NAME_LABELS[k]
    return k.replace("_", " ").replace(":", " ").strip().capitalize()


def humanize_trigger_type(trigger_type: str) -> str:
    k = str(trigger_type or "").strip().lower()
    if k == "startup_catchup":
        return "Startup check"
    if k == "scheduled":
        return "Scheduled"
    if k == "manual":
        return "Manual run"
    return k.replace("_", " ").capitalize() or "Scheduled"


def format_duration_human(duration_ms: Any) -> str:
    try:
        ms = int(duration_ms or 0)
    except (TypeError, ValueError):
        return ""
    if ms <= 0:
        return ""
    if ms < 1000:
        return "< 1s"
    secs = round(ms / 1000)
    if secs < 60:
        return f"{secs}s"
    mins, rem = divmod(secs, 60)
    if mins < 60:
        return f"{mins}m {rem}s" if rem else f"{mins}m"
    hrs, rem_m = divmod(mins, 60)
    return f"{hrs}h {rem_m}m" if rem_m else f"{hrs}h"


def humanize_health_note(note: str) -> str:
    s = str(note or "").strip()
    if not s:
        return ""
    low = s.lower()
    if "reddit_client" in low or "oauth" in low or "fallback disabled" in low or ".env" in low:
        return "Not connected yet: Reddit keys have not been added (optional manual links only)."
    s = re.sub(r"\bJobSpy\b", "Public job boards", s, flags=re.I)
    return s


def _replace_indefinite_article(match: re.Match[str]) -> str:
    prefix = match.group(1)
    next_word = match.group(2)
    clean = next_word.lower().strip(".,:/()-")
    use_an = False
    if clean in {"rcm", "hr", "mri", "rn", "lpn", "np", "pa"}:
        use_an = True
    elif not clean.startswith(("uni", "uro", "eu", "use", "usu", "util")) and clean[:1] in {"a", "e", "i", "o", "u"}:
        use_an = True
    return f"{prefix} {'an' if use_an else 'a'} {next_word}"


def fix_opener_text(text: str, *, org_raw: str = "", org_display: str = "") -> str:
    """Apply clean casing for stored ALL-CAPS org names and fix a/an grammar before job titles."""
    out = str(text or "")
    if org_raw and org_display and org_raw != org_display and org_raw in out:
        out = out.replace(org_raw, org_display)
    out = re.sub(r"\b(is hiring)\s+a\s+([A-Za-z0-9/&-]+)", _replace_indefinite_article, out)
    return out

STATE_IANA_TZ: dict[str, str] = {
    "CT": "America/New_York", "DC": "America/New_York", "DE": "America/New_York", "FL": "America/New_York",
    "GA": "America/New_York", "IN": "America/Indiana/Indianapolis", "KY": "America/New_York", "MA": "America/New_York",
    "MD": "America/New_York", "ME": "America/New_York", "MI": "America/Detroit", "NC": "America/New_York",
    "NH": "America/New_York", "NJ": "America/New_York", "NY": "America/New_York", "OH": "America/New_York",
    "PA": "America/New_York", "RI": "America/New_York", "SC": "America/New_York", "VA": "America/New_York",
    "VT": "America/New_York", "WV": "America/New_York",
    "AL": "America/Chicago", "AR": "America/Chicago", "IA": "America/Chicago", "IL": "America/Chicago",
    "KS": "America/Chicago", "LA": "America/Chicago", "MN": "America/Chicago", "MO": "America/Chicago",
    "MS": "America/Chicago", "ND": "America/Chicago", "NE": "America/Chicago", "OK": "America/Chicago",
    "SD": "America/Chicago", "TN": "America/Chicago", "TX": "America/Chicago", "WI": "America/Chicago",
    "AZ": "America/Phoenix", "CO": "America/Denver", "ID": "America/Boise", "MT": "America/Denver",
    "NM": "America/Denver", "UT": "America/Denver", "WY": "America/Denver",
    "CA": "America/Los_Angeles", "NV": "America/Los_Angeles", "OR": "America/Los_Angeles", "WA": "America/Los_Angeles",
    "AK": "America/Anchorage", "HI": "Pacific/Honolulu",
}

SPECIALTY_LABELS: dict[str, str] = {
    "obgyn": "OB-GYN & Women's Health",
    "internal_medicine": "Internal Medicine",
    "pain_management": "Pain Management",
}

STAGE_LABELS: dict[str, str] = {
    "new": "New signal",
    "ready": "Ready to contact",
    "queued": "Queued in call list",
    "research": "Needs research",
    "excluded": "Excluded",
    "callback_due": "Callback scheduled",
    "waiting_reply": "Waiting for reply",
    "hot": "Hot lead",
    "meeting_booked": "Meeting booked",
    "won": "Client won",
    "lost": "Not interested / lost",
}

SIGNAL_TYPE_LABELS: dict[str, str] = {
    "JOB-RCM": "Hiring for billing or denials help",
    "REDDIT-PAIN": "Posted publicly about billing or claim pain",
    "LINKEDIN-PAIN": "Mentioned billing or denial challenges",
}

GLOSSARY_ITEMS: list[dict[str, str]] = [
    {"term": "Signal", "definition": "A public clue showing a medical practice may need help with denied claims or billing, such as hiring a medical biller."},
    {"term": "Tier", "definition": "How confident we are in the practice's contact details (Fully verified, Phone verified, Website verified, Needs research, or Excluded)."},
    {"term": "NPI", "definition": "The National Provider Identifier registry run by Medicare that confirms an independent practice's legal name, specialty, and phone."},
    {"term": "Catch-all", "definition": "An email domain that accepts every address without confirming whether the person's inbox exists."},
    {"term": "Suppression", "definition": "A permanent block stopping any future call, email, or message to a practice or contact."},
    {"term": "Dead letter", "definition": "A background task step that failed after retries and waits in System health for retry or resolution."},
]

SCREEN_HELP: dict[str, dict[str, str]] = {
    "today": {"title": "Today", "summary": "Shows whether the system is healthy, any leads or issues needing your attention, the 7-day lead funnel, tonight's call count, and the live status of each outreach channel."},
    "leads": {"title": "Leads", "summary": "Search and filter every practice the system found, why each qualified, how confident we are in its contact details, and what happens next."},
    "lead_detail": {"title": "Lead story", "summary": "Shows the exact public quote that created this lead, why it scored as it did, how we verified the practice, every timeline event, and quick actions."},
    "calls": {"title": "Call desk", "summary": "Presents tonight's prioritized call list grouped by US time zone with live local open/closed badges, personalised scripts, and one-click outcome logging."},
    "opportunities": {"title": "Hot leads", "summary": "Tracks every practice that showed interest, asked a question, referred you, or booked a meeting, and enforces the 2-client pilot stop limit."},
    "health": {"title": "System health", "summary": "Reports live status and daily quota usage for every source, background job timings, failed items needing attention, credential presence, and guard rails."},
    "settings": {"title": "Settings", "summary": "Lets you adjust daily collection and call-list limits, morning digest, call-list activation, excluded organisations, and your sender identity."},
}


def specialty_label(code: str) -> str:
    k = (code or "").strip().lower()
    return SPECIALTY_LABELS.get(k, k.replace("_", " ").title() if k else "Medical Practice")


def stage_label(code: str) -> str:
    k = (code or "").strip().lower()
    return STAGE_LABELS.get(k, k.replace("_", " ").capitalize() if k else "New")


def signal_type_label(code: str) -> str:
    k = (code or "").strip().upper()
    return SIGNAL_TYPE_LABELS.get(k, "Public buying signal")


def parse_score_reasons(raw: str) -> list[str]:
    txt = (raw or "").strip()
    if not txt:
        return []
    parts = [p.strip() for p in re.split(r"[;|]\s*", txt) if p.strip()]
    out: list[str] = []
    for p in parts:
        m = re.match(r"^\+?(-?\d+)\s+(.+)$", p)
        if m:
            sign = "+" if int(m.group(1)) > 0 else ""
            raw_key = m.group(2).strip()
            lbl = human_score_reason_label(raw_key) if "_" in raw_key and " " not in raw_key else raw_key
            out.append(f"{sign}{m.group(1)} {lbl}")
        else:
            out.append(p)
    return out


def why_lead_sentence(row: dict[str, Any]) -> str:
    title = smart_display_text(row.get("job_title") or row.get("signal_job_title") or "")
    sig_date = (row.get("signal_date") or "").strip()
    if (row.get("source_type") or "").upper() == "JOB-RCM" and title:
        return f"Hiring {title}" + (f", posted {sig_date}" if sig_date else "")
    pain = clean_quote_for_display(row.get("pain_summary") or row.get("quote") or "")
    if pain:
        short = pain[:85].rstrip("., ") + ("..." if len(pain) > 85 else "")
        return short + (f" ({sig_date})" if sig_date else "")
    return f"{signal_type_label(row.get('source_type') or '')}" + (f" ({sig_date})" if sig_date else "")


def compute_live_call_window(state: str, now_utc: datetime | None = None) -> dict[str, Any]:
    """Compute live local time in the practice's time zone plus open/opens-at/closed status."""
    now = now_utc or datetime.now(timezone.utc)
    abbr = to_state_abbr(state) or (state or "").strip().upper()
    iana = STATE_IANA_TZ.get(abbr, "America/Chicago")
    tz_label, ist_window = STATE_TIMEZONE_AND_IST.get(abbr, ("US-TZ", "20:30-23:00 IST"))
    local_now = now.astimezone(ZoneInfo(iana))
    t = local_now.time()
    weekday = local_now.weekday() < 5
    open_t = dt_time(8, 30)
    close_t = dt_time(17, 0)

    if weekday and open_t <= t <= close_t:
        status = "open_now"
        badge = f"Open now ({local_now.strftime('%I:%M %p').lstrip('0')} local)"
    elif weekday and t < open_t:
        # Calculate today's 08:30 local in IST
        target_local = local_now.replace(hour=8, minute=30, second=0, microsecond=0)
        opens_ist = target_local.astimezone(IST_TZ).strftime("%H:%M IST")
        status = "opens_at"
        badge = f"Opens at {opens_ist}"
    else:
        status = "closed"
        badge = "Closed now (weekdays 8:30 AM-5:00 PM local)"

    return {
        "timezone": tz_label,
        "iana_tz": iana,
        "local_time_now": local_now.strftime("%I:%M %p %Z").lstrip("0"),
        "call_window_ist": ist_window,
        "status": status,
        "badge": badge,
    }


def serialize_lead_summary(row: dict[str, Any], olog: dict[str, Any] | None = None, now_utc: datetime | None = None) -> dict[str, Any]:
    """Serialize one lead using plain-English labels with technical codes separated into technical_detail."""
    tier = (row.get("eligibility_tier") or "D").strip().upper()
    reason_code = (row.get("eligibility_reason") or "").strip()
    email_verdict = (row.get("email_verdict") or "unknown").strip().lower() or "unknown"
    win = compute_live_call_window(row.get("state") or "", now_utc=now_utc)
    nxt_dt = row.get("next_action_date") or row.get("callback_due_at")
    return {
        "signal_id": row["signal_id"],
        "organisation": smart_display_text(row.get("organisation", "")),
        "specialty": specialty_label(row.get("specialty") or ""),
        "city": smart_display_text(row.get("city", ""), is_city=True),
        "state": row.get("state", ""),
        "local_time_now": win["local_time_now"],
        "call_status": win["status"],
        "call_status_badge": win["badge"],
        "why_lead": why_lead_sentence(row),
        "signal_strength": (row.get("signal_strength") or compute_signal_strength(row.get("job_title") or "")).strip().lower() or "weak",
        "signal_strength_label": signal_strength_label((row.get("signal_strength") or compute_signal_strength(row.get("job_title") or "")).strip().lower() or "weak"),
        "confidence_label": human_tier_label(tier),
        "reason_label": human_reason_label(reason_code) if reason_code else "Verified",
        "score": int(row.get("score_num") or row.get("score") or 0),
        "score_band": (row.get("band") or "review").strip().capitalize(),
        "stage": row.get("stage") or "new",
        "stage_label": stage_label(row.get("stage") or "new"),
        "next_action": row.get("next_action") or ("Call during business window" if tier in ("A", "B", "C") else ("Research contact info" if tier == "D" else "None")),
        "next_action_date": nxt_dt.isoformat() if isinstance(nxt_dt, datetime) else (str(nxt_dt) if nxt_dt else None),
        "phone": "" if (row.get("phone_note") or "") == "wrong_number" else (row.get("phone") or row.get("npi_phone") or ""),
        "website": row.get("website") or "",
        "email_status_label": human_reason_label(email_verdict if email_verdict != "unknown" else "email_verdict_unknown"),
        "enrichment_status": row.get("enrichment_status") or ("verified" if tier in ("A", "B", "C") else "needs_research"),
        "contactability_score": int(row.get("contactability_score") or 0),
        "assigned_employee": row.get("assigned_employee") or "",
        "confidence_level": row.get("confidence_level") or ("high" if tier == "A" else ("medium" if tier in ("B", "C") else "low")),
        "suppressed": bool(row.get("suppressed")),
        "outreach_logged": bool(olog and (olog.get("call_outcome_h") or olog.get("sent_at_h"))),
        "technical_detail": {
            "tier": tier,
            "reason_code": reason_code,
            "specialty_code": row.get("specialty") or "",
            "email_verdict": email_verdict,
            "npi": row.get("npi") or "",
            "route": row.get("route") or "",
        },
    }


def get_active_call_list_state(conn: Any, tenant_id: str = DEFAULT_TENANT_ID) -> dict[str, Any]:
    """Return active call list ('sprint20' until every Sprint 20 row has a logged outcome or daily_list_active=true)."""
    s20 = [
        dict(r)
        for r in conn.execute(
            select(call_sheet)
            .where(call_sheet.c.tenant_id == tenant_id, call_sheet.c.list_name == "sprint20", call_sheet.c.is_active.is_(True))
            .order_by(call_sheet.c.row_order)
        ).mappings()
    ]
    ns = [
        dict(r)
        for r in conn.execute(
            select(call_sheet)
            .where(call_sheet.c.tenant_id == tenant_id, call_sheet.c.list_name == "next_sprint", call_sheet.c.is_active.is_(True))
            .order_by(call_sheet.c.row_order)
        ).mappings()
    ]
    ologs = {
        r["signal_id"]: dict(r)
        for r in conn.execute(select(outreach_log).where(outreach_log.c.tenant_id == tenant_id)).mappings()
    }
    setting = conn.execute(
        select(app_settings.c.value_json).where(app_settings.c.tenant_id == tenant_id, app_settings.c.key == "daily_list_active")
    ).scalar_one_or_none()
    manual_active = bool(isinstance(setting, dict) and setting.get("active"))

    logged_count = 0
    for r in s20:
        sid = (r.get("signal_id") or "").strip()
        o = ologs.get(sid)
        if o and ((o.get("call_outcome_h") or "").strip() or (o.get("sent_at_h") or "").strip()):
            logged_count += 1

    all_s20_done = len(s20) > 0 and logged_count >= len(s20)
    use_next_sprint = manual_active or all_s20_done or len(s20) == 0
    return {
        "active_list_name": "next_sprint" if use_next_sprint else "sprint20",
        "active_list_label": "Next sprint" if use_next_sprint else "Sprint 20 (tonight's active list)",
        "daily_list_active": manual_active,
        "sprint20_total": len(s20),
        "sprint20_logged": logged_count,
        "all_sprint20_logged": all_s20_done,
        "sprint20_rows": s20,
        "next_sprint_rows": ns,
    }


def sync_outreach_and_leads_to_csv(
    engine: Engine,
    *,
    data_dir: Path | None = None,
    tenant_id: str = DEFAULT_TENANT_ID,
) -> None:
    """Keep data/outreach_log.csv and data/leads.csv synchronized with console outcomes so Report B stays accurate."""
    t_data = data_dir or DATA_DIR
    if not t_data.exists():
        return
    with engine.connect() as conn:
        db_olog = {
            r["signal_id"]: dict(r)
            for r in conn.execute(select(outreach_log).where(outreach_log.c.tenant_id == tenant_id)).mappings()
        }
        db_leads = {
            r["signal_id"]: dict(r)
            for r in conn.execute(select(leads).where(leads.c.tenant_id == tenant_id)).mappings()
        }

    olog_path = t_data / "outreach_log.csv"
    if olog_path.exists():
        rows = read_csv_rows(olog_path)
        by_id = {r.get("signal_id", ""): r for r in rows}
        for sid, db_r in db_olog.items():
            target = by_id.get(sid)
            if target is not None:
                for csv_col, db_col in H_COLUMN_MAP.items():
                    target[csv_col] = str(db_r.get(db_col) or "")
            else:
                new_r = {k: str(db_r.get(k) or "") for k in OUTREACH_LOG_FIELDS if k not in H_COLUMN_MAP}
                for csv_col, db_col in H_COLUMN_MAP.items():
                    new_r[csv_col] = str(db_r.get(db_col) or "")
                rows.append(new_r)
        write_csv_rows(olog_path, OUTREACH_LOG_FIELDS, rows)

    leads_path = t_data / "leads.csv"
    if leads_path.exists():
        lrows = read_csv_rows(leads_path)
        for lr in lrows:
            dl = db_leads.get(lr.get("signal_id", ""))
            if dl:
                for k in ("phone", "phone_note", "eligibility_tier", "eligibility_reason", "selected", "contact_name", "contact_title", "email"):
                    lr[k] = str(dl.get(k) or "")
        write_csv_rows(leads_path, LEADS_FIELDS, lrows)


def record_lead_event(
    conn: Any,
    *,
    signal_id: str,
    event_type: str,
    summary: str,
    details: dict[str, Any] | None = None,
    event_key: str,
    tenant_id: str = DEFAULT_TENANT_ID,
) -> None:
    from sqlalchemy.dialects.postgresql import insert as pg_insert

    stmt = pg_insert(lead_events).values(
        tenant_id=tenant_id,
        signal_id=signal_id,
        event_type=event_type,
        event_at=datetime.now(timezone.utc),
        summary=summary,
        details_json=details or {},
        event_key=event_key,
    ).on_conflict_do_nothing(index_elements=["tenant_id", "event_key"])
    conn.execute(stmt)


def get_tenant_id(request: Any) -> str:
    """Resolve current tenant_id purely from server-side Host mapping and security context."""
    tid, _host = resolve_request_tenant(request)
    return tid


def maybe_sync_csv(request: Any) -> None:
    """Sync DB changes back to live CSVs ONLY for denialsdoctor unless CSV side-effects disabled."""
    tid = get_tenant_id(request)
    if tid == DEFAULT_TENANT_ID and getattr(request.app.state, "sync_csv", True):
        sync_outreach_and_leads_to_csv(request.app.state.engine, tenant_id=tid)
