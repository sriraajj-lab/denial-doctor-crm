"""Shared configuration, HTTP throttling, logging, PHI checks, and CSV I/O."""
from __future__ import annotations

import csv
import hashlib
import os
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import yaml
from dotenv import load_dotenv

PHASE0_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PHASE0_ROOT / "data"
OUTREACH_DIR = PHASE0_ROOT / "outreach"
REPORTS_DIR = PHASE0_ROOT / "reports"
CONFIG_DIR = PHASE0_ROOT / "config"
FIXTURES_DIR = PHASE0_ROOT / "tests" / "fixtures"

# Ensure output directories exist cleanly
for _d in (DATA_DIR, OUTREACH_DIR, REPORTS_DIR, CONFIG_DIR, FIXTURES_DIR):
    _d.mkdir(parents=True, exist_ok=True)


def load_env(env_path: Path | None = None, override: bool = False) -> Path | None:
    """Load secrets from .env without overriding already-set process/test vars."""
    target = env_path or (PHASE0_ROOT / ".env")
    if target.exists():
        load_dotenv(target, override=override)
        return target
    return None


def load_search_terms(config_path: Path | None = None) -> dict[str, Any]:
    """Load YAML search terms, exclusion markers, and specialty taxonomies."""
    target = config_path or (CONFIG_DIR / "search_terms.yaml")
    with target.open("r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def today_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def sha256_signal_id(source_type: str, source_external_id: str) -> str:
    """Deterministic primary key per spec Section 4."""
    payload = f"{source_type.strip()}|{source_external_id.strip()}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def normalize_token(text: str) -> str:
    cleaned = re.sub(r"[^a-z0-9\s]", " ", (text or "").lower())
    return re.sub(r"\s+", " ", cleaned).strip()


def normalize_employer(org: str) -> str:
    toks = normalize_token(org)
    # Remove trailing corporate suffixes for deduplication only
    suffixes = {"llc", "inc", "pllc", "pc", "pa", "corp", "corporation", "ltd", "llp", "co"}
    parts = [p for p in toks.split() if p not in suffixes]
    return " ".join(parts)


def job_dedupe_key(org: str, title: str, state: str) -> str:
    return f"{normalize_employer(org)}|{normalize_token(title)}|{normalize_token(state)}"


_PHI_PATTERNS = [
    re.compile(r"\b(?:patient\s+name|pt\.?\s*name)\s*[:=#\-]\s*[A-Z][a-z]{1,20}(?:\s+[A-Z][a-z]{1,20})?\b"),
    re.compile(r"\b(?:patient\s+id|member\s+id|subscriber\s+id|mrn)\s*[:=#]\s*(?=[A-Za-z0-9\-]*\d)[A-Za-z0-9\-]{4,}\b", re.I),
    re.compile(r"\b(?:dob|date\s+of\s+birth)\s*[:=#]\s*(?:\d{1,2}[/-]\d{1,2}[/-]\d{2,4}|\d{4}-\d{2}-\d{2})\b", re.I),
    re.compile(r"\bclaim\s*(?:#|no\.?|number|id)\s*[:=#]?\s*(?=[A-Za-z0-9\-]*\d)[A-Za-z0-9\-]{4,}\b", re.I),
    re.compile(r"\bpolicy\s*(?:#|no\.?|number)\s*[:=#]?\s*(?=[A-Za-z0-9\-]*\d)[A-Za-z0-9\-]{4,}\b", re.I),
    re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),  # SSN format
]


def has_phi_risk(text: str) -> bool:
    """Return True if text appears to contain patient/claim/member identifiers."""
    if not text:
        return False
    return any(p.search(text) for p in _PHI_PATTERNS)


def redact_if_phi(text: str) -> tuple[str, bool]:
    if has_phi_risk(text):
        return "", True
    return text, False


DEFAULT_BOILERPLATE_PHRASES = (
    "benefits offered",
    "equal opportunity",
    "apply now",
    "learn more",
    "click here",
    "job type",
    "pay range",
)


def _is_boilerplate(text: str, boilerplate: list[str] | tuple[str, ...] | None = None) -> bool:
    low = (text or "").lower()
    phrases = boilerplate if boilerplate is not None else DEFAULT_BOILERPLATE_PHRASES
    return any(p.lower() in low for p in phrases)


def _split_verbatim_candidates(raw_text: str) -> list[str]:
    """Extract verbatim lines and sentence spans that actually occur inside raw_text."""
    candidates: list[str] = []
    for raw_line in raw_text.splitlines():
        line = raw_line.strip()
        if len(line) < 10 or not re.search(r"[A-Za-z0-9]{2,}", line):
            continue
        # Split long paragraphs on sentence boundaries while keeping exact characters
        parts = re.split(r"(?<=[.!?])\s+", line)
        if len(parts) > 1:
            for p in parts:
                p_clean = p.strip()
                if len(p_clean) >= 15 and re.search(r"[A-Za-z0-9]{2,}", p_clean):
                    candidates.append(p_clean)
        candidates.append(line)
    if not candidates and raw_text.strip():
        candidates.append(raw_text.strip())
    return candidates


def extract_verbatim_quote(
    raw_text: str,
    keywords: list[str] | None = None,
    min_len: int = 10,
    max_len: int = 290,
    job_title: str = "",
    boilerplate_phrases: list[str] | None = None,
) -> str:
    """Extract quote (10-300 chars) requiring role/pain keyword match and skipping boilerplate.

    Falls back to 'job_title: <first non-boilerplate sentence>' if no sentence qualifies.
    """
    if not raw_text:
        return ""
    bp = boilerplate_phrases if boilerplate_phrases is not None else list(DEFAULT_BOILERPLATE_PHRASES)
    candidates = _split_verbatim_candidates(raw_text)
    non_bp = [c for c in candidates if not _is_boilerplate(c, bp)]
    pool = non_bp if non_bp else candidates
    kw_list = [k.lower() for k in (keywords or []) if k]

    # Prefer substantive sentences matching role/pain keywords cleanly
    substantive = [c for c in pool if len(c) >= 35] or pool
    for cand in substantive:
        low = cand.lower()
        for kw in kw_list:
            pos = low.find(kw)
            if pos != -1:
                if len(cand) <= max_len:
                    return cand
                start = max(0, pos - 60)
                if start > 0 and cand[start - 1] != " ":
                    sp = cand.find(" ", start)
                    if sp != -1 and sp < pos:
                        start = sp + 1
                end = min(len(cand), start + max_len)
                snippet = cand[start:end].strip()
                if len(snippet) >= min_len and not _is_boilerplate(snippet, bp):
                    return snippet

    # Fallback: job title + first non-boilerplate sentence
    first = ""
    for c in non_bp:
        if len(c) >= 20 and not c.startswith("**") and re.search(r"[A-Za-z0-9]{2,}", c):
            first = c
            break
    if not first:
        for c in pool:
            if re.search(r"[A-Za-z0-9]{2,}", c):
                first = c
                break

    if job_title and first:
        combined = f"{job_title.strip()}: {first}".strip()
        if len(combined) <= max_len:
            return combined
        return combined[:max_len].rsplit(" ", 1)[0].strip()

    if len(first) <= max_len:
        return first if len(first) >= min_len else ""
    return first[:max_len].rsplit(" ", 1)[0].strip()


def _has_imaging_obgyn_mismatch(text: str, taxonomy: str = "") -> bool:
    """Imaging, radiology, and mammography centers must never tag as obgyn."""
    raw_low = (text or "").lower()
    tax_low = (taxonomy or "").lower()
    if any(k in tax_low for k in ("imaging", "radiology", "mammography")):
        return True
    if any(
        phrase in raw_low
        for phrase in (
            "imaging center",
            "imaging centre",
            "imaging specialists",
            "women's imaging",
            "womens imaging",
            "breast imaging",
            "diagnostic imaging",
        )
    ):
        return True
    return bool(re.search(r"\b(?:radiology|mammography)\b", raw_low))


def detect_specialty_bucket(text: str, cfg: dict[str, Any], taxonomy: str = "") -> tuple[str, str]:
    """Return (canonical_specialty, matched_term) or ('', '') if unconfirmed."""
    raw_low = (text or "").lower()
    low = f" {normalize_token(text)} "
    tax_low = (taxonomy or "").lower()
    imaging_mismatch = _has_imaging_obgyn_mismatch(text, taxonomy)
    if not imaging_mismatch and any(t in tax_low for t in ("obstetric", "gynecolog")):
        return "obgyn", f"taxonomy:{taxonomy}"
    if "internal medicine" in tax_low:
        return "internal_medicine", f"taxonomy:{taxonomy}"
    if "pain medicine" in tax_low or "interventional pain" in tax_low:
        return "pain_management", f"taxonomy:{taxonomy}"

    buckets = cfg.get("specialty_buckets", {})
    for bucket, terms in buckets.items():
        if bucket == "obgyn" and imaging_mismatch:
            continue
        for term in terms:
            tl = term.lower().strip()
            # Rule 1f: bare 'women', 'womens', 'women's health', 'pelvic', 'female' alone never set obgyn
            if bucket == "obgyn" and tl in ("women", "womens", "women's health", "womens health", "pelvic", "female"):
                continue
            norm_term = normalize_token(term)
            if tl in ("obstetric", "gynecolog"):
                if tl in raw_low:
                    return bucket, term
            elif tl in raw_low or (norm_term and f" {norm_term} " in low):
                return bucket, term
    # Also check flat specialty_terms list (skipping bare women's health under Rule 1f)
    for term in cfg.get("specialty_terms", []):
        tl = term.lower().strip()
        if tl in ("women", "womens", "women's health", "womens health", "pelvic", "female"):
            continue
        if tl in raw_low:
            bkt = infer_bucket_from_term(term)
            if bkt == "obgyn" and imaging_mismatch:
                continue
            return bkt, term
    return "", ""


def infer_bucket_from_term(term: str) -> str:
    t = (term or "").lower()
    if any(x in t for x in ("gyn", "ob/", "ob-gyn", "obstetric", "women's health clinic", "womens health clinic")):
        return "obgyn"
    if "internal" in t:
        return "internal_medicine"
    if any(x in t for x in ("pain", "spine")):
        return "pain_management"
    return "unknown"


def is_hospital_or_too_large(
    org: str,
    text: str = "",
    cfg: dict[str, Any] | None = None,
    npi_org: str = "",
    website: str = "",
) -> bool:
    """Rule 2c: Apply hospital/medical center, university & named-system markers to employer name, NPI org name & website brand only."""
    cfg = cfg or {}
    brand_pool = f"{org or ''} {npi_org or ''} {website or ''}".lower()
    for marker in cfg.get("hospital_system_markers", []):
        if marker.lower() in brand_pool:
            return True
    pr_cfg = cfg.get("post_resolve_health_systems", {})
    for om in pr_cfg.get("org_markers", []):
        if om.lower() in brand_pool:
            return True
    org_norm = normalize_employer(org)
    npi_norm = normalize_employer(npi_org)
    if org_norm in ("mercy", "baptist") or npi_norm in ("mercy", "baptist"):
        return True
    word_boundary_systems = {"hca", "bjc", "evms", "mayo", "baptist", "parkview"}
    for ns in pr_cfg.get("named_systems", []):
        nsl = ns.lower()
        if nsl in word_boundary_systems:
            if re.search(rf"\b{re.escape(nsl)}\b", brand_pool):
                return True
        elif nsl in brand_pool:
            return True
    return False


def is_staffing_agency(org: str, text: str, cfg: dict[str, Any]) -> bool:
    """Rule 2a: Require our client, on behalf of, recruiting firm, staffing agency, or employer staffing/recruiting/talent."""
    org_low = (org or "").lower()
    txt_low = (text or "").lower()
    if re.search(r"\bour\s+[^.!?\n]{1,40}\bclient\b", txt_low):
        return True
    if "our client" in txt_low or "recruiting firm" in txt_low:
        return True
    if "on behalf of" in txt_low and not re.search(
        r"\bon behalf of (?:the |our |their )?(?:patients?|practice|clinic|physicians?|doctors?|providers?)\b",
        txt_low,
    ):
        return True
    if re.search(r"\bstaffing\s+(?:agency|firm|company|partner|solutions|service|group)\b", txt_low):
        return True
    for marker in cfg.get("staffing_agency_markers", []):
        m = marker.lower().strip()
        if not m or m == "confidential":
            continue
        if m in ("our client", "on behalf of", "recruiting firm"):
            if m in org_low:
                return True
        elif m in org_low:
            return True
    return False


def is_billing_company(org: str, text: str, cfg: dict[str, Any]) -> bool:
    org_low = (org or "").lower()
    txt_low = f"{org_low} {(text or '').lower()}"
    desc_markers = {
        "billing company",
        "medical billing company",
        "medical billing services",
        "provider of billing services",
        "medical billing outsourcing",
        "provider of revenue cycle management",
        "revenue cycle management (rcm) and risk adjustment services",
        "provider of health information management",
        "coding, auditing, and consulting services",
        "health information management (him) coding",
        "managed service provider",
    }
    desc_markers.update(m.lower() for m in cfg.get("billing_company_desc_markers", []))
    for marker in cfg.get("billing_company_markers", []):
        ml = marker.lower()
        if ml in org_low or (ml in desc_markers and ml in txt_low):
            return True
    for dm in desc_markers:
        if dm in txt_low:
            return True
    # Common BPO / billing-company titles when organization contains "billing", "rcm", or "coding consulting"
    if any(
        tok in org_low
        for tok in (
            "billing",
            "rcm",
            "revenue cycle",
            "coding solutions",
            "coding & consulting",
            "coding and consulting",
            "gebbs",
            "xtensys",
        )
    ):
        return True
    return False


class HostRateLimiter:
    """Enforce >= min_delay_sec between requests to any single host."""

    def __init__(self, min_delay_sec: float | None = None) -> None:
        env_val = os.getenv("HTTP_MIN_DELAY_SECONDS", "2.0")
        self.min_delay = float(min_delay_sec if min_delay_sec is not None else env_val)
        self._lock = threading.Lock()
        self._last_seen: dict[str, float] = {}

    def wait_for_url(self, url: str) -> None:
        host = urlparse(url).netloc.lower() or "default"
        with self._lock:
            now = time.monotonic()
            prev = self._last_seen.get(host)
            if prev is not None:
                elapsed = now - prev
                if elapsed < self.min_delay:
                    time.sleep(self.min_delay - elapsed)
            self._last_seen[host] = time.monotonic()


RATE_LIMITER = HostRateLimiter()

# Canonical CSV Schemas
SIGNALS_RAW_FIELDS = [
    "signal_id",
    "source_type",
    "source_external_id",
    "source_url",
    "signal_date",
    "quote",
    "organisation",
    "person",
    "role",
    "job_title",
    "state",
    "city",
    "specialty",
    "description_excerpt",
    "channel_hint",
    "collected_at",
    "phi_risk",
]

SIGNALS_ACCEPTED_FIELDS = SIGNALS_RAW_FIELDS + ["gate_checked_at"]

SIGNALS_REJECTED_FIELDS = [
    "signal_id",
    "source_type",
    "source_external_id",
    "source_url",
    "signal_date",
    "quote",
    "organisation",
    "job_title",
    "state",
    "reject_code",
    "reject_detail",
    "checked_at",
]

BILLING_COMPANIES_FIELDS = [
    "signal_id",
    "source_type",
    "source_url",
    "signal_date",
    "organisation",
    "job_title",
    "state",
    "city",
    "quote",
    "collected_at",
]

REVIEW_QUEUE_FIELDS = SIGNALS_ACCEPTED_FIELDS + [
    "classification",
    "confidence",
    "buyer_role",
    "pain_summary",
    "urgency_words_found",
    "reason",
    "classified_at",
]

LEADS_FIELDS = SIGNALS_ACCEPTED_FIELDS + [
    "classification",
    "confidence",
    "buyer_role",
    "pain_summary",
    "urgency_words_found",
    "classify_reason",
    "npi",
    "npi_org_name",
    "taxonomy_description",
    "authorized_official_name",
    "authorized_official_title",
    "npi_phone",
    "npi_city",
    "npi_state",
    "npi_all_cities",
    "npi_all_states",
    "npi_location_count",
    "npi_last_updated",
    "npi_match_score",
    "website",
    "website_source",
    "enterprise_markers",
    "resolve_note",
    "published_emails",
    "contact_name",
    "contact_title",
    "contact_form_url",
    "phone",
    "phone_note",
    "email",
    "email_verdict",
    "verifier_raw",
    "score",
    "band",
    "score_reasons",
    "signal_strength",
    "eligibility_tier",
    "eligibility_reason",
    "selected",
    "route",
    "angle",
    "draft_ref",
]

RESEARCH_QUEUE_FIELDS = list(LEADS_FIELDS)

SUPPRESSED_LEADS_FIELDS = [
    "signal_id",
    "organisation",
    "state",
    "city",
    "npi",
    "npi_org_name",
    "website",
    "eligibility_tier",
    "reason",
    "checked_at",
]

CALL_SHEET_FIELDS = [
    "organisation",
    "specialty",
    "city",
    "state",
    "timezone",
    "best_local_call_window_ist",
    "phone",
    "named_contact",
    "signal_job_title",
    "signal_strength",
    "signal_type",
    "signal_date",
    "verbatim_signal_quote",
    "tier",
    "score",
    "angle",
    "opener_text",
]

OUTREACH_LOG_FIELDS = [
    "signal_id",
    "organisation",
    "specialty",
    "state",
    "signal_type",
    "signal_date",
    "score",
    "potential",
    "route",
    "angle",
    "contact_name",
    "email",
    "email_verdict",
    "phone",
    "draft_ref",
    "sent_at (H)",
    "channel_used (H)",
    "call_attempts (H)",
    "call_outcome (H)",
    "reply_at (H)",
    "reply_class (H)",
    "meeting_booked (H)",
    "human_minutes_spent (H)",
    "notes (H)",
]

ERRORS_FIELDS = ["timestamp", "stage", "source", "item_id", "error_type", "detail"]
RUN_LOG_FIELDS = ["timestamp", "component", "status", "rows_in", "rows_out", "error", "notes"]


def read_csv_rows(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def write_csv_rows(path: Path, fieldnames: list[str], rows: list[dict[str, Any]]) -> None:
    """Atomically write CSV rows via a temp file + os.replace so kills never truncate files."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    with tmp_path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            clean = {k: ("" if row.get(k) is None else str(row.get(k))) for k in fieldnames}
            writer.writerow(clean)
    os.replace(tmp_path, path)


def upsert_csv_rows(
    path: Path,
    fieldnames: list[str],
    new_rows: list[dict[str, Any]],
    key_field: str = "signal_id",
) -> list[dict[str, str]]:
    """Idempotently merge new_rows into path keyed by key_field."""
    existing = read_csv_rows(path)
    by_key: dict[str, dict[str, Any]] = {}
    ordered_keys: list[str] = []
    for row in existing:
        k = (row.get(key_field) or "").strip()
        if not k:
            continue
        if k not in by_key:
            ordered_keys.append(k)
        by_key[k] = row
    for row in new_rows:
        k = str(row.get(key_field) or "").strip()
        if not k:
            continue
        if k not in by_key:
            ordered_keys.append(k)
        by_key[k] = {f: ("" if row.get(f) is None else str(row.get(f))) for f in fieldnames}
    merged = [by_key[k] for k in ordered_keys]
    write_csv_rows(path, fieldnames, merged)
    return read_csv_rows(path)


def append_csv_row(path: Path, fieldnames: list[str], row: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    exists = path.exists() and path.stat().st_size > 0
    with path.open("a", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
        if not exists:
            writer.writeheader()
        clean = {k: ("" if row.get(k) is None else str(row.get(k))) for k in fieldnames}
        writer.writerow(clean)


def log_error(
    stage: str,
    source: str,
    item_id: str,
    error_type: str,
    detail: str,
    path: Path | None = None,
) -> None:
    target = path or (DATA_DIR / "errors.csv")
    append_csv_row(
        target,
        ERRORS_FIELDS,
        {
            "timestamp": utc_now_iso(),
            "stage": stage,
            "source": source,
            "item_id": item_id,
            "error_type": error_type,
            "detail": detail[:500],
        },
    )


def append_run_log(
    component: str,
    status: str,
    rows_in: int,
    rows_out: int,
    error: str = "",
    notes: str = "",
    path: Path | None = None,
) -> None:
    target = path or (DATA_DIR / "run_log.csv")
    append_csv_row(
        target,
        RUN_LOG_FIELDS,
        {
            "timestamp": utc_now_iso(),
            "component": component,
            "status": status,
            "rows_in": rows_in,
            "rows_out": rows_out,
            "error": error[:300],
            "notes": notes[:500],
        },
    )


_NANP_CACHE: set[str] | None = None

BUSINESS_ORG_WORDS = {
    "clinic", "clinics", "medical", "health", "healthcare", "center", "centre", "centers",
    "group", "associates", "assoc", "pa", "pc", "pllc", "llc", "inc", "corp", "corporation",
    "ltd", "llp", "co", "md", "do", "obgyn", "gyn", "pain", "spine", "women", "womens",
    "medicine", "care", "practice", "institute", "specialists", "management", "partners",
    "billing", "solutions", "services", "hospital", "hospitals", "surgical", "surgery", "rehab",
    "wellness", "anesthesia", "imaging", "fertility", "maternity", "doctors", "physicians",
    "family", "pediatric", "urology", "neurology", "dermatology", "radiology", "orthopedic",
    "orthopaedic", "orthopaedics", "orthopedics", "joint", "bone", "gynecology", "obstetrics",
    "internal", "therapy", "anesthesiology", "podiatry", "oncology", "cardiology", "primary",
    "urgent", "university", "college", "system", "systems", "technology", "technologies",
    "biotechnologies", "biosciences", "therapeutics", "diagnostics", "pharmaceuticals",
    "pharmacy", "rcm", "mso", "hr", "staffing", "recruiting", "recruits", "talent",
    "benefits", "insurance", "mammography", "rheumatology", "chiropractic", "chiropra",
    "hospice", "ambulance", "infusion", "dentcare", "foods", "water", "electric", "bank",
    "bancorporation", "ministries", "media", "global", "usa", "ai", "uthealth", "parenthood",
    "planned", "secours", "permanente", "samaritan", "alliance", "memorial", "general",
    "scientific", "traveler", "brilliance", "intermodal", "quench", "homes", "inn",
    "telecare", "anywhere", "garbage", "executive", "power", "garbage", "amherst", "county",
    "city", "state",
}

_CORP_TOKEN_SUFFIXES = (
    "ologies", "ology", "ics", "tech", "care", "med", "health", "pharma",
    "source", "corp", "systems", "services", "diagnostics", "therapeutics",
    "biosciences", "recruits", "benefits", "foods", "homes", "works", "ware",
)


def load_nanp_area_codes(config_path: Path | None = None) -> set[str]:
    """Load current US/NANP assigned & in-service 3-digit area codes from config/nanp_area_codes.yaml."""
    global _NANP_CACHE
    if config_path is None and _NANP_CACHE is not None:
        return _NANP_CACHE
    target = config_path or (CONFIG_DIR / "nanp_area_codes.yaml")
    if not target.exists():
        return set()
    with target.open("r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    codes = {
        str(c).strip()
        for key in ("us_geographic_area_codes", "nanp_toll_free_area_codes")
        for c in (data.get(key) or [])
        if str(c).strip()
    }
    if config_path is None:
        _NANP_CACHE = codes
    return codes


def validate_nanp_phone(
    raw_phone: str,
    assigned_npas: set[str] | None = None,
) -> tuple[bool, str, str]:
    """Normalize a US phone to 10 digits and reject invalid/unassigned NANP patterns."""
    raw = (raw_phone or "").strip()
    if not raw:
        return False, "", ""
    digits = re.sub(r"\D", "", raw)
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    if len(digits) != 10:
        return False, "", "invalid_nanp"
    npa, nxx = digits[:3], digits[3:6]
    if npa[0] in ("0", "1") or nxx[0] in ("0", "1"):
        return False, "", "invalid_nanp"
    if npa[1:] == "11" or nxx[1:] == "11":
        return False, "", "invalid_nanp"
    if npa in ("555", "666", "999") or len(set(digits)) == 1:
        return False, "", "invalid_nanp"
    npa_pool = assigned_npas if assigned_npas is not None else load_nanp_area_codes()
    if npa_pool and npa not in npa_pool:
        return False, "", "invalid_nanp"
    return True, digits, ""


def is_person_name_actor(org: str) -> bool:
    """Reject rows where organisation looks like a 2-token personal name rather than a business/clinic entity."""
    s = (org or "").strip()
    if not s or "&" in s or "'" in s or "\u2019" in s or re.search(r"\d", s):
        return False
    # Trailing punctuation like "Addison Kenway." or hyphenated company names aren't bare person actors
    if s.endswith(".") or "-" in s:
        return False
    raw_toks = [t for t in s.split() if t.strip()]
    if len(raw_toks) != 2:
        return False
    # Two-letter ALLCAPS initials (JD, OK, AI, HR, RCM, MSO) or mixed-caps brand prefixes (UTHealth) -> corporate
    if any(len(t) >= 2 and t.isupper() and sum(1 for r in raw_toks if r.isupper()) != 2 for t in raw_toks):
        return False
    if any(sum(1 for c in t if c.isupper()) >= 2 for t in raw_toks if not t.isupper()):
        return False
    clean_toks = [re.sub(r"[^a-zA-Z]", "", t).lower() for t in raw_toks]
    if any(not ct or len(ct) < 2 or not ct.isalpha() for ct in clean_toks):
        return False
    if any(ct in BUSINESS_ORG_WORDS for ct in clean_toks):
        return False
    if any(ct.endswith(_CORP_TOKEN_SUFFIXES) for ct in clean_toks):
        return False
    return True


BILLING_TITLE_RE = re.compile(
    r"(bill|cod|r\.?c\.?m\.?|revenue\s*cycle|denial|prior\s*auth|authorization|"
    r"precertification|pre-certification|(?<!laboratory\s)(?<!specimen\s)(?<!blood\s)(?<!urine\s)collections?|"
    r"collector|accounts\s*receivable|\ba/?r\b|patient\s*account|charge\s*entry|payment\s*post|"
    r"credential|reimburs|claims|insurance\s*verif|financial\s*counselor)",
    re.I,
)

BILLING_DUTY_DESC_RE = re.compile(
    r"\b(medical\s+billing|billing\s+(?:and|duties|process\w*|support|specialist|coord\w*|team|task\w*|question\w*)|"
    r"patient\s+billing|claim\s+billing|timely\s+billing|rcm/billing|r\.?c\.?m\.?|revenue\s*cycle|"
    r"medical\s+cod(?:er|ing)|cpt\s+cod\w*|icd-?10|denial\w*|prior\s*auth\w*|pre-?authoriz\w*|"
    r"obtain\s+(?:referrals\s+and\s+)?prior\s*auth\w*|pre-?certification\w*|accounts\s*receivable|\ba/?r\b|"
    r"payment\s*post\w*|post\s+payments|charge\s*entry|claims?\s*(?:process\w*|follow-?up|submission|denial\w*)|"
    r"(?:patient|insurance|billing\s+and)\s+collections?|collections?\s+process\w*|collector\w*|"
    r"reimburs\w*|insurance\s*(?:verif\w*|eligibilit\w*|billing|follow-?up|claims?|calls?)|"
    r"verify\s+insurance(?:\s+(?:coverage|eligibility|benefits))?|benefit\s+verification)\b",
    re.I,
)


def is_billing_signal_title(job_title: str) -> bool:
    """Return True if a job title clearly reflects billing, coding, AR, denial, or prior-auth work."""
    title = (job_title or "").strip()
    if not title:
        return False
    if re.search(r"\b(laboratory|specimen|blood|urine)\s+collection", title, re.I):
        return False
    return bool(BILLING_TITLE_RE.search(title))


def has_billing_signal_duty(job_title: str, description_text: str = "") -> bool:
    """True when title OR job description/quote reflects actual billing/coding/AR/prior-auth/collections duties."""
    if is_billing_signal_title(job_title):
        return True
    txt = (description_text or "").strip()
    if not txt:
        return False
    # Ignore casual logistics phrases like "collaboration with clinical and billing teams" unless true duties exist
    cleaned = re.sub(r"in\s+collaboration\s+with\s+(?:clinical\s+and\s+)?billing\s+teams?", "", txt, flags=re.I)
    return bool(BILLING_DUTY_DESC_RE.search(cleaned))


SIGNAL_STRENGTH_STRONG_RE = re.compile(
    r"(bill|coder|coding|r\.?c\.?m\.?|revenue\s*cycle|accounts\s*receivable|\ba/?r\b|"
    r"denial|(?<!laboratory\s)(?<!specimen\s)(?<!blood\s)(?<!urine\s)collections?|"
    r"prior\s*auth|authorization|insurance\s*verification|payment\s*posting)",
    re.I,
)


def compute_signal_strength(job_title: str) -> str:
    """Classify signal_strength: 'strong' when job title includes billing/coding/AR/denial/auth/posting terms, else 'weak'."""
    title = (job_title or "").strip()
    if not title:
        return "weak"
    if re.search(r"\b(laboratory|specimen|blood|urine)\s+collection", title, re.I):
        return "weak"
    return "strong" if SIGNAL_STRENGTH_STRONG_RE.search(title) else "weak"
