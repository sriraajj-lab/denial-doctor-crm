"""Manual signals CSV adapter (LINKEDIN-PAIN and MANUAL-SIGNAL)."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from src.common import (
    DATA_DIR,
    log_error,
    read_csv_rows,
    redact_if_phi,
    sha256_signal_id,
    utc_now_iso,
)


def collect_manual(manual_csv: Path | None = None) -> dict[str, Any]:
    """Load human-entered signals from data/manual_signals.csv; Gate validates/rejects rows."""
    target = manual_csv or (DATA_DIR / "manual_signals.csv")
    if not target.exists():
        err = f"Manual signal file not found: {target}"
        log_error("collect", "manual", "", "missing_file", err)
        return {"adapter": "manual", "status": "failed", "rows": [], "error": err}

    raw_rows = read_csv_rows(target)
    rows: list[dict[str, Any]] = []
    for idx, r in enumerate(raw_rows, start=1):
        src_url = (r.get("source_url") or "").strip()
        sig_date = (r.get("signal_date") or "").strip()
        raw_quote = (r.get("quote") or "").strip()
        org = (r.get("organisation") or "").strip()
        person = (r.get("person") or "").strip()
        role = (r.get("role") or "").strip()
        notes = (r.get("notes") or "").strip()

        source_type = "LINKEDIN-PAIN" if "linkedin.com" in src_url.lower() else "MANUAL-SIGNAL"
        ext_key = src_url or f"row:{idx}:{org}:{sig_date}:{raw_quote[:40]}"
        sig_id = sha256_signal_id(source_type, ext_key)

        quote, phi1 = redact_if_phi(raw_quote)
        notes_safe, phi2 = redact_if_phi(notes)
        phi_risk = phi1 or phi2

        rows.append(
            {
                "signal_id": sig_id,
                "source_type": source_type,
                "source_external_id": ext_key,
                "source_url": src_url,
                "signal_date": sig_date,
                "quote": quote,
                "organisation": org,
                "person": person,
                "role": role,
                "job_title": notes_safe[:120] if not phi_risk else "",
                "state": "",
                "city": "",
                "specialty": "",
                "description_excerpt": "" if phi_risk else notes_safe[:5000],
                "channel_hint": "linkedin_only" if source_type == "LINKEDIN-PAIN" else "",
                "collected_at": utc_now_iso(),
                "phi_risk": "true" if phi_risk else "false",
            }
        )

    return {
        "adapter": "manual",
        "status": "ok" if rows else "ok_empty",
        "rows": rows,
        "error": "",
    }
