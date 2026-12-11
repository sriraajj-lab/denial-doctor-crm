"""CLI entrypoint to run scheduled jobs manually or inspect scheduler catch-ups."""
from __future__ import annotations

import argparse
import json
import sys

from src.common import load_env
from src.db.schema import create_schema
from src.db.session import create_db_engine
from src.jobs.pipeline_jobs import (
    run_build_call_list_job,
    run_collect_signals_job,
    run_health_check_job,
    run_morning_digest_job,
    run_process_pipeline_job,
    run_reply_reader_job,
    run_weekly_learning_report_job,
)
from src.jobs.scheduler import compute_startup_catchups


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="DenialsDoctor Scheduler Jobs CLI")
    parser.add_argument(
        "job",
        choices=[
            "collect", "process", "call-list", "health", "replies",
            "digest", "weekly-report", "due-catchups",
        ],
    )
    parser.add_argument("--trigger", default="manual", choices=["manual", "scheduled", "startup_catchup"])
    args = parser.parse_args(argv)

    load_env()
    engine = create_db_engine()
    create_schema(engine)

    if args.job == "due-catchups":
        due = [s.job_name for s in compute_startup_catchups(engine)]
        print(json.dumps({"due_catchup_jobs": due}, indent=2))
        return 0

    fn_map = {
        "collect": run_collect_signals_job,
        "process": run_process_pipeline_job,
        "call-list": run_build_call_list_job,
        "health": run_health_check_job,
        "replies": run_reply_reader_job,
        "digest": run_morning_digest_job,
        "weekly-report": run_weekly_learning_report_job,
    }
    res = fn_map[args.job](engine, trigger_type=args.trigger)
    print(json.dumps(res, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
