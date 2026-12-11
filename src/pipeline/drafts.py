"""Stage 7b: Render outreach/drafts.md from exact templates using .env sender identity (zero fabricated values)."""
from __future__ import annotations

import os
from collections import defaultdict
from pathlib import Path
from typing import Any

from src.common import (
    DATA_DIR,
    OUTREACH_DIR,
    append_run_log,
    load_env,
    log_error,
    read_csv_rows,
)

SPECIALTY_LABELS = {
    "obgyn": "OB-GYN",
    "internal_medicine": "internal medicine",
    "pain_management": "pain management",
}


def _first_name_or_team(contact_name: str) -> str:
    clean = (contact_name or "").strip()
    if not clean or clean.lower() in ("unknown", "team", "administrator", "owner"):
        return "team"
    parts = clean.split()
    first = parts[0].rstrip(",")
    if first.lower() in ("dr", "dr.") and len(parts) > 1:
        return f"Dr. {parts[1].rstrip(',')}"
    return first


def _specialty_display(spec_code: str) -> str:
    return SPECIALTY_LABELS.get((spec_code or "").strip().lower(), "medical")


def _article_for(phrase: str) -> str:
    clean = str(phrase or "").strip()
    if not clean:
        return "a"
    low = clean.lower()
    first_word = low.split()[0].strip(".,:/()-")
    if first_word in {"rcm", "hr", "mri", "rn", "lpn", "np", "pa"}:
        return "an"
    if low.startswith(("uni", "uro", "eu", "use", "usu", "util")):
        return "a"
    if low[0] in ("a", "e", "i", "o", "u"):
        return "an"
    return "a"


def render_draft_text(lead: dict[str, Any], route: str, angle: str, sender_name: str, postal_address: str) -> str:
    """Render exact Stage 7 template matching route & angle without inventing detail."""
    org = (lead.get("organisation") or "").strip() or "your practice"
    job_title = (lead.get("job_title") or "").strip() or "billing specialist"
    contact_name = (lead.get("contact_name") or lead.get("authorized_official_name") or "").strip()
    first_name = _first_name_or_team(contact_name)
    specialty = _specialty_display(lead.get("specialty", ""))

    if route in ("reddit_reply", "linkedin_reply"):
        return (
            "From what you describe, I'd first group the affected claims by payer, denial code and date of service. "
            "That usually shows whether it's eligibility, prior auth, coding or filing limits. Fix the upstream cause "
            "before reworking the whole queue, or the same denials keep coming back. Happy to suggest first checks "
            "if you share the payer and denial code (no patient info)."
        )

    if route == "phone":
        art = _article_for(job_title)
        if (angle or "A").upper() == "A":
            return (
                f"Hi, this is {sender_name} with DenialsDoctor. I saw {org} is hiring {art} {job_title}. "
                "Who's handling denied claims and AR follow-up while that role is open?"
            )
        return (
            f"Hi, this is {sender_name} with DenialsDoctor. Saw the {job_title} opening at {org}, and "
            "when payer denials repeat it is usually upstream before a new hire starts. Who handles your payer appeals right now?"
        )

    # email or contact_form
    art = _article_for(job_title)
    if angle.upper() == "A":
        body = (
            f"Hi {first_name},\n\n"
            f"I saw {org} is hiring {art} {job_title}. While that seat is open, denied and aging claims usually pile up.\n\n"
            f"I work denials for {specialty} practices: I rework and appeal what's been denied, and the fee is a percentage "
            "of what actually gets recovered. Nothing recovered, nothing owed.\n\n"
            "Would a quick look at your last 90 days of denials be useful?\n\n"
            f"{sender_name}\n"
            "DenialsDoctor\n"
            f"{postal_address}\n"
            "Reply STOP and I won't write again."
        )
        if route == "email":
            return f"Subject: {org}'s {job_title} opening\n\n{body}"
        return body

    body = (
        f"Hi {first_name},\n\n"
        f"Saw the {job_title} posting at {org}. A new hire can work the queue, but if the same denials keep coming back, "
        "the cause is usually upstream: eligibility, prior auth, modifiers or filing limits.\n\n"
        "I do a short review that shows which denials repeat at your practice and where they start. No cost, no commitment.\n\n"
        "Worth 20 minutes this week?\n\n"
        f"{sender_name}\n"
        "DenialsDoctor\n"
        f"{postal_address}\n"
        "Reply STOP and I won't write again."
    )
    if route == "email":
        return f"Subject: denials while you hire\n\n{body}"
    return body


def run_draft_generator(
    data_dir: Path | None = None,
    outreach_dir: Path | None = None,
    sender_name: str | None = None,
    postal_address: str | None = None,
) -> dict[str, Any]:
    """Generate outreach/drafts.md grouped by route, with each lead's verbatim quote above its draft."""
    load_env()
    target_data = data_dir or DATA_DIR
    target_outreach = outreach_dir or OUTREACH_DIR
    target_outreach.mkdir(parents=True, exist_ok=True)

    s_name = (sender_name if sender_name is not None else (os.getenv("SENDER_NAME") or "")).strip()
    p_addr = (postal_address if postal_address is not None else (os.getenv("POSTAL_ADDRESS") or "")).strip()

    if not s_name or not p_addr:
        err = "SENDER_NAME or POSTAL_ADDRESS missing in .env; refusing to invent sender identity or address."
        log_error("stage7:drafts", "env", "", "missing_sender_identity", err, path=target_data / "errors.csv")
        append_run_log(
            component="stage7:drafts",
            status="failed",
            rows_in=0,
            rows_out=0,
            error=err,
            path=target_data / "run_log.csv",
        )
        return {"status": "failed", "drafts": 0, "error": err}

    leads = read_csv_rows(target_data / "leads.csv")
    from src.pipeline.tiers import ELIGIBLE_TIERS, classify_lead_eligibility

    selected = [
        r
        for r in leads
        if (r.get("selected") or "").lower() == "true"
        and ((r.get("eligibility_tier") or classify_lead_eligibility(r)[0]) in ELIGIBLE_TIERS)
    ]

    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in selected:
        grouped[(row.get("route") or "contact_form").strip()].append(row)

    route_order = ["email", "phone", "contact_form", "reddit_reply", "linkedin_reply"]
    lines = [
        "# DenialsDoctor Phase 0 — Outreach Drafts (Human-Send Only)",
        "",
        f"Total selected leads: **{len(selected)}**",
        "",
    ]

    total_written = 0
    for route in route_order:
        items = grouped.get(route, [])
        lines.append(f"## Route: `{route}` ({len(items)})")
        lines.append("")
        if not items:
            lines.append("_No leads assigned to this route._")
            lines.append("")
            continue
        for row in items:
            angle = (row.get("angle") or "A").strip()
            draft_ref = (row.get("draft_ref") or row.get("signal_id") or "").strip()
            draft_txt = render_draft_text(row, route=route, angle=angle, sender_name=s_name, postal_address=p_addr)
            total_written += 1

            lines.append(f"### {draft_ref} — {row.get('organisation') or '(No org name)'} (`{row.get('specialty')}`, `{row.get('state')}`, Score {row.get('score')})")
            lines.append(f"- **Signal URL:** {row.get('source_url', '')}")
            lines.append(f"- **Signal Date:** {row.get('signal_date', '')}")
            lines.append(f"- **Verbatim Quote:** > {row.get('quote', '')}")
            if route == "email":
                lines.append(f"- **Target Email:** `{row.get('email', '')}` (Verdict: `{row.get('email_verdict', '')}`)")
            elif route == "phone":
                lines.append(f"- **Target Phone:** `{row.get('phone', '')}` | Contact: `{row.get('contact_name', '')}`")
            elif route == "contact_form":
                lines.append(f"- **Contact Form URL:** {row.get('contact_form_url', '') or row.get('website', '')}")
            lines.append("")
            lines.append("```text")
            lines.append(draft_txt)
            lines.append("```")
            lines.append("")

    (target_outreach / "drafts.md").write_text("\n".join(lines), encoding="utf-8")
    append_run_log(
        component="stage7:drafts",
        status="ok",
        rows_in=len(selected),
        rows_out=total_written,
        error="",
        notes=f"routes={dict((k, len(v)) for k, v in grouped.items())}",
        path=target_data / "run_log.csv",
    )
    return {"status": "ok", "drafts": total_written}
