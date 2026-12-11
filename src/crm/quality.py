"""Employee quality rules (10 checks): preventive blockers plus persistent quality flags."""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

from fastapi import HTTPException
from sqlalchemy import Engine, select

from src.crm.orchestrator import guardrail_no_cross_profile_text
from src.db.schema import (
    leads,
    manual_call_logs,
    manual_email_logs,
    manual_social_logs,
    opportunities,
    outreach_tasks,
    quality_flags,
)

EMAIL_REGEX = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
URL_REGEX = re.compile(r"^https?://[^\s/$.?#].[^\s]*$", re.I)

POSITIVE_EMAIL_SENTIMENTS = frozenset({"positive", "question"})
POSITIVE_CALL_OUTCOMES = frozenset({"interested", "meeting_booked", "decision_maker_reached"})
POSITIVE_SOCIAL_OUTCOMES = frozenset({"positive"})
TRIGGER_KEYWORDS = re.compile(r"\b(pricing|price|quote|demo|schedule\s+a\s+call|book\s+a\s+call|referral|introduce\s+you)\b", re.I)


def record_quality_flag(
    conn: Any,
    *,
    tenant_id: str,
    entity_type: str,
    entity_id: str,
    employee_name: str,
    flag_code: str,
    severity: str,
    description: str,
) -> dict[str, Any]:
    """Insert an open employee quality flag inside the active transaction or new connection."""
    row = conn.execute(
        quality_flags.insert()
        .values(
            tenant_id=tenant_id,
            entity_type=entity_type,
            entity_id=str(entity_id),
            employee_name=employee_name or "unknown",
            flag_code=flag_code,
            severity=severity,
            description=description,
            status="open",
        )
        .returning(*quality_flags.c)
    ).mappings().first()
    res = dict(row)
    if res.get("created_at"):
        res["created_at"] = res["created_at"].isoformat()
    return res


def _create_flag_autocommit(
    engine: Engine,
    *,
    tenant_id: str,
    entity_type: str,
    entity_id: str,
    employee_name: str,
    flag_code: str,
    severity: str,
    description: str,
) -> dict[str, Any]:
    with engine.begin() as conn:
        return record_quality_flag(
            conn,
            tenant_id=tenant_id,
            entity_type=entity_type,
            entity_id=entity_id,
            employee_name=employee_name,
            flag_code=flag_code,
            severity=severity,
            description=description,
        )


def validate_task_closure(
    engine: Engine,
    *,
    tenant_id: str,
    task_id: int,
    outcome: str,
    employee_name: str,
) -> None:
    """Block task closure without outcome AND record quality flag so QA reports track attempted skips."""
    if not (outcome or "").strip():
        _create_flag_autocommit(
            engine,
            tenant_id=tenant_id,
            entity_type="outreach_task",
            entity_id=str(task_id),
            employee_name=employee_name,
            flag_code="task_closed_without_outcome",
            severity="high",
            description="Attempted to close an outreach task without recording an outcome.",
        )
        raise HTTPException(
            status_code=400,
            detail="Quality check blocked this action: select an outcome before closing a task.",
        )


def validate_lead_disqualification(
    engine: Engine,
    *,
    tenant_id: str,
    signal_id: str,
    reason: str,
    employee_name: str,
) -> None:
    """Block lead disqualification without a concrete reason and record a quality flag."""
    if not (reason or "").strip():
        _create_flag_autocommit(
            engine,
            tenant_id=tenant_id,
            entity_type="lead",
            entity_id=signal_id,
            employee_name=employee_name,
            flag_code="lead_disqualified_without_reason",
            severity="high",
            description="Attempted to disqualify a lead without entering a disqualification reason.",
        )
        raise HTTPException(
            status_code=400,
            detail="Quality check blocked this action: enter a clear reason before disqualifying a lead.",
        )


def validate_positive_reply_next_step(
    engine: Engine,
    *,
    tenant_id: str,
    entity_type: str,
    signal_id: str,
    is_positive: bool,
    next_step: str,
    employee_name: str,
) -> None:
    """Block positive replies logged without next_step and record missing_next_step quality flag."""
    if is_positive and not (next_step or "").strip():
        _create_flag_autocommit(
            engine,
            tenant_id=tenant_id,
            entity_type=entity_type,
            entity_id=signal_id,
            employee_name=employee_name,
            flag_code="missing_next_step",
            severity="high",
            description="Positive reply or outreach interaction logged without specifying the next step.",
        )
        raise HTTPException(
            status_code=400,
            detail="Quality check blocked this action: positive replies must include a clear next step.",
        )


def should_create_opportunity_from_email(outcome: str, sentiment: str, reply_text: str) -> tuple[bool, str]:
    s = (sentiment or "").strip().lower()
    if s == "positive":
        return True, "positive_reply"
    if s == "question" and TRIGGER_KEYWORDS.search(reply_text or ""):
        return True, "pricing_or_call_ask"
    if (outcome or "").lower() == "replied" and TRIGGER_KEYWORDS.search(reply_text or ""):
        return True, "reply_keyword_trigger"
    return False, ""


def should_create_opportunity_from_call(outcome: str, owner_takeover: bool, notes: str) -> tuple[bool, str]:
    o = (outcome or "").strip().lower()
    if o == "meeting_booked":
        return True, "meeting_booked"
    if o == "interested":
        return True, "call_interested_dm"
    if o == "decision_maker_reached" and (owner_takeover or TRIGGER_KEYWORDS.search(notes or "")):
        return True, "decision_maker_opportunity"
    return False, ""


def should_create_opportunity_from_social(outcome: str, reply_text: str) -> tuple[bool, str]:
    o = (outcome or "").strip().lower()
    if o == "positive":
        return True, "positive_social_reply"
    if o == "replied" and TRIGGER_KEYWORDS.search(reply_text or ""):
        return True, "social_pricing_or_call_ask"
    return False, ""


def inspect_post_log_quality(
    conn: Any,
    *,
    tenant_id: str,
    channel: str,
    entity_type: str,
    entity_id: str,
    signal_id: str,
    employee_name: str,
    contact_email: str = "",
    profile_url: str = "",
    outcome: str = "",
    notes: str = "",
    text_fields: tuple[str, ...] = (),
) -> list[dict[str, Any]]:
    """Run all remaining non-blocking quality checks after logging a manual email, call, or social action."""
    created: list[dict[str, Any]] = []
    now = datetime.now(timezone.utc)

    # Check wrong_profile_data_used across subject/body/notes
    for txt in text_fields:
        if txt and not guardrail_no_cross_profile_text(txt, tenant_id):
            created.append(
                record_quality_flag(
                    conn,
                    tenant_id=tenant_id,
                    entity_type=entity_type,
                    entity_id=entity_id,
                    employee_name=employee_name,
                    flag_code="wrong_profile_data_used",
                    severity="high",
                    description="Outreach log text mentions the opposite business profile's brand or domain.",
                )
            )
            break

    if channel == "email":
        if not (contact_email or "").strip() or not EMAIL_REGEX.match((contact_email or "").strip()):
            created.append(
                record_quality_flag(
                    conn,
                    tenant_id=tenant_id,
                    entity_type=entity_type,
                    entity_id=entity_id,
                    employee_name=employee_name,
                    flag_code="email_logged_without_contact_email",
                    severity="high",
                    description="Email action logged without a valid recipient contact email.",
                )
            )
        prev_cnt = conn.execute(
            select(manual_email_logs.c.id).where(
                manual_email_logs.c.tenant_id == tenant_id,
                manual_email_logs.c.signal_id == signal_id,
                manual_email_logs.c.id != int(entity_id),
            )
        ).fetchall()
        # Flag duplicate first_email if two exist within short window or repeated same-day touch
        if len(prev_cnt) >= 1:
            created.append(
                record_quality_flag(
                    conn,
                    tenant_id=tenant_id,
                    entity_type=entity_type,
                    entity_id=entity_id,
                    employee_name=employee_name,
                    flag_code="duplicate_outreach_same_lead",
                    severity="medium",
                    description="Multiple manual emails logged against the same lead; verify cadence spacing.",
                )
            )

    elif channel == "call":
        if (outcome or "").lower() in ("connected", "decision_maker_reached", "interested", "callback", "meeting_booked") and not (notes or "").strip():
            created.append(
                record_quality_flag(
                    conn,
                    tenant_id=tenant_id,
                    entity_type=entity_type,
                    entity_id=entity_id,
                    employee_name=employee_name,
                    flag_code="call_completed_no_note",
                    severity="medium",
                    description="Connected or advanced call logged without call notes.",
                )
            )

    elif channel == "social":
        if not (profile_url or "").strip() or not URL_REGEX.match((profile_url or "").strip()):
            created.append(
                record_quality_flag(
                    conn,
                    tenant_id=tenant_id,
                    entity_type=entity_type,
                    entity_id=entity_id,
                    employee_name=employee_name,
                    flag_code="social_action_without_profile_url",
                    severity="high",
                    description="Social touch logged without a valid profile URL.",
                )
            )
        prev_soc = conn.execute(
            select(manual_social_logs.c.id).where(
                manual_social_logs.c.tenant_id == tenant_id,
                manual_social_logs.c.signal_id == signal_id,
                manual_social_logs.c.id != int(entity_id),
            )
        ).fetchall()
        if len(prev_soc) >= 2:
            created.append(
                record_quality_flag(
                    conn,
                    tenant_id=tenant_id,
                    entity_type=entity_type,
                    entity_id=entity_id,
                    employee_name=employee_name,
                    flag_code="duplicate_outreach_same_lead",
                    severity="medium",
                    description="Repeated social outreach logged on the same lead.",
                )
            )

    return created


def audit_tenant_quality_checks(engine: Engine, tenant_id: str) -> list[dict[str, Any]]:
    """Scan overdue follow-ups and unconverted positive replies cleanly into open quality_flags."""
    now = datetime.now(timezone.utc)
    new_flags: list[dict[str, Any]] = []
    with engine.begin() as conn:
        opp_sids = {
            r[0]
            for r in conn.execute(select(opportunities.c.signal_id).where(opportunities.c.tenant_id == tenant_id)).all()
        }
        existing_open = {
            (r["flag_code"], r["entity_id"])
            for r in conn.execute(
                select(quality_flags.c.flag_code, quality_flags.c.entity_id).where(
                    quality_flags.c.tenant_id == tenant_id, quality_flags.c.status == "open"
                )
            ).mappings()
        }

        # Overdue tasks
        overdue_tasks = conn.execute(
            select(outreach_tasks).where(
                outreach_tasks.c.tenant_id == tenant_id,
                outreach_tasks.c.status == "pending",
                outreach_tasks.c.due_at.is_not(None),
                outreach_tasks.c.due_at < now,
            )
        ).mappings()
        for t in overdue_tasks:
            key = ("follow_up_overdue", f"task:{t['id']}")
            if key not in existing_open:
                new_flags.append(
                    record_quality_flag(
                        conn,
                        tenant_id=tenant_id,
                        entity_type="outreach_task",
                        entity_id=f"task:{t['id']}",
                        employee_name=t.get("assigned_to") or "unassigned",
                        flag_code="follow_up_overdue",
                        severity="medium",
                        description=f"Outreach task #{t['id']} is past due.",
                    )
                )

        # Positive email replies missing an opportunity record
        pos_emails = conn.execute(
            select(manual_email_logs).where(
                manual_email_logs.c.tenant_id == tenant_id,
                manual_email_logs.c.sentiment == "positive",
            )
        ).mappings()
        for em in pos_emails:
            if em["signal_id"] not in opp_sids:
                key = ("positive_reply_not_converted", f"email:{em['id']}")
                if key not in existing_open:
                    new_flags.append(
                        record_quality_flag(
                            conn,
                            tenant_id=tenant_id,
                            entity_type="manual_email_log",
                            entity_id=f"email:{em['id']}",
                            employee_name=em.get("sent_by") or "unknown",
                            flag_code="positive_reply_not_converted",
                            severity="high",
                            description="Positive email reply does not have an active opportunity record.",
                        )
                    )
    return new_flags
