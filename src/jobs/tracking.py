"""Observability helpers writing every stage execution and failure to PostgreSQL."""
from __future__ import annotations

import os
import re
import shutil
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, func, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert

from src.db.schema import (
    DEFAULT_TENANT_ID,
    app_settings,
    dead_letters,
    source_quotas,
    workflow_runs,
)

SECRET_ENV_KEYS = (
    "ADZUNA_APP_ID",
    "ADZUNA_APP_KEY",
    "REDDIT_CLIENT_ID",
    "REDDIT_CLIENT_SECRET",
    "JINA_API_KEY",
    "BRAVE_SEARCH_API_KEY",
    "SERPER_API_KEY",
    "MODEL_API_KEY",
    "DEEPSEEK_API_KEY",
    "VERIFIER_API_KEY",
    "POSTGRES_PASSWORD",
    "DATABASE_URL",
    "TELEGRAM_BOT_TOKEN",
)


def sanitize_secrets(raw_text: str) -> str:
    """Scrub any configured secret value or URL credential from logs/errors."""
    clean = str(raw_text or "")
    for key in SECRET_ENV_KEYS:
        val = (os.getenv(key) or "").strip()
        if len(val) >= 4 and val in clean:
            clean = clean.replace(val, f"[REDACTED:{key}]")
    # Scrub URL query credentials like app_key=...&app_id=...
    clean = re.sub(r"(app_key|app_id|api_key|token|password)=([^&\s]+)", r"\1=[REDACTED]", clean, flags=re.I)
    clean = re.sub(r"(postgresql(?:\+\w+)?://[^:]+:)([^@]+)(@)", r"\1[REDACTED]\3", clean, flags=re.I)
    return clean


def start_workflow_run(
    engine: Engine,
    job_name: str,
    stage: str,
    trigger_type: str = "scheduled",
    tenant_id: str = DEFAULT_TENANT_ID,
) -> int:
    """Insert an in-progress row into workflow_runs and return its primary key id."""
    with engine.begin() as conn:
        row_id = conn.execute(
            workflow_runs.insert()
            .values(
                tenant_id=tenant_id,
                job_name=job_name,
                stage=stage,
                trigger_type=trigger_type,
                started_at=datetime.now(timezone.utc),
                status="running",
            )
            .returning(workflow_runs.c.id)
        ).scalar_one()
    return int(row_id)


def finish_workflow_run(
    engine: Engine,
    run_id: int,
    *,
    status: str,
    started_monotonic: float,
    input_count: int = 0,
    success_count: int = 0,
    failure_count: int = 0,
    summary_json: dict[str, Any] | None = None,
    error_message: str = "",
) -> None:
    """Complete a workflow_runs row with timings, counts, and sanitized summary."""
    duration_ms = max(0, int((time.monotonic() - started_monotonic) * 1000))
    safe_err = sanitize_secrets(error_message)[:2000]
    safe_summary = summary_json or {}
    with engine.begin() as conn:
        conn.execute(
            workflow_runs.update()
            .where(workflow_runs.c.id == run_id)
            .values(
                finished_at=datetime.now(timezone.utc),
                duration_ms=duration_ms,
                input_count=max(0, int(input_count)),
                success_count=max(0, int(success_count)),
                failure_count=max(0, int(failure_count)),
                status=status,
                summary_json=safe_summary,
                error_message=safe_err,
            )
        )


def record_dead_letter(
    engine: Engine,
    *,
    job_name: str,
    stage: str,
    source: str,
    item_id: str,
    error_type: str,
    error_message: str,
    workflow_run_id: int | None = None,
    payload: dict[str, Any] | None = None,
    dedupe_key: str | None = None,
    tenant_id: str = DEFAULT_TENANT_ID,
) -> int:
    """Record or increment a sanitized failure entry in dead_letters."""
    safe_err = sanitize_secrets(error_message)[:2000]
    safe_payload = payload or {}
    key = dedupe_key or f"{job_name}:{stage}:{source}:{item_id}:{error_type}"
    stmt = pg_insert(dead_letters).values(
        tenant_id=tenant_id,
        workflow_run_id=workflow_run_id,
        job_name=job_name,
        stage=stage,
        source=source,
        item_id=item_id,
        error_type=error_type,
        error_message=safe_err,
        payload_json=safe_payload,
        retry_count=0,
        status="pending",
        dedupe_key=key,
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=["tenant_id", "dedupe_key"],
        set_={
            "workflow_run_id": stmt.excluded.workflow_run_id,
            "error_message": stmt.excluded.error_message,
            "payload_json": stmt.excluded.payload_json,
            "status": "pending",
            "resolved_at": None,
            "retry_count": dead_letters.c.retry_count + 1,
        },
    ).returning(dead_letters.c.id)
    with engine.begin() as conn:
        dl_id = conn.execute(stmt).scalar_one()
    return int(dl_id)


def resolve_dead_letter(
    engine: Engine,
    dead_letter_id: int,
    note: str = "",
    tenant_id: str = DEFAULT_TENANT_ID,
) -> bool:
    """Mark a dead letter item resolved cleanly."""
    with engine.begin() as conn:
        res = conn.execute(
            dead_letters.update()
            .where(dead_letters.c.id == dead_letter_id, dead_letters.c.tenant_id == tenant_id)
            .values(status="resolved", resolved_at=datetime.now(timezone.utc), resolution_note=note)
        )
        return res.rowcount > 0


def upsert_source_quota(
    engine: Engine,
    *,
    source_name: str,
    period_date: str,
    calls_used: int = 0,
    calls_limit: int = 0,
    tokens_used: int = 0,
    spend_usd: float = 0.0,
    status: str = "ok",
    last_error: str = "",
    tenant_id: str = DEFAULT_TENANT_ID,
) -> None:
    """Record daily source/model quota usage and status cleanly without secrets."""
    safe_err = sanitize_secrets(last_error)[:1000]
    stmt = pg_insert(source_quotas).values(
        tenant_id=tenant_id,
        source_name=source_name,
        period_date=period_date,
        calls_used=calls_used,
        calls_limit=calls_limit,
        tokens_used=tokens_used,
        spend_usd=spend_usd,
        status=status,
        last_error=safe_err,
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=["tenant_id", "source_name", "period_date"],
        set_={
            "calls_used": func.greatest(source_quotas.c.calls_used, stmt.excluded.calls_used),
            "calls_limit": stmt.excluded.calls_limit,
            "tokens_used": func.greatest(source_quotas.c.tokens_used, stmt.excluded.tokens_used),
            "spend_usd": func.greatest(source_quotas.c.spend_usd, stmt.excluded.spend_usd),
            "status": stmt.excluded.status,
            "last_error": stmt.excluded.last_error,
            "updated_at": text("NOW()"),
        },
    )
    with engine.begin() as conn:
        conn.execute(stmt)


def get_last_job_runs(engine: Engine, tenant_id: str = DEFAULT_TENANT_ID) -> dict[str, dict[str, Any]]:
    """Return most recent started_at and status per top-level job_name from workflow_runs."""
    out: dict[str, dict[str, Any]] = {}
    with engine.connect() as conn:
        rows = conn.execute(
            select(
                workflow_runs.c.job_name,
                workflow_runs.c.status,
                workflow_runs.c.started_at,
                workflow_runs.c.finished_at,
                workflow_runs.c.input_count,
                workflow_runs.c.success_count,
                workflow_runs.c.failure_count,
            )
            .where(workflow_runs.c.tenant_id == tenant_id, workflow_runs.c.status != "running")
            .order_by(workflow_runs.c.started_at.desc())
        ).mappings()
        for r in rows:
            jn = r["job_name"]
            if jn not in out:
                out[jn] = dict(r)
    return out


def get_app_setting(engine: Engine, key: str, default: Any = None, tenant_id: str = DEFAULT_TENANT_ID) -> Any:
    with engine.connect() as conn:
        val = conn.execute(
            select(app_settings.c.value_json).where(
                app_settings.c.tenant_id == tenant_id, app_settings.c.key == key
            )
        ).scalar_one_or_none()
    return default if val is None else val


def set_app_setting(engine: Engine, key: str, value_json: dict[str, Any], tenant_id: str = DEFAULT_TENANT_ID) -> None:
    stmt = pg_insert(app_settings).values(
        tenant_id=tenant_id, key=key, value_json=value_json
    ).on_conflict_do_update(
        index_elements=["tenant_id", "key"],
        set_={"value_json": value_json, "updated_at": text("NOW()")},
    )
    with engine.begin() as conn:
        conn.execute(stmt)


def inspect_key_presence() -> dict[str, dict[str, Any]]:
    """Return present/missing status for every external credential (never exposing secret values)."""
    checks = {
        "adzuna": bool((os.getenv("ADZUNA_APP_ID") or "").strip() and (os.getenv("ADZUNA_APP_KEY") or "").strip()),
        "model_llm": bool((os.getenv("MODEL_API_KEY") or os.getenv("DEEPSEEK_API_KEY") or "").strip()),
        "reddit_oauth": bool((os.getenv("REDDIT_CLIENT_ID") or "").strip() and (os.getenv("REDDIT_CLIENT_SECRET") or "").strip()),
        "verifier_api": bool((os.getenv("VERIFIER_API_KEY") or "").strip()),
        "telegram": bool((os.getenv("TELEGRAM_BOT_TOKEN") or "").strip() and (os.getenv("TELEGRAM_CHAT_ID") or "").strip()),
        "database": bool((os.getenv("DATABASE_URL") or "").strip()),
    }
    return {
        name: {"status": "present" if ok else "missing", "configured": ok}
        for name, ok in checks.items()
    }


def get_disk_free_gb(path: Path | None = None) -> float:
    usage = shutil.disk_usage(str(path or Path.cwd()))
    return round(usage.free / (1024 ** 3), 2)
