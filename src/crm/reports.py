"""Daily Reports per profile and Combined Owner Report, quality ratios, CSV & PDF exports."""
from __future__ import annotations

import csv
import io
from collections import Counter
from datetime import datetime, timezone
from typing import Any

from fpdf import FPDF
from sqlalchemy import Engine, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from src.common import today_iso
from src.crm.tenancy import all_configured_profiles
from src.db.labels import human_reason_label
from src.db.schema import (
    business_profiles,
    daily_reports,
    leads,
    manual_call_logs,
    manual_email_logs,
    manual_social_logs,
    opportunities,
    outreach_tasks,
    quality_flags,
    signals_raw,
    signals_rejected,
)


def _ratio(num: int, den: int) -> float:
    if den <= 0:
        return 0.0
    return round((num / den) * 100.0, 1)


def compute_profile_daily_report(
    engine: Engine,
    tenant_id: str,
    *,
    report_date: str | None = None,
    persist: bool = False,
) -> dict[str, Any]:
    """Compute exact activity, funnel, quality ratios, employee activity, and active opportunities for one profile."""
    rdate = report_date or today_iso()

    with engine.connect() as conn:
        prof = conn.execute(select(business_profiles).where(business_profiles.c.tenant_id == tenant_id)).mappings().first()
        raw_rows = [dict(r) for r in conn.execute(select(signals_raw).where(signals_raw.c.tenant_id == tenant_id)).mappings()]
        rej_rows = [dict(r) for r in conn.execute(select(signals_rejected).where(signals_rejected.c.tenant_id == tenant_id)).mappings()]
        lead_rows = [dict(r) for r in conn.execute(select(leads).where(leads.c.tenant_id == tenant_id)).mappings()]
        email_rows = [dict(r) for r in conn.execute(select(manual_email_logs).where(manual_email_logs.c.tenant_id == tenant_id)).mappings()]
        call_rows = [dict(r) for r in conn.execute(select(manual_call_logs).where(manual_call_logs.c.tenant_id == tenant_id)).mappings()]
        social_rows = [dict(r) for r in conn.execute(select(manual_social_logs).where(manual_social_logs.c.tenant_id == tenant_id)).mappings()]
        opp_rows = [dict(r) for r in conn.execute(select(opportunities).where(opportunities.c.tenant_id == tenant_id).order_by(opportunities.c.updated_at.desc())).mappings()]
        flag_rows = [dict(r) for r in conn.execute(select(quality_flags).where(quality_flags.c.tenant_id == tenant_id).order_by(quality_flags.c.created_at.desc())).mappings()]
        task_rows = [dict(r) for r in conn.execute(select(outreach_tasks).where(outreach_tasks.c.tenant_id == tenant_id, outreach_tasks.c.status == "pending")).mappings()]

    raw_cnt = len(raw_rows)
    verified_leads = [r for r in lead_rows if (r.get("eligibility_tier") or "") in ("A", "B", "C")]
    verified_cnt = len(verified_leads)
    reachable_cnt = sum(
        1
        for r in verified_leads
        if (r.get("phone") or "").strip() or (r.get("email") or "").strip() or (r.get("website") or "").strip()
    )
    excluded_leads = [r for r in lead_rows if (r.get("eligibility_tier") or "") == "E"]
    rejected_cnt = len(rej_rows) + len(excluded_leads)

    rej_counter = Counter((r.get("reject_code") or "rejected") for r in rej_rows)
    for ex in excluded_leads:
        code = ((ex.get("eligibility_reason") or "excluded").split(":", 1)[0]).strip()
        rej_counter[code] += 1
    top_rejections = [
        {"code": code, "label": human_reason_label(code), "count": cnt}
        for code, cnt in rej_counter.most_common(6)
    ]

    emails_sent = len(email_rows)
    email_replies = sum(1 for e in email_rows if (e.get("outcome") or "") == "replied" or bool((e.get("reply_text") or "").strip()))
    positive_emails = sum(1 for e in email_rows if (e.get("sentiment") or "").lower() in ("positive",))

    calls_attempted = len(call_rows)
    calls_connected = sum(
        1 for c in call_rows if (c.get("outcome") or "").lower() in ("connected", "decision_maker_reached", "interested", "meeting_booked", "callback", "not_interested")
    )
    dm_reached = sum(1 for c in call_rows if (c.get("outcome") or "").lower() in ("decision_maker_reached", "interested", "meeting_booked"))
    interested_calls = sum(1 for c in call_rows if (c.get("outcome") or "").lower() in ("interested", "meeting_booked"))

    social_touches = len(social_rows)
    social_replies = sum(1 for s in social_rows if (s.get("outcome") or "").lower() in ("replied", "positive") or bool((s.get("reply_text") or "").strip()))

    opps_created = len(opp_rows)
    owner_handed = sum(1 for o in opp_rows if (o.get("stage") or "") in ("new", "owner_reviewing", "meeting_scheduled", "proposal_sent"))
    total_touches = emails_sent + calls_attempted + social_touches

    emp_map: dict[str, dict[str, int]] = {}
    def _emp_bucket(name: str) -> dict[str, int]:
        k = (name or "").strip() or "Unassigned"
        return emp_map.setdefault(k, {"emails": 0, "calls": 0, "social": 0, "quality_flags": 0})

    for e in email_rows:
        _emp_bucket(e.get("sent_by") or "")["emails"] += 1
    for c in call_rows:
        _emp_bucket(c.get("called_by") or "")["calls"] += 1
    for s in social_rows:
        _emp_bucket(s.get("done_by") or "")["social"] += 1
    for f in flag_rows:
        if f.get("status") == "open":
            _emp_bucket(f.get("employee_name") or "")["quality_flags"] += 1

    open_flags = [
        {
            "id": int(f["id"]),
            "flag_code": f["flag_code"],
            "employee_name": f.get("employee_name") or "",
            "severity": f.get("severity") or "medium",
            "description": f.get("description") or "",
        }
        for f in flag_rows
        if f.get("status") == "open"
    ]

    active_opps = [
        {
            "id": int(o["id"]),
            "lead_name": o.get("lead_name") or o.get("signal_id"),
            "stage": o.get("stage") or "new",
            "source_channel": o.get("source_channel") or "",
            "next_step": o.get("owner_action_needed") or "Owner review",
            "due_date": o.get("due_date") or "",
        }
        for o in opp_rows
        if (o.get("stage") or "") not in ("won", "lost")
    ]

    p_name = (prof or {}).get("business_name") or tenant_id
    p_status = (prof or {}).get("status") or "needs_business_info"
    if p_status != "active":
        tomorrow_plan = f"{p_name} needs business information before lead generation or outreach tasks can begin."
    else:
        tomorrow_plan = (
            f"Work {len(task_rows)} pending queue task(s), follow up on {len(active_opps)} active opportunity(ies), "
            f"and clear {len(open_flags)} open quality flag(s)."
        )

    metrics = {
        "raw_leads_found": raw_cnt,
        "verified_leads_added": verified_cnt,
        "rejected_leads": rejected_cnt,
        "top_rejection_reasons": top_rejections,
        "emails_manually_sent": emails_sent,
        "email_replies": email_replies,
        "positive_email_replies": positive_emails,
        "calls_attempted": calls_attempted,
        "calls_connected": calls_connected,
        "decision_makers_reached": dm_reached,
        "interested_call_outcomes": interested_calls,
        "social_touches": social_touches,
        "social_replies": social_replies,
        "opportunities_created": opps_created,
        "qualified_leads_handed_to_owner": owner_handed,
        "open_quality_flags_count": len(open_flags),
        "pending_tasks_count": len(task_rows),
        "total_manual_touches": total_touches,
    }
    ratios = {
        "verified_over_raw_pct": _ratio(verified_cnt, raw_cnt),
        "reachable_over_verified_pct": _ratio(reachable_cnt, verified_cnt),
        "replies_over_emails_sent_pct": _ratio(email_replies, emails_sent),
        "positives_over_replies_pct": _ratio(positive_emails, email_replies),
        "connects_over_calls_attempted_pct": _ratio(calls_connected, calls_attempted),
        "interested_over_connects_pct": _ratio(interested_calls, calls_connected),
        "opportunities_over_total_touches_pct": _ratio(opps_created, total_touches),
    }

    report = {
        "tenant_id": tenant_id,
        "business_name": p_name,
        "profile_status": p_status,
        "report_date": rdate,
        "scope": "profile",
        "metrics": metrics,
        "quality_metrics": ratios,
        "employee_activity": [{"employee": k, **v} for k, v in sorted(emp_map.items())],
        "quality_flags": open_flags,
        "active_opportunities": active_opps,
        "tomorrow_plan": tomorrow_plan,
        "delivery_defaults": {"email_owner_enabled": False, "telegram_summary_enabled": False},
    }

    if persist:
        now = datetime.now(timezone.utc)
        with engine.begin() as conn:
            conn.execute(
                pg_insert(daily_reports)
                .values(
                    tenant_id=tenant_id,
                    report_date=rdate,
                    scope="profile",
                    metrics_json={"metrics": metrics, "quality_metrics": ratios},
                    narrative_summary=f"{p_name}: {verified_cnt} verified leads, {total_touches} manual touches, {opps_created} opportunities.",
                    tomorrow_plan=tomorrow_plan,
                    delivered_email=False,
                    delivered_telegram=False,
                    generated_at=now,
                )
                .on_conflict_do_update(
                    constraint="uq_daily_reports_date_scope",
                    set_={
                        "metrics_json": {"metrics": metrics, "quality_metrics": ratios},
                        "narrative_summary": f"{p_name}: {verified_cnt} verified leads, {total_touches} manual touches, {opps_created} opportunities.",
                        "tomorrow_plan": tomorrow_plan,
                        "generated_at": now,
                    },
                )
            )

    return report


def compute_combined_owner_report(engine: Engine, *, report_date: str | None = None) -> dict[str, Any]:
    """Aggregate daily reports across all isolated business profiles for the authorized owner."""
    rdate = report_date or today_iso()
    per_profile = [
        compute_profile_daily_report(engine, tid, report_date=rdate, persist=False)
        for tid in all_configured_profiles()
    ]
    sum_keys = (
        "raw_leads_found",
        "verified_leads_added",
        "rejected_leads",
        "emails_manually_sent",
        "email_replies",
        "positive_email_replies",
        "calls_attempted",
        "calls_connected",
        "decision_makers_reached",
        "interested_call_outcomes",
        "social_touches",
        "social_replies",
        "opportunities_created",
        "qualified_leads_handed_to_owner",
        "open_quality_flags_count",
        "pending_tasks_count",
        "total_manual_touches",
    )
    combined = {k: sum(int(p["metrics"].get(k) or 0) for p in per_profile) for k in sum_keys}
    ratios = {
        "verified_over_raw_pct": _ratio(combined["verified_leads_added"], combined["raw_leads_found"]),
        "replies_over_emails_sent_pct": _ratio(combined["email_replies"], combined["emails_manually_sent"]),
        "positives_over_replies_pct": _ratio(combined["positive_email_replies"], combined["email_replies"]),
        "connects_over_calls_attempted_pct": _ratio(combined["calls_connected"], combined["calls_attempted"]),
        "interested_over_connects_pct": _ratio(combined["interested_call_outcomes"], combined["calls_connected"]),
        "opportunities_over_total_touches_pct": _ratio(combined["opportunities_created"], combined["total_manual_touches"]),
    }
    return {
        "scope": "owner_combined",
        "report_date": rdate,
        "metrics": combined,
        "quality_metrics": ratios,
        "profiles": per_profile,
        "tomorrow_plan": " | ".join(f"{p['business_name']}: {p['tomorrow_plan']}" for p in per_profile),
    }


def render_report_csv(report: dict[str, Any]) -> bytes:
    """Serialize profile daily report metrics cleanly to CSV bytes."""
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Profile", "Date", "Section", "Metric", "Value"])
    pname = report.get("business_name") or report.get("scope", "Combined Owner Report")
    rdate = report.get("report_date") or ""
    for k, v in (report.get("metrics") or {}).items():
        if k == "top_rejection_reasons":
            val = "; ".join(f"{x['label']}: {x['count']}" for x in v)
        else:
            val = v
        w.writerow([pname, rdate, "counts", k, val])
    for k, v in (report.get("quality_metrics") or {}).items():
        w.writerow([pname, rdate, "quality_ratios_pct", k, f"{v}%"])
    for emp in report.get("employee_activity") or []:
        w.writerow([pname, rdate, "employee", emp["employee"], f"emails={emp['emails']} calls={emp['calls']} social={emp['social']} flags={emp['quality_flags']}"])
    return buf.getvalue().encode("utf-8")


def render_report_pdf(report: dict[str, Any]) -> bytes:
    """Render a clean, printable multi-section Daily Report PDF using fpdf2."""
    pdf = FPDF()
    pdf.set_auto_page_break(auto=True, margin=14)
    pdf.add_page()
    pdf.set_font("Helvetica", style="B", size=16)
    title = f"Daily Sales CRM Report - {report.get('business_name') or 'Combined Owner'}"
    pdf.cell(0, 10, title.encode("latin-1", "replace").decode("latin-1"), ln=True)
    pdf.set_font("Helvetica", size=11)
    pdf.cell(0, 7, f"Report Date: {report.get('report_date', '')} | Scope: {report.get('scope', 'profile')}", ln=True)
    pdf.ln(3)

    pdf.set_font("Helvetica", style="B", size=12)
    pdf.cell(0, 8, "Funnel & Manual Activity Summary", ln=True)
    pdf.set_font("Helvetica", size=10)
    m = report.get("metrics") or {}
    for label, key in (
        ("Raw leads found", "raw_leads_found"),
        ("Verified leads added", "verified_leads_added"),
        ("Rejected/excluded leads", "rejected_leads"),
        ("Emails manually sent", "emails_manually_sent"),
        ("Email replies", "email_replies"),
        ("Positive email replies", "positive_email_replies"),
        ("Calls attempted", "calls_attempted"),
        ("Calls connected", "calls_connected"),
        ("Decision-makers reached", "decision_makers_reached"),
        ("Interested call outcomes", "interested_call_outcomes"),
        ("Social touches", "social_touches"),
        ("Social replies", "social_replies"),
        ("Opportunities created", "opportunities_created"),
        ("Open quality flags", "open_quality_flags_count"),
    ):
        pdf.cell(0, 6, f"- {label}: {m.get(key, 0)}", ln=True)

    pdf.ln(3)
    pdf.set_font("Helvetica", style="B", size=12)
    pdf.cell(0, 8, "Conversion & Quality Ratios", ln=True)
    pdf.set_font("Helvetica", size=10)
    for k, v in (report.get("quality_metrics") or {}).items():
        clean_k = k.replace("_pct", "").replace("_", " ").capitalize()
        pdf.cell(0, 6, f"- {clean_k}: {v}%", ln=True)

    pdf.ln(3)
    pdf.set_font("Helvetica", style="B", size=12)
    pdf.cell(0, 8, "Tomorrow's Plan", ln=True)
    pdf.set_font("Helvetica", size=10)
    plan_txt = str(report.get("tomorrow_plan") or "").encode("latin-1", "replace").decode("latin-1")
    pdf.multi_cell(0, 6, plan_txt)

    return bytes(pdf.output())
