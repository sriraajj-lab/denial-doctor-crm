"""CLI entrypoint orchestrating Phase 0 stages cleanly."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from src.adapters.runner import run_all_adapters
from src.common import DATA_DIR, FIXTURES_DIR, OUTREACH_DIR, REPORTS_DIR, load_env
from src.pipeline.classify import run_classifier
from src.pipeline.contacts import run_contact_finder
from src.pipeline.drafts import run_draft_generator
from src.pipeline.gate import run_gate
from src.pipeline.resolve import run_resolver
from src.pipeline.score import run_scorer
from src.pipeline.select import run_selection
from src.pipeline.verify import run_email_verifier, verify_cp6_fixtures


def run_full_pipeline(
    collect: bool = True,
    adapters: list[str] | None = None,
    verify_urls: bool = True,
    data_dir: Path | None = None,
    outreach_dir: Path | None = None,
) -> dict[str, object]:
    """Run collection (optional) + deterministic stages 1 through 7."""
    load_env()
    t_data = data_dir or DATA_DIR
    t_outreach = outreach_dir or OUTREACH_DIR
    summary: dict[str, object] = {}

    if collect:
        summary["collect"] = run_all_adapters(data_dir=t_data, adapters=adapters)
    summary["gate"] = run_gate(data_dir=t_data, verify_urls=verify_urls)
    summary["classify"] = run_classifier(data_dir=t_data)
    summary["resolve"] = run_resolver(data_dir=t_data)
    summary["contacts"] = run_contact_finder(data_dir=t_data)
    summary["verify"] = run_email_verifier(data_dir=t_data)
    summary["score"] = run_scorer(data_dir=t_data)
    summary["select"] = run_selection(data_dir=t_data, outreach_dir=t_outreach)
    summary["drafts"] = run_draft_generator(data_dir=t_data, outreach_dir=t_outreach)
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="DenialsDoctor Phase 0 CLI")
    parser.add_argument(
        "command",
        choices=[
            "collect", "gate", "classify", "resolve", "contacts",
            "verify", "score", "select", "drafts", "pipeline", "cp6",
        ],
    )
    parser.add_argument("--adapters", nargs="*", default=None, help="Subset of adapters (adzuna jobspy reddit manual)")
    parser.add_argument("--skip-collect", action="store_true", help="Skip live adapter collection in full pipeline")
    parser.add_argument("--skip-url-check", action="store_true", help="Skip live HTTP URL verification in gate")
    args = parser.parse_args(argv)

    load_env()
    if args.command == "collect":
        out = run_all_adapters(adapters=args.adapters)
    elif args.command == "gate":
        out = run_gate(verify_urls=not args.skip_url_check)
    elif args.command == "classify":
        out = run_classifier()
    elif args.command == "resolve":
        out = run_resolver()
    elif args.command == "contacts":
        out = run_contact_finder()
    elif args.command == "verify":
        out = run_email_verifier()
    elif args.command == "score":
        out = run_scorer()
    elif args.command == "select":
        out = run_selection()
    elif args.command == "drafts":
        out = run_draft_generator()
    elif args.command == "cp6":
        out = verify_cp6_fixtures(FIXTURES_DIR / "cp6_emails.csv")
    else:
        out = run_full_pipeline(
            collect=not args.skip_collect,
            adapters=args.adapters,
            verify_urls=not args.skip_url_check,
        )

    print(json.dumps(out, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
