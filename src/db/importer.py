"""Idempotent CSV-to-PostgreSQL importer and verification (Part 1 Step 1)."""
from __future__ import annotations

import csv
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, delete, func, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert

from src.common import DATA_DIR, OUTREACH_DIR, compute_signal_strength, normalize_employer, read_csv_rows
from src.db.schema import (
    DEFAULT_TENANT_ID,
    billing_companies,
    call_sheet,
    create_schema,
    lead_events,
    leads,
    legacy_run_log,
    manual_signals,
    outreach_log,
    pipeline_errors,
    rejected_suppressed,
    research_queue,
    review_queue,
    signals_accepted,
    signals_rejected,
    signals_raw,
)

H_COLUMN_MAP: dict[str, str] = {
    "sent_at (H)": "sent_at_h",
    "channel_used (H)": "channel_used_h",
    "call_attempts (H)": "call_attempts_h",
    "call_outcome (H)": "call_outcome_h",
    "reply_at (H)": "reply_at_h",
    "reply_class (H)": "reply_class_h",
    "meeting_booked (H)": "meeting_booked_h",
    "human_minutes_spent (H)": "human_minutes_spent_h",
    "notes (H)": "notes_h",
}

SIGNAL_BASE_COLS = [
    "signal_id", "source_type", "source_external_id", "source_url", "signal_date",
    "quote", "organisation", "person", "role", "job_title", "state", "city",
    "specialty", "description_excerpt", "channel_hint", "collected_at", "phi_risk",
]


def _parse_int(val: Any, default: int = 0) -> int:
    s = str(val or "").strip()
    if not s:
        return default
    try:
        return int(float(s))
    except ValueError:
        return default


def _parse_iso_dt(val: Any) -> datetime | None:
    s = str(val or "").strip()
    if not s:
        return None
    if len(s) == 10 and re.match(r"^\d{4}-\d{2}-\d{2}$", s):
        s = s + "T00:00:00Z"
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


def _upsert_chunks(
    conn: Any,
    table: Any,
    rows: list[dict[str, Any]],
    conflict_cols: list[str],
    *,
    coalesce_cols: set[str] | None = None,
    chunk_size: int = 400,
) -> None:
    if not rows:
        return
    coalesce_set = coalesce_cols or set()
    update_cols = [c.name for c in table.columns if c.name not in conflict_cols and c.name != "imported_at"]
    for i in range(0, len(rows), chunk_size):
        raw_batch = rows[i : i + chunk_size]
        present_cols = {k for r in raw_batch for k in r.keys()}
        batch = [{k: r.get(k) for k in present_cols} for r in raw_batch]
        stmt = pg_insert(table).values(batch)
        set_map: dict[str, Any] = {}
        for col in update_cols:
            if col == "updated_at":
                set_map[col] = text("NOW()")
            elif col in coalesce_set:
                set_map[col] = func.coalesce(
                    func.nullif(getattr(stmt.excluded, col), ""),
                    getattr(table.c, col),
                )
            elif col in present_cols:
                set_map[col] = getattr(stmt.excluded, col)
        conn.execute(stmt.on_conflict_do_update(index_elements=conflict_cols, set_=set_map))


def _prune_missing_signal_ids(conn: Any, table: Any, tenant_id: str, keep_ids: set[str]) -> None:
    if not keep_ids:
        conn.execute(delete(table).where(table.c.tenant_id == tenant_id))
        return
    conn.execute(delete(table).where(table.c.tenant_id == tenant_id, table.c.signal_id.notin_(keep_ids)))


def _prepare_signal_rows(raw_list: list[dict[str, str]], tenant_id: str, extra_cols: list[str] | None = None) -> list[dict[str, Any]]:
    cols = SIGNAL_BASE_COLS + (extra_cols or [])
    out: list[dict[str, Any]] = []
    for r in raw_list:
        sid = (r.get("signal_id") or "").strip()
        if not sid:
            continue
        item: dict[str, Any] = {"tenant_id": tenant_id}
        for c in cols:
            item[c] = "" if r.get(c) is None else str(r.get(c))
        out.append(item)
    return out


def _seed_lead_events(
    conn: Any,
    tenant_id: str,
    lead_rows: list[dict[str, Any]],
    outreach_rows: list[dict[str, Any]],
) -> None:
    events: list[dict[str, Any]] = []
    for r in lead_rows:
        sid = r["signal_id"]
        sig_dt = _parse_iso_dt(r.get("collected_at")) or _parse_iso_dt(r.get("signal_date")) or datetime.now(timezone.utc)
        events.append(
            {
                "tenant_id": tenant_id,
                "signal_id": sid,
                "event_type": "signal_collected",
                "event_at": sig_dt,
                "summary": f"Signal found ({r.get('source_type', '')}): {r.get('job_title', '')}",
                "details_json": {"source_url": r.get("source_url", ""), "quote": r.get("quote", "")},
                "event_key": f"signal_collected:{sid}",
            }
        )
        if r.get("classification"):
            cls_dt = _parse_iso_dt(r.get("gate_checked_at")) or sig_dt
            events.append(
                {
                    "tenant_id": tenant_id,
                    "signal_id": sid,
                    "event_type": "qualified",
                    "event_at": cls_dt,
                    "summary": f"Classified as {r.get('classification')} (score {r.get('score', '0')}, tier {r.get('eligibility_tier', 'D')})",
                    "details_json": {"tier": r.get("eligibility_tier", ""), "reason": r.get("eligibility_reason", "")},
                    "event_key": f"qualified:{sid}",
                }
            )
        if (r.get("selected") or "").lower() == "true":
            events.append(
                {
                    "tenant_id": tenant_id,
                    "signal_id": sid,
                    "event_type": "call_list_added",
                    "event_at": _parse_iso_dt(r.get("gate_checked_at")) or sig_dt,
                    "summary": f"Added to {r.get('route', 'phone')} outreach ({r.get('draft_ref', '')})",
                    "details_json": {"route": r.get("route", ""), "angle": r.get("angle", "")},
                    "event_key": f"call_list_added:{sid}",
                }
            )
    for o in outreach_rows:
        sid = o["signal_id"]
        if any(o.get(col) for col in H_COLUMN_MAP.values()):
            call_dt = _parse_iso_dt(o.get("sent_at_h")) or _parse_iso_dt(o.get("reply_at_h")) or datetime.now(timezone.utc)
            events.append(
                {
                    "tenant_id": tenant_id,
                    "signal_id": sid,
                    "event_type": "human_outreach_logged",
                    "event_at": call_dt,
                    "summary": f"Logged outcome: {o.get('call_outcome_h') or o.get('reply_class_h') or 'contacted'}",
                    "details_json": {k: o.get(k, "") for k in H_COLUMN_MAP.values() if o.get(k)},
                    "event_key": f"human_outreach:{sid}:{o.get('sent_at_h','')}:{o.get('call_outcome_h','')}",
                }
            )
    if events:
        _upsert_chunks(conn, lead_events, events, ["tenant_id", "event_key"])


def import_all_csvs(
    engine: Engine,
    data_dir: Path | None = None,
    outreach_dir: Path | None = None,
    tenant_id: str = DEFAULT_TENANT_ID,
    prune_missing: bool = True,
) -> dict[str, int]:
    """Idempotently import all 13 Phase 0 CSV files into PostgreSQL, preserving all (H) columns."""
    t_data = data_dir or DATA_DIR
    t_outreach = outreach_dir or OUTREACH_DIR
    create_schema(engine)

    raw_rows = _prepare_signal_rows(read_csv_rows(t_data / "signals_raw.csv"), tenant_id)
    acc_rows = _prepare_signal_rows(read_csv_rows(t_data / "signals_accepted.csv"), tenant_id, ["gate_checked_at"])
    rej_rows = [
        {
            "tenant_id": tenant_id,
            "signal_id": r["signal_id"],
            "source_type": r.get("source_type", ""),
            "source_external_id": r.get("source_external_id", ""),
            "source_url": r.get("source_url", ""),
            "signal_date": r.get("signal_date", ""),
            "quote": r.get("quote", ""),
            "organisation": r.get("organisation", ""),
            "job_title": r.get("job_title", ""),
            "state": r.get("state", ""),
            "reject_code": r.get("reject_code", ""),
            "reject_detail": r.get("reject_detail", ""),
            "checked_at": r.get("checked_at", ""),
        }
        for r in read_csv_rows(t_data / "signals_rejected.csv")
        if (r.get("signal_id") or "").strip()
    ]
    bill_rows = [
        {
            "tenant_id": tenant_id,
            "signal_id": r["signal_id"],
            "source_type": r.get("source_type", ""),
            "source_url": r.get("source_url", ""),
            "signal_date": r.get("signal_date", ""),
            "organisation": r.get("organisation", ""),
            "job_title": r.get("job_title", ""),
            "state": r.get("state", ""),
            "city": r.get("city", ""),
            "quote": r.get("quote", ""),
            "collected_at": r.get("collected_at", ""),
        }
        for r in read_csv_rows(t_data / "billing_companies.csv")
        if (r.get("signal_id") or "").strip()
    ]
    rev_extra = ["gate_checked_at", "classification", "confidence", "buyer_role", "pain_summary", "urgency_words_found", "reason", "classified_at"]
    rev_rows = _prepare_signal_rows(read_csv_rows(t_data / "review_queue.csv"), tenant_id, rev_extra)

    lead_extra = [
        "gate_checked_at", "classification", "confidence", "buyer_role", "pain_summary",
        "urgency_words_found", "classify_reason", "npi", "npi_org_name", "taxonomy_description",
        "authorized_official_name", "authorized_official_title", "npi_phone", "npi_city",
        "npi_state", "npi_all_cities", "npi_all_states", "npi_location_count",
        "npi_last_updated", "npi_match_score", "website", "website_source",
        "enterprise_markers", "resolve_note", "published_emails", "contact_name",
        "contact_title", "contact_form_url", "phone", "phone_note", "email",
        "email_verdict", "verifier_raw", "score", "band", "score_reasons", "signal_strength",
        "eligibility_tier", "eligibility_reason", "selected", "route", "angle", "draft_ref",
    ]
    raw_leads = read_csv_rows(t_data / "leads.csv")
    lead_rows = _prepare_signal_rows(raw_leads, tenant_id, lead_extra)
    for ld in lead_rows:
        ld["signal_strength"] = (ld.get("signal_strength") or compute_signal_strength(ld.get("job_title") or "")).strip().lower() or "weak"

    outreach_csv_rows = read_csv_rows(t_data / "outreach_log.csv")
    outreach_by_id: dict[str, dict[str, Any]] = {}
    out_rows: list[dict[str, Any]] = []
    for r in outreach_csv_rows:
        sid = (r.get("signal_id") or "").strip()
        if not sid:
            continue
        item: dict[str, Any] = {
            "tenant_id": tenant_id,
            "signal_id": sid,
            "organisation": r.get("organisation", ""),
            "specialty": r.get("specialty", ""),
            "state": r.get("state", ""),
            "signal_type": r.get("signal_type", ""),
            "signal_date": r.get("signal_date", ""),
            "score": r.get("score", ""),
            "potential": r.get("potential", ""),
            "route": r.get("route", ""),
            "angle": r.get("angle", ""),
            "contact_name": r.get("contact_name", ""),
            "email": r.get("email", ""),
            "email_verdict": r.get("email_verdict", ""),
            "phone": r.get("phone", ""),
            "draft_ref": r.get("draft_ref", ""),
        }
        for csv_col, db_col in H_COLUMN_MAP.items():
            item[db_col] = "" if r.get(csv_col) is None else str(r.get(csv_col))
        outreach_by_id[sid] = item
        out_rows.append(item)

    # Enrich lead console metadata from score & any (H) call outcome (keep keys uniform)
    for ld in lead_rows:
        ld["score_num"] = _parse_int(ld.get("score"), 0)
        ld["suppressed"] = (ld.get("eligibility_tier") or "").strip().upper() == "E"
        ld["last_called_at"] = None
        sid = ld["signal_id"]
        olog = outreach_by_id.get(sid)
        if olog and olog.get("sent_at_h"):
            ld["last_called_at"] = _parse_iso_dt(olog["sent_at_h"])
        if olog and (olog.get("meeting_booked_h") or "").strip().lower() == "yes":
            ld["stage"] = "meeting_booked"
        elif olog and (olog.get("reply_class_h") or "").strip().lower() in ("positive", "question", "referral"):
            ld["stage"] = "hot"
        elif (ld.get("eligibility_tier") or "").upper() == "E":
            ld["stage"] = "excluded"
        elif (ld.get("eligibility_tier") or "").upper() == "D":
            ld["stage"] = "research"
        elif (ld.get("selected") or "").lower() == "true":
            ld["stage"] = "queued"
        else:
            ld["stage"] = "ready"

    rq_rows = _prepare_signal_rows(read_csv_rows(t_data / "research_queue.csv"), tenant_id, lead_extra)
    for rq in rq_rows:
        rq["signal_strength"] = (rq.get("signal_strength") or compute_signal_strength(rq.get("job_title") or "")).strip().lower() or "weak"
    supp_rows = [
        {
            "tenant_id": tenant_id,
            "signal_id": r["signal_id"],
            "organisation": r.get("organisation", ""),
            "state": r.get("state", ""),
            "city": r.get("city", ""),
            "npi": r.get("npi", ""),
            "npi_org_name": r.get("npi_org_name", ""),
            "website": r.get("website", ""),
            "eligibility_tier": r.get("eligibility_tier", ""),
            "reason": r.get("reason", ""),
            "checked_at": r.get("checked_at", ""),
        }
        for r in read_csv_rows(t_data / "rejected_suppressed.csv")
        if (r.get("signal_id") or "").strip()
    ]

    man_rows = [
        {
            "tenant_id": tenant_id,
            "csv_row_num": idx,
            "source_url": r.get("source_url", ""),
            "signal_date": r.get("signal_date", ""),
            "quote": r.get("quote", ""),
            "organisation": r.get("organisation", ""),
            "person": r.get("person", ""),
            "role": r.get("role", ""),
            "notes": r.get("notes", ""),
        }
        for idx, r in enumerate(read_csv_rows(t_data / "manual_signals.csv"), start=1)
    ]

    err_rows = [
        {
            "tenant_id": tenant_id,
            "csv_row_num": idx,
            "timestamp": r.get("timestamp", ""),
            "stage": r.get("stage", ""),
            "source": r.get("source", ""),
            "item_id": r.get("item_id", ""),
            "error_type": r.get("error_type", ""),
            "detail": r.get("detail", ""),
        }
        for idx, r in enumerate(read_csv_rows(t_data / "errors.csv"), start=1)
    ]

    rlog_rows = [
        {
            "tenant_id": tenant_id,
            "csv_row_num": idx,
            "timestamp": r.get("timestamp", ""),
            "component": r.get("component", ""),
            "status": r.get("status", ""),
            "rows_in": _parse_int(r.get("rows_in"), 0),
            "rows_out": _parse_int(r.get("rows_out"), 0),
            "error": r.get("error", ""),
            "notes": r.get("notes", ""),
        }
        for idx, r in enumerate(read_csv_rows(t_data / "run_log.csv"), start=1)
    ]

    def _norm_ph10(val: Any) -> str:
        d = re.sub(r"\D", "", str(val or ""))
        return d[-10:] if len(d) >= 10 else d

    # Resolve Sprint 20 call_sheet signal_ids from outreach_log FIRST (exact sprint selections), then leads
    outreach_lookup: dict[tuple[str, str], str] = {}
    outreach_norm_lookup: dict[tuple[str, str], str] = {}
    for o in out_rows:
        ok = (o.get("organisation") or "").strip().lower()
        op = _norm_ph10(o.get("phone"))
        if ok:
            outreach_lookup[(ok, op)] = o["signal_id"]
            outreach_norm_lookup[(normalize_employer(o.get("organisation") or ""), op)] = o["signal_id"]

    lead_lookup_by_org_phone: dict[tuple[str, str], str] = {}
    lead_norm_lookup: dict[tuple[str, str], str] = {}
    for l in lead_rows:
        if l.get("organisation"):
            lk = l["organisation"].strip().lower()
            lp = _norm_ph10(l.get("phone"))
            lead_lookup_by_org_phone.setdefault((lk, lp), l["signal_id"])
            lead_norm_lookup.setdefault((normalize_employer(l["organisation"]), lp), l["signal_id"])

    cs_raw = read_csv_rows(t_outreach / "call_sheet.csv")
    cs_rows: list[dict[str, Any]] = []
    for idx, r in enumerate(cs_raw, start=1):
        org_raw = (r.get("organisation") or "").strip()
        ph_raw = _norm_ph10(r.get("phone"))
        key_exact = (org_raw.lower(), ph_raw)
        key_norm = (normalize_employer(org_raw), ph_raw)
        matched_sid = (
            outreach_lookup.get(key_exact)
            or outreach_norm_lookup.get(key_norm)
            or lead_lookup_by_org_phone.get(key_exact)
            or lead_norm_lookup.get(key_norm)
            or ""
        )
        cs_rows.append(
            {
                "tenant_id": tenant_id,
                "list_name": "sprint20",
                "list_date": "sprint20",
                "row_order": idx,
                "signal_id": matched_sid,
                "organisation": r.get("organisation", ""),
                "specialty": r.get("specialty", ""),
                "city": r.get("city", ""),
                "state": r.get("state", ""),
                "timezone": r.get("timezone", ""),
                "best_local_call_window_ist": r.get("best_local_call_window_ist", ""),
                "phone": r.get("phone", ""),
                "named_contact": r.get("named_contact", ""),
                "signal_job_title": r.get("signal_job_title", ""),
                "signal_strength": (r.get("signal_strength") or compute_signal_strength(r.get("signal_job_title") or "")).strip().lower() or "weak",
                "signal_type": r.get("signal_type", ""),
                "signal_date": r.get("signal_date", ""),
                "verbatim_signal_quote": r.get("verbatim_signal_quote", ""),
                "tier": r.get("tier", ""),
                "score": r.get("score", ""),
                "angle": r.get("angle", ""),
                "opener_text": r.get("opener_text", ""),
                "is_active": True,
            }
        )

    h_cols_set = set(H_COLUMN_MAP.values())
    with engine.begin() as conn:
        _upsert_chunks(conn, signals_raw, raw_rows, ["tenant_id", "signal_id"])
        _upsert_chunks(conn, signals_accepted, acc_rows, ["tenant_id", "signal_id"])
        _upsert_chunks(conn, signals_rejected, rej_rows, ["tenant_id", "signal_id"])
        _upsert_chunks(conn, billing_companies, bill_rows, ["tenant_id", "signal_id"])
        _upsert_chunks(conn, review_queue, rev_rows, ["tenant_id", "signal_id"])
        _upsert_chunks(conn, leads, lead_rows, ["tenant_id", "signal_id"])
        _upsert_chunks(conn, research_queue, rq_rows, ["tenant_id", "signal_id"])
        _upsert_chunks(conn, rejected_suppressed, supp_rows, ["tenant_id", "signal_id"])
        _upsert_chunks(conn, outreach_log, out_rows, ["tenant_id", "signal_id"], coalesce_cols=h_cols_set)

        _upsert_chunks(conn, manual_signals, man_rows, ["tenant_id", "csv_row_num"])
        _upsert_chunks(conn, pipeline_errors, err_rows, ["tenant_id", "csv_row_num"])
        _upsert_chunks(conn, legacy_run_log, rlog_rows, ["tenant_id", "csv_row_num"])

        if prune_missing:
            _prune_missing_signal_ids(conn, signals_raw, tenant_id, {r["signal_id"] for r in raw_rows})
            _prune_missing_signal_ids(conn, signals_accepted, tenant_id, {r["signal_id"] for r in acc_rows})
            _prune_missing_signal_ids(conn, signals_rejected, tenant_id, {r["signal_id"] for r in rej_rows})
            _prune_missing_signal_ids(conn, billing_companies, tenant_id, {r["signal_id"] for r in bill_rows})
            _prune_missing_signal_ids(conn, review_queue, tenant_id, {r["signal_id"] for r in rev_rows})
            _prune_missing_signal_ids(conn, leads, tenant_id, {r["signal_id"] for r in lead_rows})
            _prune_missing_signal_ids(conn, research_queue, tenant_id, {r["signal_id"] for r in rq_rows})
            _prune_missing_signal_ids(conn, rejected_suppressed, tenant_id, {r["signal_id"] for r in supp_rows})

            out_keep = {r["signal_id"] for r in out_rows}
            conn.execute(
                delete(outreach_log).where(
                    outreach_log.c.tenant_id == tenant_id,
                    outreach_log.c.signal_id.notin_(out_keep) if out_keep else text("true"),
                    outreach_log.c.sent_at_h == "",
                    outreach_log.c.call_attempts_h == "",
                    outreach_log.c.call_outcome_h == "",
                    outreach_log.c.reply_at_h == "",
                    outreach_log.c.reply_class_h == "",
                    outreach_log.c.meeting_booked_h == "",
                    outreach_log.c.notes_h == "",
                )
            )
            conn.execute(delete(manual_signals).where(manual_signals.c.tenant_id == tenant_id, manual_signals.c.csv_row_num > len(man_rows)))
            conn.execute(delete(pipeline_errors).where(pipeline_errors.c.tenant_id == tenant_id, pipeline_errors.c.csv_row_num > len(err_rows)))
            conn.execute(delete(legacy_run_log).where(legacy_run_log.c.tenant_id == tenant_id, legacy_run_log.c.csv_row_num > len(rlog_rows)))

        # Replace Sprint 20 snapshot slots cleanly while leaving any scheduled daily call_lists intact
        conn.execute(delete(call_sheet).where(call_sheet.c.tenant_id == tenant_id, call_sheet.c.list_name == "sprint20"))
        if cs_rows:
            conn.execute(call_sheet.insert(), cs_rows)

        _seed_lead_events(conn, tenant_id, lead_rows, out_rows)

    return {
        "signals_raw": len(raw_rows),
        "signals_accepted": len(acc_rows),
        "signals_rejected": len(rej_rows),
        "billing_companies": len(bill_rows),
        "manual_signals": len(man_rows),
        "review_queue": len(rev_rows),
        "leads": len(lead_rows),
        "research_queue": len(rq_rows),
        "rejected_suppressed": len(supp_rows),
        "outreach_log": len(out_rows),
        "call_sheet": len(cs_rows),
        "pipeline_errors": len(err_rows),
        "legacy_run_log": len(rlog_rows),
    }


def verify_csv_db_counts(
    engine: Engine,
    data_dir: Path | None = None,
    outreach_dir: Path | None = None,
    tenant_id: str = DEFAULT_TENANT_ID,
) -> dict[str, Any]:
    """Verify live PostgreSQL row counts and all outreach_log (H) values match source CSVs."""
    t_data = data_dir or DATA_DIR
    t_outreach = outreach_dir or OUTREACH_DIR

    table_csv_map: list[tuple[str, Any, Path, Any]] = [
        ("signals_raw", signals_raw, t_data / "signals_raw.csv", None),
        ("signals_accepted", signals_accepted, t_data / "signals_accepted.csv", None),
        ("signals_rejected", signals_rejected, t_data / "signals_rejected.csv", None),
        ("billing_companies", billing_companies, t_data / "billing_companies.csv", None),
        ("manual_signals", manual_signals, t_data / "manual_signals.csv", None),
        ("review_queue", review_queue, t_data / "review_queue.csv", None),
        ("leads", leads, t_data / "leads.csv", None),
        ("research_queue", research_queue, t_data / "research_queue.csv", None),
        ("rejected_suppressed", rejected_suppressed, t_data / "rejected_suppressed.csv", None),
        ("outreach_log", outreach_log, t_data / "outreach_log.csv", None),
        ("call_sheet", call_sheet, t_outreach / "call_sheet.csv", call_sheet.c.list_name == "sprint20"),
        ("pipeline_errors", pipeline_errors, t_data / "errors.csv", None),
        ("legacy_run_log", legacy_run_log, t_data / "run_log.csv", None),
    ]

    results: dict[str, dict[str, Any]] = {}
    all_match = True
    with engine.connect() as conn:
        for name, tbl, csv_path, extra_where in table_csv_map:
            csv_count = len(read_csv_rows(csv_path))
            stmt = select(func.count()).select_from(tbl).where(tbl.c.tenant_id == tenant_id)
            if extra_where is not None:
                stmt = stmt.where(extra_where)
            db_count = int(conn.execute(stmt).scalar() or 0)
            matched = csv_count == db_count
            if not matched:
                all_match = False
            results[name] = {"csv_rows": csv_count, "db_rows": db_count, "match": matched}

        # Verify every populated (H) cell in outreach_log.csv exists verbatim in DB
        h_mismatches: list[str] = []
        db_outreach = {
            row["signal_id"]: dict(row)
            for row in conn.execute(
                select(outreach_log).where(outreach_log.c.tenant_id == tenant_id)
            ).mappings()
        }
        for r in read_csv_rows(t_data / "outreach_log.csv"):
            sid = (r.get("signal_id") or "").strip()
            db_r = db_outreach.get(sid)
            if not db_r:
                h_mismatches.append(f"missing:{sid}")
                continue
            for csv_col, db_col in H_COLUMN_MAP.items():
                expected_val = r.get(csv_col) or ""
                if expected_val and str(db_r.get(db_col) or "") != expected_val:
                    h_mismatches.append(f"{sid}.{csv_col}: expected={expected_val!r} got={db_r.get(db_col)!r}")

    if h_mismatches:
        all_match = False

    return {
        "all_match": all_match,
        "tables": results,
        "h_column_mismatches": h_mismatches,
    }
