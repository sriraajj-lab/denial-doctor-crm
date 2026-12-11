"""Stage 2: LLM Signal Classifier with strict JSON schema & cost/call caps (Section 4 Stage 2)."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Literal

from openai import OpenAI, RateLimitError
from pydantic import BaseModel, Field, ValidationError

from src.common import (
    DATA_DIR,
    LEADS_FIELDS,
    REVIEW_QUEUE_FIELDS,
    append_run_log,
    load_env,
    log_error,
    read_csv_rows,
    today_iso,
    upsert_csv_rows,
    utc_now_iso,
    write_csv_rows,
)

# Verified DeepSeek V4.1 Flash pricing peak rates (USD per 1M tokens) as conservative ceiling
_PEAK_INPUT_USD_PER_M = 0.30
_PEAK_OUTPUT_USD_PER_M = 1.20


class ClassificationOutput(BaseModel):
    classification: Literal[
        "active_service_buyer",
        "active_hiring_need",
        "peer_discussion",
        "patient",
        "student",
        "vendor_promo",
        "unclear",
    ]
    confidence: int = Field(ge=0, le=100)
    buyer_role: Literal["owner", "administrator", "practice_manager", "billing_manager", "biller", "unknown"]
    pain_summary: str
    urgency_words_found: list[str]
    reason: str


SYSTEM_PROMPT = """You classify US healthcare revenue cycle / medical billing buying signals.
Return ONLY a single JSON object matching this exact schema:
{
  "classification": "active_service_buyer | active_hiring_need | peer_discussion | patient | student | vendor_promo | unclear",
  "confidence": 0-100,
  "buyer_role": "owner | administrator | practice_manager | billing_manager | biller | unknown",
  "pain_summary": "max 15 words, grounded strictly in the quote",
  "urgency_words_found": ["string"],
  "reason": "max 25 words"
}
Rules:
- active_hiring_need: independent practice actively hiring RCM/billing/denial/AR staff.
- active_service_buyer: clinic owner/manager/biller asking for help with current denials, AR backlog, prior auth or payer delays.
- Do NOT invent details absent from the input text."""


def _build_prompt_context(row: dict[str, Any]) -> str:
    payload = (
        f"Source: {row.get('source_type', '')}\n"
        f"Title: {row.get('job_title', '')}\n"
        f"Organisation: {row.get('organisation', '')}\n"
        f"Quote: {row.get('quote', '')}"
    )
    # Keep strict < 1,200 char budget per spec Section 4 Stage 2
    return payload[:1190]


def _estimate_call_cost_usd(prompt_tokens: int, completion_tokens: int) -> float:
    return (prompt_tokens * _PEAK_INPUT_USD_PER_M + completion_tokens * _PEAK_OUTPUT_USD_PER_M) / 1_000_000.0


def _call_model_once(
    client: Any,
    model_id: str,
    context_text: str,
) -> tuple[str, int, int]:
    kwargs: dict[str, Any] = {
        "model": model_id,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": f"Classify this signal:\n{context_text}"},
        ],
        "temperature": 0,
        "max_tokens": 1024,
        "response_format": {"type": "json_object"},
    }
    # DeepSeek V4 thinking-capable models enable thinking by default, ignoring temperature=0 unless disabled.
    if "flash" in model_id.lower() or "v4" in model_id.lower():
        kwargs["extra_body"] = {"thinking": {"type": "disabled"}}

    try:
        resp = client.chat.completions.create(**kwargs)
    except Exception:
        if "extra_body" in kwargs:
            kwargs.pop("extra_body", None)
            resp = client.chat.completions.create(**kwargs)
        else:
            raise

    content = (resp.choices[0].message.content or "").strip()
    usage = getattr(resp, "usage", None)
    p_tok = int(getattr(usage, "prompt_tokens", 0) or max(1, len(context_text) // 4))
    c_tok = int(getattr(usage, "completion_tokens", 0) or max(1, len(content) // 4))
    return content, p_tok, c_tok


def classify_one_signal(
    row: dict[str, Any],
    client: Any,
    model_id: str,
    data_dir: Path,
    min_delay_sec: float = 0.0,
) -> tuple[ClassificationOutput | None, float, int, int, str]:
    """Classify a single signal with 1 retry on invalid JSON.

    Returns (model_obj, cost_usd, calls_used, json_retries, fatal_quota_err).
    """
    sig_id = row.get("signal_id", "")
    ctx = _build_prompt_context(row)
    total_cost = 0.0
    calls_used = 0
    json_retries = 0

    for attempt in range(2):
        if min_delay_sec > 0 and calls_used > 0:
            time.sleep(min_delay_sec)
        calls_used += 1
        try:
            raw_json, p_tok, c_tok = _call_model_once(client, model_id, ctx)
            total_cost += _estimate_call_cost_usd(p_tok, c_tok)
        except Exception as exc:
            err_str = str(exc)
            is_quota_or_429 = isinstance(exc, RateLimitError) or any(
                tok in err_str.lower() for tok in ("429", "rate limit", "rate_limit", "quota", "insufficient_quota")
            )
            err_type = "http_429_or_quota" if is_quota_or_429 else "api_error"
            log_error("stage2:classify", model_id, sig_id, err_type, err_str, path=data_dir / "errors.csv")
            if is_quota_or_429:
                return None, total_cost, calls_used, json_retries, err_str[:300]
            return None, total_cost, calls_used, json_retries, ""

        try:
            parsed = json.loads(raw_json)
            validated = ClassificationOutput.model_validate(parsed)
            return validated, total_cost, calls_used, json_retries, ""
        except (json.JSONDecodeError, ValidationError) as exc:
            if attempt == 0:
                json_retries += 1
                continue
            log_error(
                "stage2:classify",
                model_id,
                sig_id,
                "invalid_json_after_retry",
                f"{exc} | raw={raw_json[:200]}",
                path=data_dir / "errors.csv",
            )
            return None, total_cost, calls_used, json_retries, ""

    return None, total_cost, calls_used, json_retries, ""


def _daily_spend_state_path(data_dir: Path) -> Path:
    return data_dir / ".classifier_spend.json"


def _load_daily_spend(data_dir: Path) -> float:
    p = _daily_spend_state_path(data_dir)
    if not p.exists():
        return 0.0
    try:
        obj = json.loads(p.read_text(encoding="utf-8"))
        if obj.get("date") == today_iso():
            return float(obj.get("spend_usd", 0.0))
    except Exception:
        pass
    return 0.0


def _save_daily_spend(data_dir: Path, spend_usd: float) -> None:
    p = _daily_spend_state_path(data_dir)
    p.write_text(json.dumps({"date": today_iso(), "spend_usd": round(spend_usd, 6)}), encoding="utf-8")


def run_classifier(
    data_dir: Path | None = None,
    client: Any | None = None,
) -> dict[str, Any]:
    """Classify accepted signals not yet in leads.csv or review_queue.csv."""
    load_env()
    target_dir = data_dir or DATA_DIR
    accepted = read_csv_rows(target_dir / "signals_accepted.csv")
    accepted_ids = {r.get("signal_id") for r in accepted if r.get("signal_id")}

    # Prune previously classified rows that were rejected on a subsequent Stage 1 Gate re-run
    existing_leads = [r for r in read_csv_rows(target_dir / "leads.csv") if r.get("signal_id") in accepted_ids]
    existing_review = [r for r in read_csv_rows(target_dir / "review_queue.csv") if r.get("signal_id") in accepted_ids]
    if (target_dir / "leads.csv").exists():
        write_csv_rows(target_dir / "leads.csv", LEADS_FIELDS, existing_leads)
    if (target_dir / "review_queue.csv").exists():
        write_csv_rows(target_dir / "review_queue.csv", REVIEW_QUEUE_FIELDS, existing_review)

    done_ids = {r.get("signal_id") for r in existing_leads if r.get("signal_id")} | {
        r.get("signal_id") for r in existing_review if r.get("signal_id")
    }

    pending = [r for r in accepted if r.get("signal_id") not in done_ids]
    provider = (os.getenv("MODEL_PROVIDER") or "openai_compat").strip()
    model_id = (os.getenv("MODEL_ID") or "").strip()
    base_url = (os.getenv("MODEL_BASE_URL") or "").strip()
    spend_cap = float(os.getenv("MODEL_DAILY_SPEND_CAP_USD", "1.00"))
    max_calls = int(os.getenv("MODEL_MAX_CALLS_PER_RUN", "300"))

    if pending and not model_id:
        err = "MODEL_ID not set in environment/.env"
        log_error("stage2:classify", provider, "", "missing_model_id", err, path=target_dir / "errors.csv")
        append_run_log(
            "stage2:classify",
            "not_configured",
            len(pending),
            0,
            error=err,
            path=target_dir / "run_log.csv",
        )
        return {"status": "not_configured", "classified_buyer": 0, "review_queue": 0, "skipped_other": 0, "calls": 0}

    if client is None and pending:
        api_key = (os.getenv("MODEL_API_KEY") or os.getenv("GROQ_API_KEY") or os.getenv("DEEPSEEK_API_KEY") or "").strip()
        if not api_key or not base_url:
            err = "MODEL_API_KEY (or GROQ_API_KEY/DEEPSEEK_API_KEY) or MODEL_BASE_URL not set in environment/.env"
            log_error("stage2:classify", provider, "", "missing_credentials", err, path=target_dir / "errors.csv")
            append_run_log(
                "stage2:classify",
                "not_configured",
                len(pending),
                0,
                error=err,
                path=target_dir / "run_log.csv",
            )
            return {"status": "not_configured", "classified_buyer": 0, "review_queue": 0, "skipped_other": 0, "calls": 0}
        client = OpenAI(api_key=api_key, base_url=base_url)

    default_delay = "4.5" if provider.lower() == "groq" else "2.0"
    min_delay = float(os.getenv("MODEL_MIN_DELAY_SECONDS", default_delay))

    spent_today = _load_daily_spend(target_dir)
    calls_made = 0
    json_retries_total = 0
    new_buyers: list[dict[str, Any]] = []
    new_review: list[dict[str, Any]] = []
    skipped_other = 0
    stopped_reason = ""

    for idx, row in enumerate(pending):
        if calls_made >= max_calls:
            stopped_reason = f"Hit MODEL_MAX_CALLS_PER_RUN ({max_calls})"
            log_error("stage2:classify", model_id, row.get("signal_id", ""), "max_calls_reached", stopped_reason, path=target_dir / "errors.csv")
            break
        if spent_today >= spend_cap:
            stopped_reason = f"Hit MODEL_DAILY_SPEND_CAP_USD ({spend_cap:.2f})"
            log_error("stage2:classify", model_id, row.get("signal_id", ""), "spend_cap_reached", stopped_reason, path=target_dir / "errors.csv")
            break
        if idx > 0 and min_delay > 0 and client is not None:
            time.sleep(min_delay)

        out, cost, used, j_retries, fatal_err = classify_one_signal(
            row, client=client, model_id=model_id, data_dir=target_dir, min_delay_sec=min_delay
        )
        calls_made += used
        json_retries_total += j_retries
        if provider.lower() != "groq":
            spent_today += cost
            _save_daily_spend(target_dir, spent_today)
        if fatal_err:
            stopped_reason = f"Rate/quota stop: {fatal_err}"
            break

        if out is None:
            continue

        if out.classification == "unclear":
            rev_row = dict(row)
            rev_row.update(
                {
                    "classification": out.classification,
                    "confidence": str(out.confidence),
                    "buyer_role": out.buyer_role,
                    "pain_summary": out.pain_summary,
                    "urgency_words_found": "|".join(out.urgency_words_found),
                    "reason": out.reason,
                    "classified_at": utc_now_iso(),
                }
            )
            new_review.append(rev_row)
        elif out.classification in ("active_service_buyer", "active_hiring_need") and out.confidence >= 70:
            lead_row = dict(row)
            lead_row.update(
                {
                    "classification": out.classification,
                    "confidence": str(out.confidence),
                    "buyer_role": out.buyer_role,
                    "pain_summary": out.pain_summary,
                    "urgency_words_found": "|".join(out.urgency_words_found),
                    "classify_reason": out.reason,
                }
            )
            new_buyers.append(lead_row)
        else:
            skipped_other += 1

    if new_buyers:
        upsert_csv_rows(target_dir / "leads.csv", LEADS_FIELDS, new_buyers, "signal_id")
    elif not (target_dir / "leads.csv").exists():
        write_csv_rows(target_dir / "leads.csv", LEADS_FIELDS, [])

    if new_review:
        upsert_csv_rows(target_dir / "review_queue.csv", REVIEW_QUEUE_FIELDS, new_review, "signal_id")
    elif not (target_dir / "review_queue.csv").exists():
        write_csv_rows(target_dir / "review_queue.csv", REVIEW_QUEUE_FIELDS, [])

    status = "stopped_cap" if stopped_reason else "ok"
    append_run_log(
        component="stage2:classify",
        status=status,
        rows_in=len(pending),
        rows_out=len(new_buyers),
        error=stopped_reason,
        notes=f"provider={provider}, model={model_id}, review_queue={len(new_review)}, non_buyer_dropped={skipped_other}, calls={calls_made}, json_retries={json_retries_total}, est_spend_usd={spent_today:.6f}",
        path=target_dir / "run_log.csv",
    )

    return {
        "status": status,
        "provider": provider,
        "model_id": model_id,
        "pending": len(pending),
        "classified_buyer": len(new_buyers),
        "review_queue": len(new_review),
        "skipped_other": skipped_other,
        "calls": calls_made,
        "json_retries": json_retries_total,
        "spend_usd_today": round(spent_today, 6),
        "stopped_reason": stopped_reason,
    }
