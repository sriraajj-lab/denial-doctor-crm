"""CLI entrypoint for PostgreSQL schema creation, CSV import, and verification."""
from __future__ import annotations

import argparse
import json
import sys

from src.common import load_env
from src.db.importer import import_all_csvs, verify_csv_db_counts
from src.db.schema import create_schema
from src.db.session import check_db_health, create_db_engine


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="DenialsDoctor PostgreSQL setup and CSV migration")
    parser.add_argument(
        "command",
        nargs="?",
        default="import",
        choices=["schema", "import", "verify", "health", "apply-fixes"],
    )
    parser.add_argument("--no-prune", action="store_true", help="Do not delete rows absent from CSVs")
    parser.add_argument("--skip-live-mso", action="store_true", help="Skip live HTTP scan during apply-fixes")
    args = parser.parse_args(argv)

    load_env()
    engine = create_db_engine()
    if args.command == "health":
        out = check_db_health(engine)
    elif args.command == "schema":
        create_schema(engine)
        out = {"status": "schema_ready", **check_db_health(engine)}
    elif args.command == "verify":
        out = verify_csv_db_counts(engine)
    elif args.command == "apply-fixes":
        from src.db.fixes import apply_fixes_1_2_3_6

        create_schema(engine)
        out = apply_fixes_1_2_3_6(engine, rescan_mso_live=not args.skip_live_mso)
    else:
        counts = import_all_csvs(engine, prune_missing=not args.no_prune)
        verify = verify_csv_db_counts(engine)
        out = {"imported": counts, "verified": verify}
        print(json.dumps(out, indent=2))
        return 0 if verify["all_match"] else 1

    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
