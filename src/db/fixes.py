"""Idempotent maintenance & retroactive exclusion/MSO/dead-letter fixes (Fixes 1, 2, 3, 6)."""
from __future__ import annotations

from collections import Counter
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

import requests
from sqlalchemy import Engine, delete, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert

from src.common import (
    DATA_DIR,
    LEADS_FIELDS,
    OUTREACH_DIR,
    load_search_terms,
    read_csv_rows,
    today_iso,
    utc_now_iso,
    write_csv_rows,
)
from src.db.importer import _prepare_signal_rows, import_all_csvs
from src.db.labels import human_reason_label
from src.db.schema import (
    DEFAULT_TENANT_ID,
    call_sheet,
    dead_letters,
    lead_events,
    leads,
    pipeline_errors,
    rejected_suppressed,
    research_queue,
    signals_raw,
    signals_rejected,
    source_quotas,
    workflow_runs,
)
from src.jobs.tracking import inspect_key_presence, record_dead_letter
from src.pipeline.resolve import (
    extract_site_profile,
    fetch_site_enterprise_markers,
    load_site_profile_cache,
    save_site_profile_cache,
)
from src.pipeline.score import score_lead_row
from src.pipeline.tiers import STICKY_EXCLUSION_PREFIXES, apply_eligibility_tiers

RETROACTIVE_SWAP_REASONS: dict[str, tuple[str, str]] = {
    "utah hemorrhoid specialists": ("specialty_mismatch:colorectal_not_obgyn", "Swapped from Sprint: colorectal clinic, not OB-GYN"),
    "the steadman clinic": ("orthopaedic_enterprise", "Swapped from Sprint: large orthopaedic enterprise"),
    "michigan orthopaedic surgeons": ("orthopaedic_enterprise", "Large orthopaedic enterprise excluded"),
    "mana - medical associates of northwest arkansas": ("enterprise_size_gt_50_providers", "Swapped from Sprint: multi-specialty group >50 providers"),
    "integrated pain management medical group": ("enterprise_size_gt_15_locations:boomerang_healthcare", "Swapped from Sprint: Boomerang Healthcare (>15 CA locations)"),
    "boomerang healthcare": ("enterprise_size_gt_15_locations:boomerang_healthcare", "Swapped from Sprint: >15 CA locations"),
    "greater baden medical services, inc.": ("fqhc", "Swapped from Sprint: FQHC community health center"),
    "women's imaging specialists": ("specialty_mismatch:imaging_center", "Swapped from Sprint: imaging center, not OB-GYN"),
    "onpoint medical group": ("enterprise_size_gt_15_locations:onpoint_medical_group", "Swapped from Sprint: >15 locations"),
}


def exclude_lead_pool_wide(
    engine: Engine,
    *,
    signal_id: str,
    reason: str,
    summary: str = "",
    tenant_id: str = DEFAULT_TENANT_ID,
) -> bool:
    """Mark a lead Excluded (Tier E) pool-wide in DB, remove from research/call queues, and log lead_events."""
    now = datetime.now(timezone.utc)
    clean_reason = (reason or "excluded").strip()
    label = summary or f"Excluded ({human_reason_label(clean_reason)})"
    with engine.begin() as conn:
        row = conn.execute(
            select(leads).where(leads.c.tenant_id == tenant_id, leads.c.signal_id == signal_id)
        ).mappings().first()
        if not row:
            return False

        conn.execute(
            leads.update()
            .where(leads.c.tenant_id == tenant_id, leads.c.signal_id == signal_id)
            .values(
                eligibility_tier="E",
                eligibility_reason=clean_reason,
                selected="false",
                stage="excluded",
                suppressed=True,
                updated_at=now,
            )
        )
        conn.execute(
            delete(research_queue).where(
                research_queue.c.tenant_id == tenant_id, research_queue.c.signal_id == signal_id
            )
        )
        conn.execute(
            delete(call_sheet).where(
                call_sheet.c.tenant_id == tenant_id,
                call_sheet.c.signal_id == signal_id,
                call_sheet.c.list_name.in_(("daily", "next_sprint")),
            )
        )
        stmt = pg_insert(rejected_suppressed).values(
            tenant_id=tenant_id,
            signal_id=signal_id,
            organisation=row.get("organisation", ""),
            state=row.get("state", ""),
            city=row.get("city", ""),
            npi=row.get("npi", ""),
            npi_org_name=row.get("npi_org_name", ""),
            website=row.get("website", ""),
            eligibility_tier="E",
            reason=clean_reason,
            checked_at=now.isoformat().replace("+00:00", "Z"),
        )
        stmt = stmt.on_conflict_do_update(
            index_elements=["tenant_id", "signal_id"],
            set_={"eligibility_tier": "E", "reason": stmt.excluded.reason, "checked_at": stmt.excluded.checked_at},
        )
        conn.execute(stmt)

        ev = pg_insert(lead_events).values(
            tenant_id=tenant_id,
            signal_id=signal_id,
            event_type="excluded",
            event_at=now,
            summary=label,
            details_json={"eligibility_tier": "E", "reason": clean_reason, "source": "pool_exclusion"},
            event_key=f"excluded:{signal_id}:{clean_reason[:80]}",
        ).on_conflict_do_nothing(index_elements=["tenant_id", "event_key"])
        conn.execute(ev)
    return True


def _restore_swapped_raw_leads_to_tier_e(
    leads_rows: list[dict[str, Any]],
    data_dir: Path,
    cfg: dict[str, Any],
) -> tuple[list[dict[str, Any]], int]:
    """Ensure every previously swapped entity in rejected_suppressed/signals_rejected also exists in leads as Tier E."""
    by_id = {r.get("signal_id"): r for r in leads_rows if r.get("signal_id")}
    sup_rows = read_csv_rows(data_dir / "rejected_suppressed.csv")
    raw_by_id = {r.get("signal_id"): r for r in read_csv_rows(data_dir / "signals_raw.csv") if r.get("signal_id")}
    added = 0

    for sup in sup_rows:
        sid = (sup.get("signal_id") or "").strip()
        if not sid or sid in by_id:
            continue
        org_low = (sup.get("organisation") or "").strip().lower()
        reason = (sup.get("reason") or "").strip()
        swap_hit = RETROACTIVE_SWAP_REASONS.get(org_low)
        is_swap_reason = any(reason.startswith(p) for p in STICKY_EXCLUSION_PREFIXES)
        if not swap_hit and not is_swap_reason:
            continue
        raw = raw_by_id.get(sid)
        if not raw:
            continue
        final_reason = swap_hit[0] if swap_hit else reason
        base = {k: raw.get(k, "") for k in LEADS_FIELDS}
        base["eligibility_tier"] = "E"
        base["eligibility_reason"] = final_reason
        base["npi"] = sup.get("npi", "")
        base["npi_org_name"] = sup.get("npi_org_name", "")
        base["website"] = sup.get("website", "")
        base["selected"] = "false"
        scored = score_lead_row(base, cfg=cfg, open_roles_by_org={}, ref_date=date.today())
        scored["eligibility_tier"] = "E"
        scored["eligibility_reason"] = final_reason
        scored["selected"] = "false"
        by_id[sid] = scored
        leads_rows.append(scored)
        added += 1

    # Also enforce sticky swap reasons on any matching org already inside leads
    for row in leads_rows:
        org_low = (row.get("organisation") or "").strip().lower()
        if org_low in RETROACTIVE_SWAP_REASONS:
            row["eligibility_tier"] = "E"
            row["eligibility_reason"] = RETROACTIVE_SWAP_REASONS[org_low][0]
            row["selected"] = "false"
    return leads_rows, added


def rescan_leads_for_mso_platforms(
    data_dir: Path | None = None,
    *,
    cfg: dict[str, Any] | None = None,
    fetcher: Any | None = None,
    rescan_live: bool = True,
) -> dict[str, Any]:
    """Check homepage, footer, /about, and /services of all leads with websites for enterprise markers, MSOs, and specialty cache."""
    t_data = data_dir or DATA_DIR
    cfg = cfg or load_search_terms()
    rows = read_csv_rows(t_data / "leads.csv")

    unique_urls: dict[str, str] = {}
    for r in rows:
        url = (r.get("website") or "").strip()
        if url and url not in unique_urls:
            unique_urls[url] = (r.get("organisation") or "").strip()

    site_hits_cache: dict[str, list[str]] = {}
    site_profiles = load_site_profile_cache(data_dir=t_data)
    if rescan_live:
        sess = requests.Session()
        for url, org_name in unique_urls.items():
            try:
                if fetcher is not None:
                    site_hits_cache[url] = list(fetcher(url, sess, org_name) or [])
                else:
                    prof = extract_site_profile(url, session=sess, cfg=cfg, practice_org=org_name)
                    site_hits_cache[url] = list(prof.get("markers") or [])
                    site_profiles[url] = prof
            except Exception:
                site_hits_cache[url] = []
        if fetcher is None and site_profiles:
            save_site_profile_cache(site_profiles, data_dir=t_data)

    updated = 0
    for r in rows:
        url = (r.get("website") or "").strip()
        if not url or url not in site_hits_cache:
            continue
        hits = site_hits_cache[url]
        old_toks = [t.strip() for t in (r.get("enterprise_markers") or "").split(";") if t.strip()]
        if fetcher is None:
            # Replace stale website-derived markers (e.g., 4411_providers from phone text) while keeping NPI location tokens
            kept_npi_toks = [t for t in old_toks if t.lower().startswith("npi_locations=")]
            new_toks = kept_npi_toks + [h for h in hits if h not in kept_npi_toks]
        else:
            new_toks = list(old_toks)
            for h in hits:
                if h not in new_toks:
                    new_toks.append(h)
        new_val = "; ".join(new_toks)
        if new_val != (r.get("enterprise_markers") or "").strip():
            r["enterprise_markers"] = new_val
            updated += 1

    write_csv_rows(t_data / "leads.csv", LEADS_FIELDS, rows)
    return {"unique_websites_scanned": len(site_hits_cache), "leads_markers_updated": updated}


def apply_fixes_1_2_3_6(
    engine: Engine,
    *,
    data_dir: Path | None = None,
    outreach_dir: Path | None = None,
    rescan_mso_live: bool = True,
    tenant_id: str = DEFAULT_TENANT_ID,
) -> dict[str, Any]:
    """Run Fixes 1, 2, 3, and 6 idempotently and keep CSVs and Postgres synchronized."""
    t_data = data_dir or DATA_DIR
    t_outreach = outreach_dir or OUTREACH_DIR
    cfg = load_search_terms()

    # Step A: Fix 2 MSO rescan over all leads with websites
    mso_scan = rescan_leads_for_mso_platforms(t_data, cfg=cfg, rescan_live=rescan_mso_live)

    # Step B: Restore any swapped entities missing from leads + lock sticky swap reasons
    leads_rows = read_csv_rows(t_data / "leads.csv")
    leads_rows, restored_cnt = _restore_swapped_raw_leads_to_tier_e(leads_rows, t_data, cfg)
    write_csv_rows(t_data / "leads.csv", LEADS_FIELDS, leads_rows)

    # Step C: Re-run apply_eligibility_tiers so all MSO, non_billing_signal, orthopaedic_enterprise,
    # colorectal mismatch, and health-system rules classify consistently into Tier E
    tier_res = apply_eligibility_tiers(data_dir=t_data, cfg=cfg)

    # Step D: Import updated CSVs cleanly into Postgres (including fixed sprint20 signal_ids!)
    import_counts = import_all_csvs(engine, data_dir=t_data, outreach_dir=t_outreach, tenant_id=tenant_id)

    # Step E: Record lead_events for all Tier E leads (idempotent uq_lead_events_key) and purge daily/Utah from call_sheet
    now = datetime.now(timezone.utc)
    final_leads = read_csv_rows(t_data / "leads.csv")
    mso_examples: list[dict[str, str]] = []
    mso_count = 0
    non_billing_count = 0
    swap_excluded: list[dict[str, str]] = []

    with engine.begin() as conn:
        # Remove Utah Hemorrhoid & any Tier E leads from daily / next_sprint lists
        conn.execute(
            delete(call_sheet).where(
                call_sheet.c.tenant_id == tenant_id,
                call_sheet.c.list_name.in_(("daily", "next_sprint")),
            )
        )
        for r in final_leads:
            tier = (r.get("eligibility_tier") or "").strip().upper()
            reason = (r.get("eligibility_reason") or "").strip()
            if tier != "E":
                continue
            sid = r["signal_id"]
            if reason.startswith("mso_affiliated"):
                mso_count += 1
                if len(mso_examples) < 10:
                    mso_examples.append({"signal_id": sid, "organisation": r.get("organisation", ""), "website": r.get("website", ""), "reason": reason})
            if reason.startswith("non_billing_signal"):
                non_billing_count += 1
            if any(reason.startswith(p) for p in STICKY_EXCLUSION_PREFIXES):
                if len(swap_excluded) < 25:
                    swap_excluded.append({"signal_id": sid, "organisation": r.get("organisation", ""), "reason": reason})

            ev = pg_insert(lead_events).values(
                tenant_id=tenant_id,
                signal_id=sid,
                event_type="excluded",
                event_at=now,
                summary=f"Excluded ({human_reason_label(reason)})",
                details_json={"eligibility_tier": "E", "reason": reason},
                event_key=f"excluded:{sid}:{reason[:80]}",
            ).on_conflict_do_nothing(index_elements=["tenant_id", "event_key"])
            conn.execute(ev)

    # Step F: Fix 3 — rebuild next_sprint call list cleanly (excluding Sprint 20 & Tier E)
    from src.jobs.pipeline_jobs import run_build_call_list_job

    next_sprint_res = run_build_call_list_job(engine, trigger_type="manual", tenant_id=tenant_id)

    # Step G: Fix 6 — group pipeline_errors and backfill still-relevant ones into dead_letters
    dl_res = backfill_legacy_dead_letters(engine, tenant_id=tenant_id)

    return {
        "fix1_swaps_and_non_billing": {
            "restored_to_leads_tier_e": restored_cnt,
            "non_billing_excluded": non_billing_count,
            "tier_counts": tier_res["tier_counts"],
            "sample_exclusions": swap_excluded[:12],
        },
        "fix2_mso": {
            **mso_scan,
            "mso_affiliated_count": mso_count,
            "examples": mso_examples,
        },
        "fix3_next_sprint": next_sprint_res,
        "fix6_legacy_errors": dl_res,
        "import_counts": import_counts,
    }


def backfill_legacy_dead_letters(
    engine: Engine,
    *,
    tenant_id: str = DEFAULT_TENANT_ID,
) -> dict[str, Any]:
    """Group pipeline_errors by stage & error_type and import still-relevant failures into dead_letters."""
    with engine.connect() as conn:
        pe_rows = [
            dict(r)
            for r in conn.execute(
                select(pipeline_errors).where(pipeline_errors.c.tenant_id == tenant_id).order_by(pipeline_errors.c.id)
            ).mappings()
        ]
        lead_map = {
            r["signal_id"]: dict(r)
            for r in conn.execute(
                select(
                    leads.c.signal_id,
                    leads.c.organisation,
                    leads.c.website,
                    leads.c.eligibility_tier,
                    leads.c.published_emails,
                    leads.c.contact_form_url,
                ).where(leads.c.tenant_id == tenant_id)
            ).mappings()
        }

    grouped = Counter((r["stage"], r["error_type"]) for r in pe_rows)
    keys_state = inspect_key_presence()

    imported_contacts = 0
    skipped_resolved_or_rejected = 0
    seen_contact_items: set[str] = set()

    for r in pe_rows:
        if r["stage"] == "stage4:contacts":
            if (r.get("error_type") or "") == "jina_fetch_error" and "http_402" in (r.get("detail") or ""):
                skipped_resolved_or_rejected += 1
                continue
            sid = (r.get("item_id") or "").strip()
            if not sid or sid in seen_contact_items:
                continue
            ld = lead_map.get(sid)
            if (
                ld
                and ld["eligibility_tier"] in ("A", "B", "C", "D")
                and not (ld.get("published_emails") or "").strip()
                and not (ld.get("contact_form_url") or "").strip()
            ):
                seen_contact_items.add(sid)
                record_dead_letter(
                    engine,
                    job_name="process_pipeline",
                    stage="stage4:contacts",
                    source=r.get("source") or ld.get("website") or "",
                    item_id=sid,
                    error_type=r.get("error_type") or "fetch_error",
                    error_message=f"{ld.get('organisation', '')}: {r.get('detail', '')} ({r.get('source', '')})",
                    payload={
                        "legacy_error_id": r["id"],
                        "organisation": ld.get("organisation", ""),
                        "website": r.get("source") or ld.get("website") or "",
                        "eligibility_tier": ld.get("eligibility_tier", ""),
                    },
                    dedupe_key=f"legacy:stage4:contacts:{sid}",
                    tenant_id=tenant_id,
                )
                imported_contacts += 1
            else:
                skipped_resolved_or_rejected += 1

    reddit_imported = 0
    reddit_rows = [r for r in pe_rows if r["stage"] == "collect" and r["source"] == "reddit" and (r.get("error_type") or "") != "not_configured"]
    if reddit_rows and not keys_state["reddit_oauth"]["configured"]:
        latest = reddit_rows[-1]
        record_dead_letter(
            engine,
            job_name="collect_signals",
            stage="collect",
            source="reddit",
            item_id="reddit_oauth",
            error_type=latest["error_type"],
            error_message=latest["detail"],
            payload={"occurrences_in_pipeline_errors": len(reddit_rows), "latest_timestamp": latest["timestamp"]},
            dedupe_key="legacy:collect:reddit:not_configured",
            tenant_id=tenant_id,
        )
        reddit_imported = 1

    with engine.connect() as conn:
        pending_total = int(
            conn.execute(
                select(text("count(*)")).select_from(dead_letters).where(
                    dead_letters.c.tenant_id == tenant_id, dead_letters.c.status == "pending"
                )
            ).scalar()
            or 0
        )

    return {
        "pipeline_errors_total": len(pe_rows),
        "grouped_counts": [{"stage": k[0], "error_type": k[1], "count": v} for k, v in grouped.items()],
        "imported_into_dead_letters": imported_contacts + reddit_imported,
        "imported_stage4_contacts": imported_contacts,
        "imported_collect_reddit": reddit_imported,
        "skipped_stale_or_rejected": skipped_resolved_or_rejected + (max(0, len(reddit_rows) - reddit_imported)),
        "pending_dead_letters_total": pending_total,
    }


def relabel_interrupted_workflow_runs(
    engine: Engine,
    *,
    tenant_id: str = DEFAULT_TENANT_ID,
) -> list[int]:
    """Relabel past worker-restart runs marked 'failed' (e.g. rows 35-40, 49, 52) to 'interrupted'."""
    with engine.begin() as conn:
        rows = conn.execute(
            workflow_runs.update()
            .where(
                workflow_runs.c.tenant_id == tenant_id,
                workflow_runs.c.status == "failed",
                workflow_runs.c.error_message.in_(("Orphaned before restart", "Interrupted by worker restart")),
            )
            .values(status="interrupted")
            .returning(workflow_runs.c.id)
        ).fetchall()
    return sorted(int(r[0]) for r in rows)
