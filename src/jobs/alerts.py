"""Alert dispatcher enforcing Section 1.5 notification policy and 6h deduplication."""
from __future__ import annotations

import os
import smtplib
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from typing import Any, Callable

import requests
from sqlalchemy import Engine, select

from src.common import load_env
from src.db.labels import human_reason_label
from src.db.schema import DEFAULT_TENANT_ID, notifications_log
from src.jobs.tracking import sanitize_secrets

ALERT_TIMEOUT_SECONDS = 12


def _record_notification(
    engine: Engine,
    *,
    alert_key: str,
    channel: str,
    recipient: str,
    subject: str,
    body: str,
    status: str,
    error_message: str = "",
    tenant_id: str = DEFAULT_TENANT_ID,
) -> int:
    with engine.begin() as conn:
        row_id = conn.execute(
            notifications_log.insert()
            .values(
                tenant_id=tenant_id,
                alert_key=alert_key,
                channel=channel,
                recipient=sanitize_secrets(recipient)[:120],
                subject=sanitize_secrets(subject)[:240],
                body=sanitize_secrets(body)[:4000],
                status=status,
                sent_at=datetime.now(timezone.utc),
                error_message=sanitize_secrets(error_message)[:1000],
            )
            .returning(notifications_log.c.id)
        ).scalar_one()
    return int(row_id)


def _recently_sent(
    engine: Engine,
    alert_key: str,
    *,
    within_hours: float | None = 6.0,
    channel: str | None = None,
    tenant_id: str = DEFAULT_TENANT_ID,
) -> bool:
    stmt = select(notifications_log.c.id).where(
        notifications_log.c.tenant_id == tenant_id,
        notifications_log.c.alert_key == alert_key,
        notifications_log.c.status == "sent",
    )
    if channel:
        stmt = stmt.where(notifications_log.c.channel == channel)
    if within_hours is not None:
        cutoff = datetime.now(timezone.utc) - timedelta(hours=within_hours)
        stmt = stmt.where(notifications_log.c.sent_at >= cutoff)
    with engine.connect() as conn:
        return conn.execute(stmt.limit(1)).first() is not None


def _send_telegram(
    text_body: str,
    *,
    post_fn: Callable[..., Any] | None = None,
) -> tuple[bool, str, str]:
    load_env()
    token = (os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
    chat_id = (os.getenv("TELEGRAM_CHAT_ID") or "").strip()
    if not token or not chat_id:
        return False, "", "not_configured"
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    sender = post_fn or requests.post
    try:
        resp = sender(url, json={"chat_id": chat_id, "text": text_body}, timeout=ALERT_TIMEOUT_SECONDS)
        if 200 <= getattr(resp, "status_code", 0) < 300:
            return True, chat_id, ""
        return False, chat_id, f"http_{getattr(resp, 'status_code', 'err')}: {str(getattr(resp, 'text', ''))[:200]}"
    except Exception as exc:
        return False, chat_id, sanitize_secrets(str(exc))


def _send_email_alert(
    subject: str,
    text_body: str,
    *,
    smtp_factory: Callable[..., Any] | None = None,
) -> tuple[bool, str, str]:
    load_env()
    to_addr = (os.getenv("ALERT_EMAIL_TO") or "").strip()
    smtp_host = (os.getenv("SMTP_HOST") or "").strip()
    smtp_port = int((os.getenv("SMTP_PORT") or "587").strip() or "587")
    smtp_user = (os.getenv("SMTP_USER") or "").strip()
    smtp_pass = (os.getenv("SMTP_PASSWORD") or "").strip()
    from_addr = (os.getenv("SMTP_FROM") or smtp_user or to_addr).strip()
    if not to_addr:
        return False, "", "alert_email_to_not_configured"
    if not smtp_host:
        return False, to_addr, "smtp_not_configured"

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = from_addr
    msg["To"] = to_addr
    msg.set_content(text_body)
    try:
        cls = smtp_factory or smtplib.SMTP
        with cls(smtp_host, smtp_port, timeout=ALERT_TIMEOUT_SECONDS) as server:
            if hasattr(server, "starttls"):
                server.starttls()
            if smtp_user and smtp_pass and hasattr(server, "login"):
                server.login(smtp_user, smtp_pass)
            server.send_message(msg)
        return True, to_addr, ""
    except Exception as exc:
        return False, to_addr, sanitize_secrets(str(exc))


def format_hot_lead_alert(lead: dict[str, Any], reply_text: str, *, base_url: str = "http://localhost:3000") -> str:
    """Format hot-lead alert verbatim per Part 1 Section 1.5."""
    org = (lead.get("organisation") or "").strip() or "Unknown practice"
    city = (lead.get("city") or "").strip()
    state = (lead.get("state") or "").strip()
    loc = ", ".join(x for x in (city, state) if x) or "US"
    sig_title = (lead.get("job_title") or lead.get("signal_job_title") or "billing role").strip()
    sig_date = (lead.get("signal_date") or "").strip()
    why = f"hiring {sig_title}" + (f" (posted {sig_date})" if sig_date else "")
    score = str(lead.get("score") or lead.get("score_num") or "0")
    contact = (lead.get("contact_title") or lead.get("contact_name") or lead.get("authorized_official_name") or "Office manager").strip()
    phone = (lead.get("phone") or lead.get("npi_phone") or "No phone").strip()
    sid = (lead.get("signal_id") or "").strip()
    return (
        f"HOT LEAD: {org} ({loc})\n"
        f'They said: "{reply_text.strip()}"\n'
        f"Why we contacted them: {why}\n"
        f"Score: {score} \u00b7 Contact: {contact} \u00b7 {phone}\n"
        f"Open: {base_url.rstrip('/')}/leads/{sid}"
    )


def send_connection_test_alert(
    engine: Engine,
    *,
    tenant_id: str = DEFAULT_TENANT_ID,
    post_fn: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Send one-time 'DenialsDoctor console connected' test ping when Telegram creds exist."""
    alert_key = "system:connected_test"
    if _recently_sent(engine, alert_key, within_hours=None, channel="telegram", tenant_id=tenant_id):
        return {"status": "already_sent", "sent": False}

    body = "DenialsDoctor console connected"
    ok, recip, err = _send_telegram(body, post_fn=post_fn)
    if err == "not_configured":
        return {"status": "not_configured", "sent": False, "reason": "TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID missing"}

    _record_notification(
        engine,
        alert_key=alert_key,
        channel="telegram",
        recipient=recip,
        subject="Console connected",
        body=body,
        status="sent" if ok else "failed",
        error_message=err,
        tenant_id=tenant_id,
    )
    return {"status": "sent" if ok else "failed", "sent": ok, "error": err}


def send_hot_lead_alert(
    engine: Engine,
    lead: dict[str, Any],
    *,
    reply_text: str,
    reply_class: str = "positive",
    tenant_id: str = DEFAULT_TENANT_ID,
    post_fn: Callable[..., Any] | None = None,
    smtp_factory: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Send Section 1.5 positive/question/referral/meeting alert (Telegram + optional email)."""
    allowed = {"positive", "question", "referral", "interested", "meeting_booked"}
    if reply_class.strip().lower() not in allowed:
        return {"status": "suppressed_by_policy", "sent": False}

    sid = (lead.get("signal_id") or "").strip()
    alert_key = f"hot_lead:{sid}:{reply_class.strip().lower()}"
    if _recently_sent(engine, alert_key, within_hours=6.0, tenant_id=tenant_id):
        return {"status": "deduped", "sent": False}

    body = format_hot_lead_alert(lead, reply_text)
    subject = f"HOT LEAD: {lead.get('organisation', '')}"
    results: dict[str, Any] = {}

    tg_ok, tg_recip, tg_err = _send_telegram(body, post_fn=post_fn)
    if tg_err != "not_configured":
        _record_notification(
            engine,
            alert_key=alert_key,
            channel="telegram",
            recipient=tg_recip,
            subject=subject,
            body=body,
            status="sent" if tg_ok else "failed",
            error_message=tg_err,
            tenant_id=tenant_id,
        )
        results["telegram"] = "sent" if tg_ok else f"failed:{tg_err}"
    else:
        results["telegram"] = "not_configured"

    em_ok, em_recip, em_err = _send_email_alert(subject, body, smtp_factory=smtp_factory)
    if em_err not in ("alert_email_to_not_configured", "smtp_not_configured"):
        _record_notification(
            engine,
            alert_key=alert_key,
            channel="email",
            recipient=em_recip,
            subject=subject,
            body=body,
            status="sent" if em_ok else "failed",
            error_message=em_err,
            tenant_id=tenant_id,
        )
        results["email"] = "sent" if em_ok else f"failed:{em_err}"
    else:
        results["email"] = em_err

    return {"status": "sent" if (tg_ok or em_ok) else "logged_unconfigured", "sent": tg_ok or em_ok, "channels": results, "body": body}


def send_system_guardrail_alert(
    engine: Engine,
    *,
    issue_key: str,
    message: str,
    tenant_id: str = DEFAULT_TENANT_ID,
    post_fn: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Alert on guardrail pause, expired key, or total source outage — at most once per 6 hours."""
    alert_key = f"guardrail:{issue_key}"
    if _recently_sent(engine, alert_key, within_hours=6.0, channel="telegram", tenant_id=tenant_id):
        return {"status": "throttled_6h", "sent": False}

    clean_msg = sanitize_secrets(message).strip()
    body = f"SYSTEM ALERT ({human_reason_label(issue_key)}): {clean_msg}"
    tg_ok, tg_recip, tg_err = _send_telegram(body, post_fn=post_fn)
    if tg_err == "not_configured":
        return {"status": "not_configured", "sent": False}

    _record_notification(
        engine,
        alert_key=alert_key,
        channel="telegram",
        recipient=tg_recip,
        subject=f"System guardrail: {issue_key}",
        body=body,
        status="sent" if tg_ok else "failed",
        error_message=tg_err,
        tenant_id=tenant_id,
    )
    return {"status": "sent" if tg_ok else "failed", "sent": tg_ok, "error": tg_err}


def send_callback_due_alert(
    engine: Engine,
    lead: dict[str, Any],
    *,
    due_at_utc: datetime,
    tenant_id: str = DEFAULT_TENANT_ID,
    post_fn: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Send Telegram reminder ~15 minutes before callback_due_at."""
    sid = (lead.get("signal_id") or "").strip()
    alert_key = f"callback:{sid}:{due_at_utc.strftime('%Y%m%d%H%M')}"
    if _recently_sent(engine, alert_key, within_hours=24.0, channel="telegram", tenant_id=tenant_id):
        return {"status": "deduped", "sent": False}

    body = (
        f"CALLBACK DUE SOON: {lead.get('organisation', '')} ({lead.get('city', '')}, {lead.get('state', '')})\n"
        f"Due (UTC): {due_at_utc.strftime('%Y-%m-%d %H:%M')}\n"
        f"Phone: {lead.get('phone') or lead.get('npi_phone') or 'No phone'}\n"
        f"Open: http://localhost:3000/leads/{sid}"
    )
    tg_ok, tg_recip, tg_err = _send_telegram(body, post_fn=post_fn)
    if tg_err == "not_configured":
        return {"status": "not_configured", "sent": False}
    _record_notification(
        engine,
        alert_key=alert_key,
        channel="telegram",
        recipient=tg_recip,
        subject="Callback due",
        body=body,
        status="sent" if tg_ok else "failed",
        error_message=tg_err,
        tenant_id=tenant_id,
    )
    return {"status": "sent" if tg_ok else "failed", "sent": tg_ok}
