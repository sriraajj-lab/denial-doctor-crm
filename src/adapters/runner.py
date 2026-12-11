"""Adapter runner: executes all adapters in isolation, deduplicates jobs, side-logs billing companies."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from src.adapters.adzuna import collect_adzuna
from src.adapters.jobspy_adapter import collect_jobspy
from src.adapters.manual import collect_manual
from src.adapters.reddit import collect_reddit
from src.common import (
    BILLING_COMPANIES_FIELDS,
    DATA_DIR,
    SIGNALS_RAW_FIELDS,
    append_run_log,
    is_billing_company,
    job_dedupe_key,
    load_search_terms,
    log_error,
    upsert_csv_rows,
)


def deduplicate_job_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Deduplicate JOB-RCM rows on normalized employer + job title + state."""
    out: list[dict[str, Any]] = []
    job_index: dict[str, int] = {}

    for row in rows:
        if row.get("source_type") != "JOB-RCM":
            out.append(row)
            continue
        org = row.get("organisation") or ""
        title = row.get("job_title") or ""
        state = row.get("state") or ""
        if not org and not title:
            out.append(row)
            continue
        k = job_dedupe_key(org, title, state)
        if k not in job_index:
            job_index[k] = len(out)
            out.append(row)
        else:
            existing = out[job_index[k]]
            # Keep whichever has the longer description_excerpt / valid state
            if len(row.get("description_excerpt") or "") > len(existing.get("description_excerpt") or ""):
                out[job_index[k]] = row
    return out


def run_all_adapters(
    data_dir: Path | None = None,
    cfg: dict[str, Any] | None = None,
    adapters: list[str] | None = None,
    *,
    adzuna_max_calls: int | None = None,
    jobspy_max_queries: int | None = None,
) -> dict[str, Any]:
    """Run requested adapters independently; failures stay isolated and logged."""
    target_dir = data_dir or DATA_DIR
    cfg = cfg or load_search_terms()
    selected = adapters or ["adzuna", "jobspy", "reddit", "manual"]

    fn_map = {
        "adzuna": lambda: (collect_adzuna(cfg=cfg, max_calls=adzuna_max_calls) if adzuna_max_calls is not None else collect_adzuna(cfg=cfg)),
        "jobspy": lambda: (collect_jobspy(cfg=cfg, max_queries=jobspy_max_queries) if jobspy_max_queries is not None else collect_jobspy(cfg=cfg)),
        "reddit": lambda: collect_reddit(cfg=cfg),
        "manual": lambda: collect_manual(manual_csv=target_dir / "manual_signals.csv"),
    }

    collected: list[dict[str, Any]] = []
    summaries: dict[str, Any] = {}

    for name in selected:
        fn = fn_map.get(name)
        if not fn:
            continue
        try:
            res = fn()
        except Exception as exc:
            err = f"Unhandled exception in adapter {name}: {exc}"
            log_error("collect", name, "", "unhandled_exception", err, path=target_dir / "errors.csv")
            res = {"adapter": name, "status": "failed", "rows": [], "error": err}

        adapter_rows = res.get("rows") or []
        collected.extend(adapter_rows)
        summaries[name] = {
            "status": res.get("status", "failed"),
            "rows": len(adapter_rows),
            "error": res.get("error", ""),
            "calls_made": res.get("calls_made"),
            "queries_run": res.get("queries_run"),
            "site_counts": res.get("site_counts"),
        }
        note_parts = []
        if res.get("calls_made") is not None:
            note_parts.append(f"calls_made={res['calls_made']}")
        if res.get("queries_run") is not None:
            note_parts.append(f"queries_run={res['queries_run']}")
        if res.get("site_counts") is not None:
            note_parts.append(f"site_counts={res['site_counts']}")
        append_run_log(
            component=f"adapter:{name}",
            status=str(res.get("status", "failed")),
            rows_in=0,
            rows_out=len(adapter_rows),
            error=str(res.get("error", "")),
            notes="; ".join(note_parts),
            path=target_dir / "run_log.csv",
        )

    deduped = deduplicate_job_rows(collected)

    # Separate side log of billing companies (Section 3.4)
    billing_rows = [
        r for r in deduped if is_billing_company(r.get("organisation", ""), r.get("description_excerpt", ""), cfg)
    ]
    if billing_rows:
        upsert_csv_rows(target_dir / "billing_companies.csv", BILLING_COMPANIES_FIELDS, billing_rows, "signal_id")

    raw_stored = upsert_csv_rows(target_dir / "signals_raw.csv", SIGNALS_RAW_FIELDS, deduped, "signal_id")
    return {
        "summaries": summaries,
        "collected_pre_dedupe": len(collected),
        "post_dedupe_batch": len(deduped),
        "billing_companies_added": len(billing_rows),
        "signals_raw_total": len(raw_stored),
    }
