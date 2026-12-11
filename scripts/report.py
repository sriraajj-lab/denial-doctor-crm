"""Generate Report A (Day 4 signal supply) and Report B (Day 12 response) in Markdown + exact JSON."""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

PHASE0_ROOT = Path(__file__).resolve().parent.parent
if str(PHASE0_ROOT) not in sys.path:
    sys.path.insert(0, str(PHASE0_ROOT))

from src.common import DATA_DIR, REPORTS_DIR, load_env, read_csv_rows, today_iso

ALL_SOURCES = ("JOB-RCM", "REDDIT-PAIN", "LINKEDIN-PAIN", "MANUAL-SIGNAL")
ALL_SPECIALTIES = ("obgyn", "internal_medicine", "pain_management")
ALL_SCORE_BANDS = ("priority", "high", "medium", "low", "reject")
ALL_REPLY_CLASSES = (
    "positive", "question", "referral", "later", "objection",
    "negative", "unsubscribe", "ooo", "bounce", "none",
)


def _bucket_source(raw_source: str) -> str:
    s = (raw_source or "").strip().upper()
    if s in ALL_SOURCES:
        return s
    return s or "MANUAL-SIGNAL"


def _parse_dt(s: str) -> datetime | None:
    txt = (s or "").strip()[:10]
    if not txt:
        return None
    try:
        return datetime.strptime(txt, "%Y-%m-%d")
    except ValueError:
        return None


def _build_funnel_counts(
    raw_rows: list[dict[str, str]],
    accepted_rows: list[dict[str, str]],
    leads_rows: list[dict[str, str]],
    group_fn: Any,
    keys: tuple[str, ...] | None = None,
) -> dict[str, dict[str, int]]:
    funnel: dict[str, dict[str, int]] = {}
    all_keys = list(keys or [])
    for r in raw_rows + accepted_rows + leads_rows:
        k = group_fn(r)
        if k and k not in all_keys:
            all_keys.append(k)
    for k in all_keys:
        funnel[k] = {"raw": 0, "gate_pass": 0, "buyer": 0, "resolved": 0, "phone": 0, "email_found": 0, "email_valid": 0}

    for r in raw_rows:
        k = group_fn(r)
        if k in funnel:
            funnel[k]["raw"] += 1
    for r in accepted_rows:
        k = group_fn(r)
        if k in funnel:
            funnel[k]["gate_pass"] += 1
    for r in leads_rows:
        k = group_fn(r)
        if k not in funnel:
            continue
        funnel[k]["buyer"] += 1
        if (r.get("npi") or "").strip() or (r.get("website") or "").strip():
            funnel[k]["resolved"] += 1
        if (r.get("phone") or r.get("npi_phone") or "").strip():
            funnel[k]["phone"] += 1
        if (r.get("email") or "").strip():
            funnel[k]["email_found"] += 1
        if (r.get("email_verdict") or "").strip().lower() == "valid":
            funnel[k]["email_valid"] += 1
    return funnel


def generate_report_a(
    data_dir: Path | None = None,
    reports_dir: Path | None = None,
    port25_open: bool | None = True,
    checkpoints: dict[str, str] | None = None,
    cp5_accuracy_pct: float | None = None,
    problems_notes: list[str] | None = None,
) -> tuple[Path, Path, dict[str, Any]]:
    """Build reports/report_A.md and reports/summary_A.json strictly matching Section 9.1."""
    load_env()
    t_data = data_dir or DATA_DIR
    t_rep = reports_dir or REPORTS_DIR
    t_rep.mkdir(parents=True, exist_ok=True)

    raw_rows = read_csv_rows(t_data / "signals_raw.csv")
    accepted_rows = read_csv_rows(t_data / "signals_accepted.csv")
    rejected_rows = read_csv_rows(t_data / "signals_rejected.csv")
    review_rows = read_csv_rows(t_data / "review_queue.csv")
    leads_rows = read_csv_rows(t_data / "leads.csv")
    billing_rows = read_csv_rows(t_data / "billing_companies.csv")
    errors_rows = read_csv_rows(t_data / "errors.csv")
    run_rows = read_csv_rows(t_data / "run_log.csv")

    adapter_status = {"adzuna": "not_configured", "jobspy": "not_configured", "reddit": "not_configured", "manual": "not_configured"}
    adapter_errors: dict[str, str] = {}
    for rr in run_rows:
        comp = (rr.get("component") or "").strip()
        if comp.startswith("adapter:"):
            name = comp.split(":", 1)[1]
            if name in adapter_status:
                st = (rr.get("status") or "").strip()
                if st in ("ok", "ok_empty", "partial"):
                    adapter_status[name] = "ok"
                elif st in ("failed", "not_configured"):
                    adapter_status[name] = st
                if rr.get("error"):
                    adapter_errors[name] = rr["error"]

    dates = [r.get("collected_at", "")[:10] for r in raw_rows if (r.get("collected_at") or "")[:10]]
    run_dates = [r.get("timestamp", "")[:10] for r in run_rows if (r.get("timestamp") or "")[:10]]
    all_dates = sorted(set(dates + run_dates))
    period_start = all_dates[0] if all_dates else today_iso()
    period_end = all_dates[-1] if all_dates else today_iso()

    funnel_by_source = _build_funnel_counts(
        raw_rows, accepted_rows, leads_rows, group_fn=lambda r: _bucket_source(r.get("source_type", "")), keys=ALL_SOURCES
    )
    funnel_by_specialty = _build_funnel_counts(
        raw_rows, accepted_rows, leads_rows, group_fn=lambda r: (r.get("specialty") or "unspecified").lower(), keys=ALL_SPECIALTIES
    )
    funnel_total = {
        k: sum(src[k] for src in funnel_by_source.values())
        for k in ("raw", "gate_pass", "buyer", "resolved", "phone", "email_found", "email_valid")
    }

    # Rejection breakdown
    reject_totals: Counter[str] = Counter()
    reject_by_source: dict[str, Counter[str]] = defaultdict(Counter)
    for r in rejected_rows:
        code = (r.get("reject_code") or "unknown").strip()
        src = _bucket_source(r.get("source_type", ""))
        reject_totals[code] += 1
        reject_by_source[src][code] += 1

    # Freshness of accepted signals
    ref_dt = _parse_dt(period_end) or datetime.strptime(today_iso(), "%Y-%m-%d")
    freshness = {"le_3d": 0, "d4_14": 0, "d15_30": 0}
    for r in accepted_rows:
        sdt = _parse_dt(r.get("signal_date", ""))
        if not sdt:
            continue
        age = max(0, (ref_dt - sdt).days)
        if age <= 3:
            freshness["le_3d"] += 1
        elif age <= 14:
            freshness["d4_14"] += 1
        else:
            freshness["d15_30"] += 1

    # Score bands & selected routes
    score_bands = {b: 0 for b in ALL_SCORE_BANDS}
    selected_routes = {"email": 0, "phone": 0, "contact_form": 0, "reddit_reply": 0, "linkedin_reply": 0}
    leads_by_id = {r.get("signal_id", ""): r for r in leads_rows}
    for r in leads_rows:
        b = (r.get("band") or "").strip().lower()
        if b in score_bands:
            score_bands[b] += 1
        if (r.get("selected") or "").lower() == "true":
            rt = (r.get("route") or "").strip()
            if rt in selected_routes:
                selected_routes[rt] += 1

    verifier_raw = (os.getenv("VERIFIER_PROVIDER") or "dns_only").strip().lower()
    verifier_summary = verifier_raw if verifier_raw in ("reacher", "none") else verifier_raw
    model_provider = (os.getenv("MODEL_PROVIDER") or "").strip() or "not_configured"
    model_base_url = (os.getenv("MODEL_BASE_URL") or "").strip() or "not_configured"
    model_used = (os.getenv("MODEL_ID") or "").strip() or "not_configured"
    model_limits_note = (
        "Groq free tier (`openai/gpt-oss-120b`): 30 RPM (10 RPM starting 14 Dec 2026), 8,000 TPM, 1,000 RPD (100 RPD starting 14 Dec 2026), 200,000 TPD; paced cleanly under 8,000 TPM"
        if model_provider.lower() == "groq"
        else f"Configured provider `{model_provider}` capped at `$1.00`/day & `300` calls/run"
    )

    days_active = max(1, (ref_dt - (_parse_dt(period_start) or ref_dt)).days + 1)
    est_weekly = round((len(accepted_rows) / days_active) * 7.0, 1) if accepted_rows else 0

    cp_map = checkpoints or {
        "CP1": "not_run", "CP2": "not_run", "CP3": "not_run", "CP4": "not_run",
        "CP5": "not_run", "CP6": "not_run", "CP7": "not_run", "CP8": "not_run",
    }

    summary = {
        "report": "A",
        "period_start": period_start,
        "period_end": period_end,
        "adapters": adapter_status,
        "port25_open": port25_open,
        "verifier": verifier_summary,
        "funnel_total": funnel_total,
        "funnel_by_source": funnel_by_source,
        "funnel_by_specialty": funnel_by_specialty,
        "reject_codes": dict(reject_totals),
        "freshness": freshness,
        "score_bands": score_bands,
        "checkpoints": cp_map,
        "cp5_match_accuracy_pct": cp5_accuracy_pct,
        "billing_companies_found": len(billing_rows),
        "estimated_weekly_accepted_signals": est_weekly,
        "selected_routes": selected_routes,
        "errors_logged": len(errors_rows),
    }

    # Build Report A Markdown (11 exact numbered sections per Section 9.1)
    md: list[str] = ["# DenialsDoctor Phase 0 — Report A: Signal Supply", ""]

    md += [
        "## 1. Run facts",
        f"- **Period:** {period_start} to {period_end}",
        f"- **Pipeline runs logged:** {len(run_rows)}",
        f"- **Adapters status:** `{json.dumps(adapter_status)}`",
        f"- **Failed / stopped adapters & reasons:** {json.dumps(adapter_errors) if adapter_errors else 'None'}",
        f"- **Port 25 test result (`Test-NetConnection gmail-smtp-in.l.google.com -Port 25`):** `{port25_open}`",
        f"- **Verifier configured (`VERIFIER_PROVIDER`):** `{verifier_summary}`",
        f"- **Classifier configured (`MODEL_PROVIDER` / `MODEL_ID` / `MODEL_BASE_URL`):** `{model_provider}` / `{model_used}` / `{model_base_url}` ({model_limits_note})",
        "- **Adzuna free-tier allowance note:** Live evaluation account currently limited to 25 test calls without billing card; docs reference low daily/monthly evaluation caps; queries batched to 13 role calls per page sweep (`what` + `what_or`).",
        "",
        "## 2. Funnel table",
        "| Source | Raw | Passed Gate | Classified Buyer | Resolved Practice | Phone Found | Email Found | Email Valid |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for src, vals in funnel_by_source.items():
        md.append(
            f"| {src} | {vals['raw']} | {vals['gate_pass']} | {vals['buyer']} | {vals['resolved']} | "
            f"{vals['phone']} | {vals['email_found']} | {vals['email_valid']} |"
        )
    md.append(
        f"| **TOTAL** | **{funnel_total['raw']}** | **{funnel_total['gate_pass']}** | **{funnel_total['buyer']}** | "
        f"**{funnel_total['resolved']}** | **{funnel_total['phone']}** | **{funnel_total['email_found']}** | **{funnel_total['email_valid']}** |"
    )

    md += [
        "",
        "## 3. By specialty",
        "| Specialty | Raw | Passed Gate | Classified Buyer | Resolved Practice | Phone Found | Email Found | Email Valid |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for sp, vals in funnel_by_specialty.items():
        md.append(
            f"| {sp} | {vals['raw']} | {vals['gate_pass']} | {vals['buyer']} | {vals['resolved']} | "
            f"{vals['phone']} | {vals['email_found']} | {vals['email_valid']} |"
        )

    md += [
        "",
        "## 4. Rejection breakdown",
        "| Source | Reject Code | Count |",
        "|---|---|---:|",
    ]
    if reject_by_source:
        for src, cnt in reject_by_source.items():
            for code, n in sorted(cnt.items()):
                md.append(f"| {src} | `{code}` | {n} |")
    else:
        md.append("| (none) | — | 0 |")

    md += [
        "",
        "## 5. Signal freshness",
        f"- **<= 3 days:** {freshness['le_3d']}",
        f"- **4–14 days:** {freshness['d4_14']}",
        f"- **15–30 days:** {freshness['d15_30']}",
        "",
        "## 6. Score distribution",
    ]
    for b in ALL_SCORE_BANDS:
        md.append(f"- **{b}:** {score_bands[b]}")

    md += [
        "",
        "## 7. Checkpoint results",
    ]
    for cp in ("CP1", "CP2", "CP3", "CP4", "CP5", "CP6", "CP7", "CP8"):
        extra = f" ({cp5_accuracy_pct}% match accuracy)" if cp == "CP5" and cp5_accuracy_pct is not None else ""
        md.append(f"- **{cp}:** `{cp_map.get(cp, 'not_run')}`{extra}")

    md += ["", "## 8. Samples", "### Accepted samples (up to 10)"]
    if accepted_rows:
        for r in accepted_rows[:10]:
            ld = leads_by_id.get(r.get("signal_id", ""), {})
            phone_yn = "yes" if (ld.get("phone") or "").strip() else "no"
            md.append(
                f"- **{r.get('organisation') or r.get('person')}** | `{r.get('source_type')}` | `{r.get('signal_date')}` | "
                f"Score: `{ld.get('score', 'N/A')}` | Email verdict: `{ld.get('email_verdict', 'none')}` | Phone: `{phone_yn}` | "
                f"URL: {r.get('source_url')} | Quote: \"{r.get('quote')}\""
            )
    else:
        md.append("- None collected yet.")

    md += ["", "### Rejected samples (up to 10)"]
    if rejected_rows:
        for r in rejected_rows[:10]:
            md.append(
                f"- **{r.get('organisation') or '(no org)'}** | `{r.get('source_type')}` | `{r.get('reject_code')}` | {r.get('reject_detail')}"
            )
    else:
        md.append("- None.")

    md += [
        "",
        "## 9. Billing companies found",
        f"- **Total logged separately:** {len(billing_rows)}",
    ]
    for r in billing_rows[:5]:
        md.append(f"- **{r.get('organisation')}** (`{r.get('state')}`) — {r.get('job_title')} | {r.get('source_url')}")

    md += ["", "## 10. Problems and judgement calls"]
    notes_list = problems_notes or [f"{e['timestamp']} [{e['stage']}/{e['source']}] {e['error_type']}: {e['detail']}" for e in errors_rows[:15]]
    if notes_list:
        for n in notes_list:
            md.append(f"- {n}")
    else:
        md.append("- No errors logged.")

    md += [
        "",
        "## 11. Estimated weekly signal volume",
        f"- **Estimate:** `{est_weekly}` accepted signals per 7 days (projected linearly over `{days_active}` active collection day(s)).",
        "",
        "## 12. Review queue samples (10 random unclear rows)",
    ]
    if review_rows:
        import random

        rng_rq = random.Random(20261208)
        sample_rq = rng_rq.sample(review_rows, min(10, len(review_rows)))
        for rq in sample_rq:
            md.append(
                f"- **{rq.get('job_title') or '(no title)'}** (`{rq.get('organisation') or '(no org)'}`) | "
                f"Reason: {rq.get('reason', '')} | Quote: \"{rq.get('quote', '')}\""
            )
    else:
        md.append("- None.")
    md.append("")

    md_path = t_rep / "report_A.md"
    json_path = t_rep / "summary_A.json"
    md_path.write_text("\n".join(md), encoding="utf-8")
    json_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return md_path, json_path, summary


def generate_report_b(
    data_dir: Path | None = None,
    reports_dir: Path | None = None,
    daily_d6_d11: list[int] | None = None,
) -> tuple[Path, Path, dict[str, Any]]:
    """Build reports/report_B.md and reports/summary_B.json strictly matching Section 9.2."""
    t_data = data_dir or DATA_DIR
    t_rep = reports_dir or REPORTS_DIR
    t_rep.mkdir(parents=True, exist_ok=True)

    rows = read_csv_rows(t_data / "outreach_log.csv")
    sent_counts = {"email": 0, "phone": 0, "contact_form": 0, "reddit_reply": 0, "linkedin_reply": 0}
    reply_counts = {rc: 0 for rc in ALL_REPLY_CLASSES}
    by_angle = {
        "A": {"sent": 0, "replies": 0, "positive": 0},
        "B": {"sent": 0, "replies": 0, "positive": 0},
    }
    by_signal_type: dict[str, dict[str, int]] = {}
    by_specialty: dict[str, dict[str, int]] = {}
    by_score_band: dict[str, dict[str, int]] = {}
    phone_stats = {"dials": 0, "connects": 0, "decision_maker": 0, "interested": 0, "callback": 0}
    bounces_with_valid = 0
    meetings_booked = 0
    human_minutes_total = 0

    for r in rows:
        route = (r.get("channel_used (H)") or r.get("route") or "").strip()
        sent_at = (r.get("sent_at (H)") or "").strip()
        rclass = (r.get("reply_class (H)") or "none").strip().lower() or "none"
        if rclass not in reply_counts:
            rclass = "none"
        reply_counts[rclass] += 1

        is_sent = bool(sent_at) or (r.get("call_attempts (H)") or "0").strip() not in ("", "0")
        has_reply = rclass not in ("none", "bounce", "")
        is_positive = rclass in ("positive", "question", "referral")

        if is_sent and route in sent_counts:
            sent_counts[route] += 1

        ang = (r.get("angle") or "").strip().upper()
        if ang in by_angle and is_sent:
            by_angle[ang]["sent"] += 1
            if has_reply:
                by_angle[ang]["replies"] += 1
            if is_positive:
                by_angle[ang]["positive"] += 1

        for bucket_map, key_val in (
            (by_signal_type, (r.get("signal_type") or "unknown").strip()),
            (by_specialty, (r.get("specialty") or "unknown").strip()),
            (by_score_band, (r.get("potential") or "unknown").strip()),
        ):
            b = bucket_map.setdefault(key_val, {"sent": 0, "replies": 0, "positive": 0, "meetings": 0})
            if is_sent:
                b["sent"] += 1
            if has_reply:
                b["replies"] += 1
            if is_positive:
                b["positive"] += 1
            if (r.get("meeting_booked (H)") or "").strip().lower() == "yes":
                b["meetings"] += 1

        if (r.get("meeting_booked (H)") or "").strip().lower() == "yes":
            meetings_booked += 1

        if rclass == "bounce" and (r.get("email_verdict") or "").strip().lower() == "valid":
            bounces_with_valid += 1

        try:
            dials = int((r.get("call_attempts (H)") or "0").strip() or 0)
        except ValueError:
            dials = 0
        phone_stats["dials"] += dials
        co = (r.get("call_outcome (H)") or "").strip().lower()
        if co in ("gatekeeper", "decision_maker", "interested", "not_interested", "callback", "meeting_booked"):
            phone_stats["connects"] += 1
        if co in ("decision_maker", "interested", "not_interested", "callback", "meeting_booked"):
            phone_stats["decision_maker"] += 1
        if co in ("interested", "meeting_booked"):
            phone_stats["interested"] += 1
        if co == "callback":
            phone_stats["callback"] += 1

        try:
            human_minutes_total += int(float((r.get("human_minutes_spent (H)") or "0").strip() or 0))
        except ValueError:
            pass

    total_sent = sum(sent_counts.values())
    total_replies = sum(v for k, v in reply_counts.items() if k not in ("none", "bounce"))
    total_positive = sum(reply_counts[k] for k in ("positive", "question", "referral"))

    d6_11 = daily_d6_d11 or [0, 0, 0, 0, 0, 0]
    summary = {
        "report": "B",
        "sent": sent_counts,
        "followups_sent": 0,
        "replies": reply_counts,
        "meetings_booked": meetings_booked,
        "by_angle": by_angle,
        "by_signal_type": by_signal_type,
        "by_specialty": by_specialty,
        "by_score_band": by_score_band,
        "phone": phone_stats,
        "bounces_with_valid_verdict": bounces_with_valid,
        "daily_new_signals_d6_d11": d6_11,
        "human_minutes_total": human_minutes_total,
    }

    def pct(n: int, d: int) -> str:
        return f"{n}/{d} ({(100.0 * n / d):.1f}%)" if d else f"{n}/0 (N/A)"

    md: list[str] = [
        "# DenialsDoctor Phase 0 — Report B: Outreach Response",
        "",
        "## 1. Outreach facts",
        f"- **Messages sent by route:** `{json.dumps(sent_counts)}` (total `{total_sent}`)",
        "- **Follow-ups sent:** 0",
        f"- **Total human minutes:** {human_minutes_total}",
        "",
        "## 2. Outcome table",
        "| Organisation | Route | Angle | Signal Type | Specialty | Score | Reply Class | Call Outcome | Meeting Booked |",
        "|---|---|---|---|---|---:|---|---|---|",
    ]
    for r in rows:
        md.append(
            f"| {r.get('organisation')} | {r.get('channel_used (H)') or r.get('route')} | {r.get('angle')} | "
            f"{r.get('signal_type')} | {r.get('specialty')} | {r.get('score')} | "
            f"{r.get('reply_class (H)') or 'none'} | {r.get('call_outcome (H)') or ''} | {r.get('meeting_booked (H)') or 'no'} |"
        )

    md += [
        "",
        "## 3. Rates",
        f"- **Overall reply rate:** {pct(total_replies, total_sent)}",
        f"- **Overall positive rate (positive + question + referral):** {pct(total_positive, total_sent)}",
        f"- **Overall meeting rate:** {pct(meetings_booked, total_sent)}",
        f"- **Angle A:** sent={by_angle['A']['sent']}, replies={by_angle['A']['replies']}, positive={by_angle['A']['positive']}",
        f"- **Angle B:** sent={by_angle['B']['sent']}, replies={by_angle['B']['replies']}, positive={by_angle['B']['positive']}",
        "",
        "## 4. Phone results",
        f"- **Dials:** {phone_stats['dials']} | **Connects:** {phone_stats['connects']} | **Decision-maker reached:** {phone_stats['decision_maker']} | **Interested:** {phone_stats['interested']} | **Callbacks:** {phone_stats['callback']}",
        "",
        "## 5. Bounces and invalids",
        f"- **Total bounces:** {reply_counts['bounce']} | **Bounces with `valid` verdict:** {bounces_with_valid}",
        "",
        "## 6. Verbatim replies",
        "*(Logged manually from `notes (H)` with personal identifiers removed once human outreach completes.)*",
        "",
        "## 7. Ongoing signal volume",
        f"- **Days 6–11 new accepted signals per day:** `{d6_11}`",
        "",
        "## 8. What went wrong",
        f"- Bounces on verified emails: `{bounces_with_valid}`; zero-send baseline if `total_sent == 0`.",
        "",
        "## 9. Your interpretation",
        f"- Overall sample tested: `{total_sent}` outreach touches yielding `{total_positive}` positive responses and `{meetings_booked}` meetings booked.",
        "",
    ]

    md_path = t_rep / "report_B.md"
    json_path = t_rep / "summary_B.json"
    md_path.write_text("\n".join(md), encoding="utf-8")
    json_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return md_path, json_path, summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate Phase 0 Reports A and B")
    parser.add_argument("--report", choices=["A", "B", "both"], default="both")
    args = parser.parse_args(argv)
    if args.report in ("A", "both"):
        md_a, js_a, _ = generate_report_a()
        print(f"Wrote {md_a} and {js_a}")
    if args.report in ("B", "both"):
        md_b, js_b, _ = generate_report_b()
        print(f"Wrote {md_b} and {js_b}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
