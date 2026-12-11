"""APScheduler orchestration with single-run startup catch-up and Postgres advisory locks."""
from __future__ import annotations

import logging
import os
import subprocess
import threading
import zlib
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable
from zoneinfo import ZoneInfo

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger
from sqlalchemy import Engine, text

from src.db.schema import DEFAULT_TENANT_ID, workflow_runs
from src.jobs.pipeline_jobs import (
    IST_TZ,
    run_build_call_list_job,
    run_collect_signals_job,
    run_health_check_job,
    run_morning_digest_job,
    run_process_pipeline_job,
    run_reply_reader_job,
    run_weekly_learning_report_job,
)
from src.jobs.tracking import get_last_job_runs

logger = logging.getLogger("denialsdoctor.scheduler")


@dataclass(frozen=True)
class ScheduledJobSpec:
    job_name: str
    trigger: Any
    fn: Callable[..., dict[str, Any]]
    catchup_lookback: timedelta
    allow_startup_catchup: bool = True


def build_job_specs() -> list[ScheduledJobSpec]:
    """Return exact schedule definitions per Part 1 Section 1.3 (IST)."""
    tz_name = (os.getenv("SCHEDULER_TIMEZONE") or "Asia/Kolkata").strip()
    tz = ZoneInfo(tz_name)
    return [
        ScheduledJobSpec(
            job_name="collect_signals",
            trigger=CronTrigger(hour="8,20", minute=0, timezone=tz),
            fn=run_collect_signals_job,
            catchup_lookback=timedelta(hours=13),
            allow_startup_catchup=True,
        ),
        ScheduledJobSpec(
            job_name="process_pipeline",
            trigger=CronTrigger(hour="8,20", minute=20, timezone=tz),
            fn=run_process_pipeline_job,
            catchup_lookback=timedelta(hours=13),
            allow_startup_catchup=True,
        ),
        ScheduledJobSpec(
            job_name="build_call_list",
            trigger=CronTrigger(hour=18, minute=30, timezone=tz),
            fn=run_build_call_list_job,
            catchup_lookback=timedelta(hours=25),
            allow_startup_catchup=True,
        ),
        ScheduledJobSpec(
            job_name="reply_reader",
            trigger=IntervalTrigger(minutes=5, timezone=tz),
            fn=run_reply_reader_job,
            catchup_lookback=timedelta(minutes=10),
            allow_startup_catchup=False,
        ),
        ScheduledJobSpec(
            job_name="health_check",
            trigger=IntervalTrigger(hours=1, timezone=tz),
            fn=run_health_check_job,
            catchup_lookback=timedelta(hours=2),
            allow_startup_catchup=True,
        ),
        ScheduledJobSpec(
            job_name="morning_digest",
            trigger=CronTrigger(hour=9, minute=0, timezone=tz),
            fn=run_morning_digest_job,
            catchup_lookback=timedelta(hours=25),
            allow_startup_catchup=False,
        ),
        ScheduledJobSpec(
            job_name="weekly_learning_report",
            trigger=CronTrigger(day_of_week="mon", hour=9, minute=0, timezone=tz),
            fn=run_weekly_learning_report_job,
            catchup_lookback=timedelta(days=8),
            allow_startup_catchup=False,
        ),
    ]


def latest_scheduled_slot(spec: ScheduledJobSpec, now_utc: datetime) -> datetime | None:
    """Compute the most recent scheduled fire time at or before now_utc."""
    if isinstance(spec.trigger, IntervalTrigger):
        return now_utc - timedelta(seconds=spec.trigger.interval_length)
    now_tz = now_utc.astimezone(IST_TZ)
    cursor = now_tz - spec.catchup_lookback
    prev_fire: datetime | None = None
    last_good: datetime | None = None
    for _ in range(32):
        nxt = spec.trigger.get_next_fire_time(prev_fire, cursor)
        if nxt is None or nxt > now_tz:
            break
        last_good = nxt.astimezone(timezone.utc)
        prev_fire = nxt
        cursor = nxt + timedelta(seconds=1)
    return last_good


def compute_startup_catchups(
    engine: Engine,
    specs: list[ScheduledJobSpec] | None = None,
    now_utc: datetime | None = None,
    tenant_id: str = DEFAULT_TENANT_ID,
) -> list[ScheduledJobSpec]:
    """Identify missed jobs while PC was off; each runs AT MOST ONCE regardless of how many slots passed."""
    now = now_utc or datetime.now(timezone.utc)
    last_runs = get_last_job_runs(engine, tenant_id=tenant_id)
    due: list[ScheduledJobSpec] = []
    for spec in (specs or build_job_specs()):
        if not spec.allow_startup_catchup:
            continue
        last_info = last_runs.get(spec.job_name)
        if last_info is None:
            due.append(spec)
            continue
        if (last_info.get("status") or "").lower() == "interrupted":
            due.append(spec)
            continue
        last_started = last_info.get("started_at")
        if last_started is None:
            due.append(spec)
            continue
        slot = latest_scheduled_slot(spec, now)
        if slot is not None and last_started < slot:
            due.append(spec)
    return due


class ConsoleScheduler:
    """Manages APScheduler lifecycle, Postgres advisory locking, and single startup catch-up."""

    def __init__(
        self,
        engine: Engine,
        *,
        tenant_id: str = DEFAULT_TENANT_ID,
        run_catchup_on_start: bool = True,
        keep_wsl_alive: bool = False,
    ) -> None:
        self.engine = engine
        self.tenant_id = tenant_id
        self.run_catchup_on_start = run_catchup_on_start
        self.keep_wsl_alive = keep_wsl_alive
        self.specs = build_job_specs()
        self.scheduler = BackgroundScheduler(
            timezone=IST_TZ,
            job_defaults={"coalesce": True, "max_instances": 1, "misfire_grace_time": 300},
        )
        self._catchup_thread: threading.Thread | None = None
        self._wsl_proc: subprocess.Popen[bytes] | None = None
        self._pipeline_lock = threading.Lock()
        self._started = False

    def ensure_wsl_keepalive(self) -> None:
        """Hold a lightweight WSL2 Ubuntu sleep process so Docker/Postgres never idle-suspends."""
        if not self.keep_wsl_alive or os.name != "nt":
            return
        if self._wsl_proc is not None and self._wsl_proc.poll() is None:
            return
        try:
            creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) | getattr(
                subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200
            )
            self._wsl_proc = subprocess.Popen(
                ["wsl.exe", "-d", "Ubuntu", "--", "sleep", "infinity"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creation_flags,
            )
        except OSError as exc:
            logger.warning("Failed to start WSL keepalive handle: %s", exc)

    def _cleanup_orphaned_runs(self) -> None:
        """Mark stale 'running' rows from a worker/host restart as 'interrupted' (never failed, no dead letter)."""
        with self.engine.begin() as conn:
            conn.execute(
                workflow_runs.update()
                .where(workflow_runs.c.tenant_id == self.tenant_id, workflow_runs.c.status == "running")
                .values(status="interrupted", finished_at=text("NOW()"), error_message="Interrupted by worker restart")
            )

    def _run_with_lock(self, spec: ScheduledJobSpec, trigger_type: str) -> dict[str, Any]:
        is_pipeline_job = spec.job_name in {"collect_signals", "process_pipeline", "build_call_list"}
        lock_name = "pipeline_io" if is_pipeline_job else spec.job_name
        lock_id = zlib.crc32(f"{self.tenant_id}:{lock_name}".encode("utf-8")) & 0x7FFFFFFF

        def _exec_under_pg_lock() -> dict[str, Any]:
            with self.engine.connect() as lock_conn:
                if is_pipeline_job:
                    lock_conn.execute(text("SELECT pg_advisory_lock(:lid)"), {"lid": lock_id})
                    acquired = True
                else:
                    acquired = bool(lock_conn.execute(text("SELECT pg_try_advisory_lock(:lid)"), {"lid": lock_id}).scalar())
                if not acquired:
                    logger.info("Skipping %s (%s): advisory lock held by another worker", spec.job_name, trigger_type)
                    return {"status": "skipped", "reason": "lock_held"}
                try:
                    return spec.fn(self.engine, trigger_type=trigger_type, tenant_id=self.tenant_id)
                finally:
                    lock_conn.execute(text("SELECT pg_advisory_unlock(:lid)"), {"lid": lock_id})
                    lock_conn.commit()

        if is_pipeline_job:
            with self._pipeline_lock:
                return _exec_under_pg_lock()
        return _exec_under_pg_lock()

    def _run_startup_catchups(self) -> None:
        due = compute_startup_catchups(self.engine, self.specs, tenant_id=self.tenant_id)
        if not due:
            return
        # Run health check first, then collect, then process_pipeline, then call list once cleanly
        order = {"health_check": 0, "collect_signals": 1, "process_pipeline": 2, "build_call_list": 3}
        due.sort(key=lambda s: order.get(s.job_name, 9))
        for spec in due:
            try:
                self._run_with_lock(spec, "startup_catchup")
            except Exception as exc:
                logger.exception("Startup catchup failed for %s: %s", spec.job_name, exc)

    def start(self) -> None:
        if self._started:
            return
        self.ensure_wsl_keepalive()
        if self.run_catchup_on_start:
            self._cleanup_orphaned_runs()
        for spec in self.specs:
            self.scheduler.add_job(
                lambda s=spec: self._run_with_lock(s, "scheduled"),
                trigger=spec.trigger,
                id=spec.job_name,
                name=spec.job_name,
                replace_existing=True,
                coalesce=True,
                max_instances=1,
            )
        self.scheduler.start()
        self._started = True
        if self.run_catchup_on_start:
            self._catchup_thread = threading.Thread(
                target=self._run_startup_catchups, name="dd-startup-catchup", daemon=True
            )
            self._catchup_thread.start()

    def shutdown(self) -> None:
        if self._started:
            self.scheduler.shutdown(wait=False)
            self._started = False
        if self._wsl_proc is not None:
            try:
                self._wsl_proc.terminate()
            except OSError:
                pass
            self._wsl_proc = None

    def list_jobs(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for job in self.scheduler.get_jobs():
            nxt = job.next_run_time
            out.append(
                {
                    "id": job.id,
                    "name": job.name,
                    "next_run_ist": nxt.astimezone(IST_TZ).isoformat() if nxt else None,
                    "trigger": str(job.trigger),
                }
            )
        return out
