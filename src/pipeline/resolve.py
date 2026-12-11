"""Stage 3: CMS NPPES NPI-2 Practice Resolver, Strict Website Matcher & Post-Resolve Size Filter."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup
from rapidfuzz import fuzz

from src.common import (
    DATA_DIR,
    LEADS_FIELDS,
    RATE_LIMITER,
    SIGNALS_REJECTED_FIELDS,
    append_run_log,
    load_env,
    load_search_terms,
    log_error,
    normalize_employer,
    read_csv_rows,
    upsert_csv_rows,
    utc_now_iso,
    validate_nanp_phone,
    write_csv_rows,
)

NPI_API_URL = "https://npiregistry.cms.hhs.gov/api/"

US_STATE_TO_ABBR = {
    "alabama": "AL", "alaska": "AK", "arizona": "AZ", "arkansas": "AR", "california": "CA",
    "colorado": "CO", "connecticut": "CT", "delaware": "DE", "district of columbia": "DC",
    "florida": "FL", "georgia": "GA", "hawaii": "HI", "idaho": "ID", "illinois": "IL",
    "indiana": "IN", "iowa": "IA", "kansas": "KS", "kentucky": "KY", "louisiana": "LA",
    "maine": "ME", "maryland": "MD", "massachusetts": "MA", "michigan": "MI", "minnesota": "MN",
    "mississippi": "MS", "missouri": "MO", "montana": "MT", "nebraska": "NE", "nevada": "NV",
    "new hampshire": "NH", "new jersey": "NJ", "new mexico": "NM", "new york": "NY",
    "north carolina": "NC", "north dakota": "ND", "ohio": "OH", "oklahoma": "OK", "oregon": "OR",
    "pennsylvania": "PA", "rhode island": "RI", "south carolina": "SC", "south dakota": "SD",
    "tennessee": "TN", "texas": "TX", "utah": "UT", "vermont": "VT", "virginia": "VA",
    "washington": "WA", "west virginia": "WV", "wisconsin": "WI", "wyoming": "WY",
}
ABBR_TO_US_STATE = {v: k for k, v in US_STATE_TO_ABBR.items()}

# Rule 3 exact ATS, payroll, job-board & directory domain denylist
SITE_DENYLIST_DOMAINS = (
    "adp.com", "workday.com", "myworkdayjobs.com", "paycom.com", "paylocity.com",
    "ultipro.com", "icims.com", "greenhouse.io", "lever.co", "bamboohr.com",
    "indeed.com", "adzuna.com", "google.com", "glassdoor.com", "ziprecruiter.com",
    "linkedin.com", "reddit.com", "simplyhired.com", "snagajob.com", "talent.com",
    "healthgrades.com", "zocdoc.com", "vitals.com", "webmd.com", "doximity.com",
    "yelp.com", "facebook.com", "instagram.com", "x.com", "twitter.com", "wikipedia.org",
    "npidb.org", "npino.com", "nppes.cms.hhs.gov", "hipaaspace.com", "mapquest.com",
    "yellowpages.com", "bbb.org", "opencorporates.com", "chamberofcommerce.com",
    "manta.com", "birdeye.com", "carecredit.com", "medicare.gov", "wellness.com",
    "sharecare.com", "usnews.com",
)

STOP_TOKENS = {
    "the", "and", "for", "with", "from", "our", "llc", "inc", "pllc", "plc",
    "pc", "pa", "corp", "ltd", "llp", "co", "of", "at", "in",
}
CHARITY_MARKERS = ("501(c)(3)", "501c3", "donate now", "donation", "nonprofit", "non-profit", "charity", "foundation")


def to_state_abbr(state: str) -> str:
    s = (state or "").strip()
    if len(s) == 2 and s.isalpha():
        return s.upper()
    return US_STATE_TO_ABBR.get(s.lower(), "")


def _is_denylisted_host(host: str) -> bool:
    h = (host or "").lower().split(":", 1)[0]
    return any(h == d or h.endswith("." + d) for d in SITE_DENYLIST_DOMAINS)


def _significant_org_tokens(organisation: str) -> list[str]:
    norm = normalize_employer(organisation)
    return [t for t in norm.split() if len(t) >= 3 and t not in STOP_TOKENS]


def evaluate_website_candidate(
    url: str,
    organisation: str,
    city: str = "",
    state: str = "",
    html_text: str | None = None,
    session: requests.Session | None = None,
) -> tuple[bool, str]:
    """Rule 3 strict website check.

    Accept ONLY if:
    - Not in denylist
    - Not a charity/.org unless practice itself indicates .org / matches practice tokens without charity cues
    - At least 2 significant tokens of practice name appear in page title, H1, or domain
    - City or state appears on the page
    """
    if not url or not re.match(r"^https?://", url, re.I):
        return False, "invalid_scheme"

    parsed = urlparse(url)
    host = parsed.netloc.lower().split(":", 1)[0]
    if _is_denylisted_host(host):
        return False, f"denylisted_domain:{host}"

    sig_tokens = _significant_org_tokens(organisation)
    if len(sig_tokens) < 2:
        return False, "fewer_than_2_significant_org_tokens"

    raw_html = html_text
    if raw_html is None:
        http = session or requests.Session()
        RATE_LIMITER.wait_for_url(url)
        try:
            resp = http.get(
                url,
                timeout=10,
                headers={"User-Agent": "DenialsDoctorPhase0/0.2 (+https://denialsdoctor.com)"},
            )
            if resp.status_code != 200:
                return False, f"http_{resp.status_code}"
            raw_html = resp.text
        except requests.RequestException as exc:
            return False, f"request_error:{exc}"

    soup = BeautifulSoup(raw_html, "html.parser")
    title_txt = (soup.title.string if soup.title and soup.title.string else "") or ""
    h1_txt = " ".join(h.get_text(" ", strip=True) for h in soup.find_all("h1"))
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    body_txt = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))
    body_low = body_txt.lower()
    header_domain_pool = f"{host} {title_txt} {h1_txt}".lower()

    # Reject .org charity/foundation sites unless practice itself implies charity/.org
    if host.endswith(".org"):
        org_low = (organisation or "").lower()
        practice_has_org_cue = any(w in org_low for w in (".org", "foundation", "charity", "community", "health center", "institute"))
        if any(cm in body_low for cm in CHARITY_MARKERS) and not practice_has_org_cue:
            return False, f"charity_org_mismatch:{host}"
        if not practice_has_org_cue and sum(1 for t in sig_tokens if t in host) == 0:
            return False, f"org_domain_unconfirmed:{host}"

    # Require >= 2 significant practice tokens in title, H1, or domain
    token_hits = sum(1 for t in sig_tokens if t in header_domain_pool)
    if token_hits < 2:
        return False, f"title_h1_domain_hits={token_hits}<2"

    # Require city or state on the page
    st_abbr = to_state_abbr(state)
    st_full = ABBR_TO_US_STATE.get(st_abbr, "") if st_abbr else (state or "").strip().lower()
    loc_markers: list[str] = []
    if city and len(city.strip()) >= 3:
        loc_markers.append(city.strip().lower())
    if st_full and len(st_full) >= 4:
        loc_markers.append(st_full)
    if st_abbr:
        loc_markers.append(st_abbr.lower())

    if loc_markers:
        loc_found = False
        for lm in loc_markers:
            if len(lm) == 2:
                if re.search(rf"(?:,|\s){re.escape(lm)}\b", body_low):
                    loc_found = True
                    break
            elif lm in body_low:
                loc_found = True
                break
        if not loc_found:
            return False, f"location_missing_on_page({city},{state})"

    return True, "matched"


def verify_official_website(
    url: str,
    organisation: str,
    city: str = "",
    state: str = "",
    session: requests.Session | None = None,
) -> bool:
    ok, _ = evaluate_website_candidate(url, organisation, city=city, state=state, session=session)
    return ok


def normalize_org_for_npi(org: str) -> str:
    """Normalize organization names for NPPES matching (strip apostrophes, spaced/dotted suffixes, OB/GYN slash)."""
    s = (org or "").replace("\u2019", "'").replace("'s", "s").replace("'", "")
    # Rule 2e: Collapse spaced/dotted legal suffixes (P C, S C, P A, L L C, P L L C, L L P) BEFORE splitting
    s = re.sub(r"\bP\.?\s*L\.?\s*L\.?\s*C\.?\b", "pllc", s, flags=re.I)
    s = re.sub(r"\bL\.?\s*L\.?\s*C\.?\b", "llc", s, flags=re.I)
    s = re.sub(r"\bL\.?\s*L\.?\s*P\.?\b", "llp", s, flags=re.I)
    s = re.sub(r"\bP\.?\s*C\.?\b", "pc", s, flags=re.I)
    s = re.sub(r"(?:,\s*|\s+)S\.?\s*C\.?\b", " sc", s, flags=re.I)
    s = re.sub(r"(?:,\s*|\s+)P\.?\s*A\.?\b", " pa", s, flags=re.I)
    s = re.sub(r"\b([A-Za-z])\.([A-Za-z])\.(?:([A-Za-z])\.)?", lambda m: "".join(g for g in m.groups() if g), s)
    s = re.sub(r"\bob[\s/-]*gyn\b", "obgyn", s, flags=re.I)
    s = re.sub(r"[^a-zA-Z0-9\s]", " ", s.lower())
    suffixes = {
        "llc", "inc", "pllc", "pc", "pa", "sc", "plc",
        "corp", "corporation", "ltd", "llp", "co", "md", "do", "dds", "dmd",
    }
    parts = [p for p in s.split() if p not in suffixes]
    return " ".join(parts)


def _split_org_slash_variants(organisation: str) -> list[str]:
    """Split A / B clinic names cleanly without breaking OB/GYN into 'OB' + 'GYN'."""
    safe = re.sub(r"\bob\s*/\s*gyn\b", "OBGYN", organisation or "", flags=re.I)
    variants = [v.strip() for v in re.split(r"\s*/\s*", safe) if len(v.strip()) >= 3]
    return variants or [organisation]


def query_npi_registry(
    organisation: str,
    state: str = "",
    city: str = "",
    session: requests.Session | None = None,
) -> tuple[list[dict[str, Any]], str]:
    """Query live NPPES v2.1 API for NPI-2 organizational providers."""
    if not organisation:
        return [], "empty_organisation"
    abbr = to_state_abbr(state)
    http = session or requests.Session()
    org_variants = _split_org_slash_variants(organisation)

    collected: dict[str, dict[str, Any]] = {}
    last_err = ""

    def _run_query(params: dict[str, Any]) -> list[dict[str, Any]]:
        nonlocal last_err
        RATE_LIMITER.wait_for_url(NPI_API_URL)
        try:
            resp = http.get(NPI_API_URL, params=params, timeout=25)
        except requests.RequestException as exc:
            last_err = f"npi_request_error:{exc}"
            return []
        if resp.status_code != 200:
            last_err = f"npi_http_{resp.status_code}"
            return []
        try:
            return (resp.json() or {}).get("results") or []
        except ValueError as exc:
            last_err = f"npi_json_error:{exc}"
            return []

    for variant in org_variants[:2]:
        base_params: dict[str, Any] = {
            "version": "2.1",
            "enumeration_type": "NPI-2",
            "organization_name": variant,
            "limit": 50,
        }
        if abbr:
            base_params["state"] = abbr
        res = _run_query(base_params)
        for item in res:
            collected[str(item.get("number") or "")] = item
        if res:
            continue

        norm_toks = normalize_org_for_npi(variant).split()
        fallback_queries: list[dict[str, Any]] = []
        if len(norm_toks) >= 2:
            q2 = {"version": "2.1", "enumeration_type": "NPI-2", "organization_name": " ".join(norm_toks[:2]) + "*", "limit": 200}
            if abbr:
                q2["state"] = abbr
            fallback_queries.append(q2)
        if city and norm_toks and len(norm_toks[0]) >= 3:
            qc = {"version": "2.1", "enumeration_type": "NPI-2", "organization_name": f"{norm_toks[0]}*", "city": city, "limit": 200}
            if abbr:
                qc["state"] = abbr
            fallback_queries.append(qc)
        if norm_toks and len(norm_toks[0]) >= 3:
            qs = {"version": "2.1", "enumeration_type": "NPI-2", "organization_name": f"{norm_toks[0]}*", "limit": 200}
            if abbr:
                qs["state"] = abbr
            fallback_queries.append(qs)

        for qp in fallback_queries:
            res2 = _run_query(qp)
            for item in res2:
                collected[str(item.get("number") or "")] = item
            if len(collected) >= 15 and qp.get("city"):
                break
            if len(res2) > 0 and qp.get("organization_name", "").count(" ") >= 1:
                break

    if not collected and last_err:
        return [], last_err
    return list(collected.values()), ""


def pick_best_npi_match(
    organisation: str,
    city: str,
    results: list[dict[str, Any]],
) -> tuple[dict[str, Any] | None, float]:
    """Select best NPI-2 match requiring normalized name similarity >= 85 and preferring matching city."""
    org_variants = _split_org_slash_variants(organisation)
    target_norms = [normalize_org_for_npi(v) for v in org_variants if normalize_org_for_npi(v)]
    if not target_norms:
        target_norms = [normalize_employer(organisation)]
    city_low = (city or "").strip().lower()
    best_item = None
    best_rank = -1.0
    best_name_score = 0.0

    for item in results:
        basic = item.get("basic") or {}
        cand_name = basic.get("organization_name") or ""
        other_names = [o.get("organization_name") or "" for o in (item.get("other_names") or [])]
        scores = [
            fuzz.token_sort_ratio(tn, normalize_org_for_npi(n))
            for tn in target_norms
            for n in [cand_name, *other_names]
            if n
        ]
        name_score = max(scores) if scores else 0.0
        if name_score < 85.0:
            continue

        addresses = item.get("addresses") or []
        city_bonus = 0.0
        for addr in addresses:
            if city_low and (addr.get("city") or "").strip().lower() == city_low:
                city_bonus = 10.0
                break
        rank = name_score + city_bonus
        if rank > best_rank:
            best_rank = rank
            best_name_score = name_score
            best_item = item

    return best_item, best_name_score


def _domain_slug_candidates(organisation: str) -> list[str]:
    """Build deterministic official domain guesses vetted afterward by evaluate_website_candidate."""
    cleaned = normalize_org_for_npi(organisation)
    toks = [t for t in cleaned.split() if t]
    if len(toks) < 2:
        return []
    joined = "".join(toks)
    no_the = "".join(t for t in toks if t != "the")
    core_drop = {"the", "clinic", "center", "centers", "associates", "group", "partners", "specialists", "consultants", "services", "institute"}
    core = [t for t in toks if t not in core_drop]
    bases: list[str] = []
    for cand in (joined, no_the, "".join(core)):
        if cand and len(cand) >= 6 and cand not in bases:
            bases.append(cand)
    urls: list[str] = []
    for b in bases[:3]:
        urls.append(f"https://www.{b}.com/")
        if len(urls) < 5:
            urls.append(f"https://{b}.org/")
    return urls[:4]


def default_website_finder(
    organisation: str,
    city: str = "",
    state: str = "",
    signal_url: str = "",
    session: requests.Session | None = None,
    rejected_log: list[dict[str, str]] | None = None,
) -> tuple[str, str]:
    """Find and strictly verify official practice website without ATS/directory false positives."""
    http = session or requests.Session()

    # 1. Check signal URL direct domain
    if signal_url:
        parsed = urlparse(signal_url)
        host = parsed.netloc.lower()
        if host and not _is_denylisted_host(host):
            candidate = f"{parsed.scheme}://{parsed.netloc}/"
            ok, reason = evaluate_website_candidate(candidate, organisation, city=city, state=state, session=http)
            if ok:
                return candidate, "signal_domain"
            if rejected_log is not None:
                rejected_log.append({"organisation": organisation, "url": candidate, "reason": reason})

    # 2. Optional web search behind SEARCH_PROVIDER (none / jina / brave / serper; default jina if key set and provider != none)
    search_provider = (os.getenv("SEARCH_PROVIDER") or ("jina" if (os.getenv("JINA_API_KEY") or "").strip() else "none")).strip().lower()
    if organisation and search_provider == "jina":
        jina_key = (os.getenv("JINA_API_KEY") or "").strip()
        if jina_key:
            q = f"{organisation} {city} {state} official website".strip()
            search_url = f"https://s.jina.ai/{requests.utils.quote(q)}"
            RATE_LIMITER.wait_for_url(search_url)
            try:
                resp = http.get(
                    search_url,
                    headers={"Authorization": f"Bearer {jina_key}", "Accept": "application/json"},
                    timeout=20,
                )
                if resp.status_code == 200:
                    jdata = (resp.json() or {}).get("data") or []
                    for item in jdata[:4]:
                        cand = (item.get("url") or "").strip()
                        if not cand:
                            continue
                        parsed = urlparse(cand)
                        root = f"{parsed.scheme}://{parsed.netloc}/"
                        ok, reason = evaluate_website_candidate(root, organisation, city=city, state=state, session=http)
                        if ok:
                            return root, "jina_search"
                        if rejected_log is not None:
                            rejected_log.append({"organisation": organisation, "url": root, "reason": reason})
            except Exception:
                pass
    elif organisation and search_provider == "brave":
        brave_key = (os.getenv("BRAVE_SEARCH_API_KEY") or "").strip()
        if brave_key:
            q = f"{organisation} {city} {state} official website".strip()
            search_url = "https://api.search.brave.com/res/v1/web/search"
            RATE_LIMITER.wait_for_url(search_url)
            try:
                resp = http.get(
                    search_url,
                    params={"q": q, "count": 5},
                    headers={"X-Subscription-Token": brave_key, "Accept": "application/json"},
                    timeout=15,
                )
                if resp.status_code == 200:
                    results = ((resp.json() or {}).get("web") or {}).get("results") or []
                    for item in results[:5]:
                        cand = (item.get("url") or "").strip()
                        if not cand:
                            continue
                        parsed = urlparse(cand)
                        root = f"{parsed.scheme}://{parsed.netloc}/"
                        ok, reason = evaluate_website_candidate(root, organisation, city=city, state=state, session=http)
                        if ok:
                            return root, "brave_search"
                        if rejected_log is not None:
                            rejected_log.append({"organisation": organisation, "url": root, "reason": reason})
            except Exception:
                pass
    elif organisation and search_provider == "serper":
        serper_key = (os.getenv("SERPER_API_KEY") or "").strip()
        if serper_key:
            q = f"{organisation} {city} {state} official website".strip()
            search_url = "https://google.serper.dev/search"
            RATE_LIMITER.wait_for_url(search_url)
            try:
                resp = http.post(
                    search_url,
                    json={"q": q, "num": 5},
                    headers={"X-API-KEY": serper_key, "Content-Type": "application/json"},
                    timeout=15,
                )
                if resp.status_code == 200:
                    for item in (resp.json() or {}).get("organic", [])[:5]:
                        cand = (item.get("link") or "").strip()
                        if not cand:
                            continue
                        parsed = urlparse(cand)
                        root = f"{parsed.scheme}://{parsed.netloc}/"
                        ok, reason = evaluate_website_candidate(root, organisation, city=city, state=state, session=http)
                        if ok:
                            return root, "serper_search"
                        if rejected_log is not None:
                            rejected_log.append({"organisation": organisation, "url": root, "reason": reason})
            except Exception:
                pass

    # 3. Deterministic domain-slug fallback strictly gated by evaluate_website_candidate
    for cand in _domain_slug_candidates(organisation):
        ok, _reason = evaluate_website_candidate(cand, organisation, city=city, state=state, session=http)
        if ok:
            return cand, "slug_verified"

    return "", "no_confident_site"


_ASC_PHRASES = (
    "surgery centers",
    "surgical centers",
    "ambulatory surgery",
)
_PRIMARY_SITE_ENTERPRISE_PHRASES = (
    "holdings",
    "nationwide",
    "multi-state",
    "employer health",
    "onsite clinics",
)


MSO_LINK_DOMAINS: dict[str, str] = {
    "priviahealth.com": "privia",
    "unifiedwomenshealthcare.com": "unified women's healthcare",
    "axiawh.com": "axia women's health",
    "womenscareusa.com": "women's care",
    "usap.com": "us anesthesia partners",
    "treatingpain.com": "national spine & pain centers",
}


def extract_mso_platforms_from_text(
    text: str,
    cfg: dict[str, Any] | None = None,
    *,
    footer_text: str = "",
    about_text: str = "",
    link_hosts: list[str] | None = None,
    practice_org: str = "",
) -> list[str]:
    """Detect MSO / management-platform affiliation from footer, about pages, links, or text."""
    cfg = cfg or load_search_terms()
    platforms = [str(p).strip().lower() for p in cfg.get("mso_platforms", []) if str(p).strip()]
    if not platforms:
        platforms = [
            "privia",
            "unified women's healthcare",
            "unified womens healthcare",
            "axia women's health",
            "axia womens health",
            "women's care",
            "womens care",
            "us anesthesia partners",
            "u.s. anesthesia partners",
            "national spine & pain centers",
            "national spine and pain centers",
        ]

    hits: list[str] = []
    hosts_low = " ".join((h or "").lower() for h in (link_hosts or []))
    for dom, label in MSO_LINK_DOMAINS.items():
        if dom in hosts_low:
            tok = f"mso_platform:{label}"
            if tok not in hits:
                hits.append(tok)

    pool = " ".join(x for x in (footer_text, about_text, text) if x).lower().replace("\u2019", "'")
    footer_low = (footer_text or "").lower().replace("\u2019", "'")
    about_low = (about_text or "").lower().replace("\u2019", "'")
    org_low = (practice_org or "").lower().replace("\u2019", "'").strip()

    for plat in platforms:
        pl = plat.replace("\u2019", "'")
        if pl in ("women's care", "womens care"):
            # Require explicit MSO brand/ownership attribution so generic clinical service lists ("Women's Care Imaging") never false-trigger
            wc_mso_re = re.compile(
                r"(?:part of|member of|powered by|affiliated with|managed by)\s+women'?s\s+care\b|"
                r"\bwomen'?s\s+care\s+(?:enterprises|florida|management|usa|health\s*group)\b|"
                r"(?:©|copyright)\s*(?:\d{4}\s*)?women'?s\s+care\b",
                re.I,
            )
            if not wc_mso_re.search(footer_low + " " + about_low):
                continue
            tok = "mso_platform:women's care"
        elif pl == "privia":
            if not re.search(r"\bprivia(?:\s+health|\s+medical)?\b", pool):
                continue
            tok = "mso_platform:privia"
        else:
            if not re.search(rf"\b{re.escape(pl)}\b", pool):
                continue
            tok = f"mso_platform:{pl}"
        if tok not in hits:
            hits.append(tok)
    return hits


_PROVIDER_PREFIX_RE = (
    r"(?:"
    r"(?:^|[.!?]\s+|\n\s*)"
    r"|"
    r"\b(?:over|more\s+than|at\s+least|nearly|almost|about|around|up\s+to|our|with|featuring|home\s+to|network\s+of|group\s+of|team\s+of|staff\s+of|employing|has|have|including)[ \t]+"
    r")"
)
_STREET_AFTER_PROV_RE = re.compile(
    r"^[ \t]+(?:way|st|street|ave|avenue|rd|road|blvd|boulevard|dr|drive|ln|lane|ct|court|pkwy|parkway|pl|place|cir|circle|suite|ste)\b",
    re.I,
)
_PROVIDER_COUNT_RE = re.compile(
    _PROVIDER_PREFIX_RE
    + r"(?<![\d()\-+/])([1-9]\d{0,2})(?!\d)[ \t]+(?:physicians|providers|doctors|clinicians)\b",
    re.I,
)
SITE_PROFILE_CACHE_FILENAME = "site_specialty_cache.json"


def find_provider_count_mentions(text: str) -> list[int]:
    """Return valid 1-999 provider-count mentions, excluding phones, zips, years, and street addresses."""
    raw = text or ""
    if not raw.strip():
        return []
    counts: list[int] = []
    for m in _PROVIDER_COUNT_RE.finditer(raw):
        tail = raw[m.end():m.end() + 24]
        if _STREET_AFTER_PROV_RE.match(tail):
            continue
        val = int(m.group(1))
        if 1 <= val <= 999:
            counts.append(val)
    return counts


def load_site_profile_cache(data_dir: Path | None = None) -> dict[str, dict[str, Any]]:
    """Load cached website titles, H1 headings, and service snippets for specialty confirmation."""
    path = (data_dir or DATA_DIR) / SITE_PROFILE_CACHE_FILENAME
    if not path.exists():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        return payload if isinstance(payload, dict) else {}
    except Exception:
        return {}


def save_site_profile_cache(cache: dict[str, dict[str, Any]], data_dir: Path | None = None) -> None:
    """Persist cached website specialty profiles cleanly."""
    path = (data_dir or DATA_DIR) / SITE_PROFILE_CACHE_FILENAME
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cache, indent=2, ensure_ascii=False), encoding="utf-8")


def extract_enterprise_markers_from_text(text: str) -> list[str]:
    """Extract Rule 2b enterprise markers (>15 locations, >50 providers, primary phrases, secondary ASC)."""
    raw = text or ""
    low = raw.lower()
    if not low:
        return []
    hits: list[str] = []
    if any(p in low for p in _ASC_PHRASES):
        hits.append("ambulatory_surgery")
    for phrase in _PRIMARY_SITE_ENTERPRISE_PHRASES:
        if phrase in low:
            hits.append(phrase)
    if re.search(
        r"(?:operated by|backed by|affiliated with|powered by|owned by|network of|management|surgical|healthcare|medical)\s+[a-z0-9\s,&-]{0,30}\bpartners\b",
        low,
    ):
        hits.append("operator_partners")
    m_st = re.search(r"\bacross\s+(\d+)\s+states\b", low)
    if m_st and int(m_st.group(1)) > 1:
        hits.append(f"across_{m_st.group(1)}_states")
    for m_loc in re.finditer(r"\b(\d+)\s+locations\b", low):
        if int(m_loc.group(1)) > 15:
            hits.append(f"{m_loc.group(1)}_locations")
            break
    for cnt in find_provider_count_mentions(raw):
        if cnt > 50:
            hits.append(f"{cnt}_providers")
            break
    return hits


def extract_site_profile(
    url: str,
    session: requests.Session | None = None,
    cfg: dict[str, Any] | None = None,
    practice_org: str = "",
) -> dict[str, Any]:
    """Fetch homepage, /about, /about-us (plus discovered /services page) and extract markers + specialty metadata."""
    if not url:
        return {"url": "", "host": "", "title": "", "h1": "", "services_text": "", "markers": []}
    http = session or requests.Session()
    titles: list[str] = []
    h1s: list[str] = []
    service_chunks: list[str] = []
    texts: list[str] = []
    footer_texts: list[str] = []
    about_texts: list[str] = []
    link_hosts: list[str] = []
    extra_service_paths: list[str] = []

    def _visit(target: str, *, is_home: bool = False, is_about: bool = False, is_services: bool = False) -> None:
        RATE_LIMITER.wait_for_url(target)
        try:
            resp = http.get(
                target,
                timeout=8,
                headers={"User-Agent": "DenialsDoctorPhase0/0.2 (+https://denialsdoctor.com)"},
            )
        except requests.RequestException:
            return
        if resp.status_code != 200 or "<html" not in resp.text[:1500].lower():
            return
        soup = BeautifulSoup(resp.text, "html.parser")
        title = soup.title.get_text(" ", strip=True) if soup.title else ""
        if title and title not in titles:
            titles.append(title)
        h1 = " ".join(x.get_text(" ", strip=True) for x in soup.find_all("h1"))
        if h1 and h1 not in h1s:
            h1s.append(h1)
        h2_nav = " ".join(x.get_text(" ", strip=True) for x in soup.find_all(["h2", "h3"])[:12])
        footer = " ".join(x.get_text(" ", strip=True) for x in soup.find_all("footer"))
        for el in soup.find_all(["div", "section", "p"], class_=re.compile(r"footer|copyright|bottom", re.I)):
            footer += " " + el.get_text(" ", strip=True)
        base_host = urlparse(url).netloc.lower()
        for a in soup.find_all("a", href=True):
            href = (a.get("href") or "").strip()
            a_txt = a.get_text(" ", strip=True).lower()
            if href.startswith("http"):
                h = urlparse(href).netloc.lower()
                link_hosts.append(h)
                if is_home and h == base_host and any(k in href.lower() or k in a_txt for k in ("service", "specialt", "what-we-treat")):
                    extra_service_paths.append(href)
            elif is_home and href.startswith("/") and any(k in href.lower() or k in a_txt for k in ("service", "specialt", "what-we-treat")):
                extra_service_paths.append(urljoin(url, href))
        body = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))
        chunk = f"{title} {h1} {footer} {body[:3500]}"
        texts.append(chunk)
        if is_home or is_services:
            service_chunks.append(f"{h2_nav} {body[:2200]}".strip())
        if footer:
            footer_texts.append(footer)
        if is_about:
            about_texts.append(body[:6000])
        elif is_home and len(body) > 400:
            footer_texts.append(body[-1000:])

    _visit(url.rstrip("/"), is_home=True)
    for suffix in ("/about", "/about-us"):
        _visit(url.rstrip("/") + suffix, is_about=True)
    if extra_service_paths:
        svc_url = extra_service_paths[0]
        if svc_url.rstrip("/") != url.rstrip("/"):
            _visit(svc_url, is_services=True)

    combined = " ".join(texts)
    ent_hits = extract_enterprise_markers_from_text(combined)
    mso_hits = extract_mso_platforms_from_text(
        combined,
        cfg=cfg,
        footer_text=" ".join(footer_texts),
        about_text=" ".join(about_texts),
        link_hosts=link_hosts,
        practice_org=practice_org,
    )
    out: list[str] = []
    for h in ent_hits + mso_hits:
        if h not in out:
            out.append(h)
    return {
        "url": url,
        "host": urlparse(url).netloc.lower().split(":", 1)[0],
        "title": " | ".join(titles)[:500],
        "h1": " | ".join(h1s)[:500],
        "services_text": " ".join(service_chunks)[:3500],
        "markers": out,
        "fetched_at": utc_now_iso(),
    }


def fetch_site_enterprise_markers(
    url: str,
    session: requests.Session | None = None,
    cfg: dict[str, Any] | None = None,
    practice_org: str = "",
) -> list[str]:
    """Fetch homepage + /about + /about-us and extract enterprise markers + MSO platform affiliations."""
    if not url:
        return []
    return list(extract_site_profile(url, session=session, cfg=cfg, practice_org=practice_org).get("markers") or [])


def _filter_active_enterprise_markers(raw_markers: str) -> list[str]:
    """Re-evaluate cached marker tokens under Rule 2b (>15 locations, >50 providers <=999, ASC only with another marker)."""
    tokens = [t.strip().lower() for t in (raw_markers or "").split(";") if t.strip()]
    primary: list[str] = []
    has_asc = False
    for tok in tokens:
        if tok.startswith("mso_platform:"):
            continue
        if tok in ("surgery centers", "surgical centers", "ambulatory surgery", "ambulatory_surgery"):
            has_asc = True
            continue
        if tok in ("jd_multisite", "jd_multi-site", "jd_regional", "jd_corporate office"):
            continue
        m_loc = re.match(r"^(\d+)_locations$", tok)
        if m_loc:
            if int(m_loc.group(1)) > 15:
                primary.append(tok)
            continue
        m_prov = re.match(r"^(\d+)_providers$", tok)
        if m_prov:
            if 50 < int(m_prov.group(1)) <= 999:
                primary.append(tok)
            continue
        m_npi = re.match(r"^npi_locations=(\d+)", tok)
        if m_npi:
            if int(m_npi.group(1)) > 15:
                primary.append(tok)
            continue
        primary.append(tok)
    if primary and has_asc:
        return primary + ["ambulatory_surgery"]
    return primary


def evaluate_enterprise_markers(row: dict[str, Any], cfg: dict[str, Any] | None = None) -> tuple[bool, str]:
    """Rule 2b enterprise size check: reject only at >15 locations, >50 linked providers, or co-occurring enterprise markers."""
    # 1. NPI-2 practice location count > 15 (same AO / domain shared records)
    try:
        loc_count = int((row.get("npi_location_count") or "").strip() or 0)
    except ValueError:
        loc_count = 0
    if loc_count > 15:
        return True, f"enterprise_markers:npi_locations={loc_count}>15"

    # 2. Linked provider count > 50 when recorded
    try:
        prov_count = int((row.get("linked_provider_count") or "").strip() or 0)
    except ValueError:
        prov_count = 0
    if prov_count > 50:
        return True, f"enterprise_markers:linked_providers={prov_count}>50"

    # 3. Cached website / extracted enterprise hits re-evaluated under Rule 2b
    active_markers = _filter_active_enterprise_markers(row.get("enterprise_markers") or "")
    if active_markers:
        return True, f"enterprise_markers:{'; '.join(active_markers)}"

    # 4. Job description > 15 locations or 51-999 providers (strict regex)
    desc_raw = row.get("description_excerpt") or ""
    desc = desc_raw.lower()
    m_jd_loc = re.search(r"\bacross\s+(?:our\s+)?(\d+)\s+locations\b", desc)
    if m_jd_loc and int(m_jd_loc.group(1)) > 15:
        return True, f"enterprise_markers:jd_across_{m_jd_loc.group(1)}_locations"
    for cnt in find_provider_count_mentions(desc_raw):
        if cnt > 50:
            return True, f"enterprise_markers:jd_{cnt}_providers"

    return False, ""


def count_cross_state_linked_locations(
    results: list[dict[str, Any]],
    match: dict[str, Any],
) -> tuple[int, list[str], list[str]]:
    """Rule 2b: Aggregate NPI-2 locations/states ONLY across records sharing the same authorized official."""
    mb = match.get("basic") or {}
    ao_target = f"{(mb.get('authorized_official_first_name') or '').strip()} {(mb.get('authorized_official_last_name') or '').strip()}".strip().lower()
    linked = [match]
    if ao_target:
        seen_nums = {str(match.get("number") or "")}
        for item in results:
            num = str(item.get("number") or "")
            if not num or num in seen_nums:
                continue
            ib = item.get("basic") or {}
            ao_cand = f"{(ib.get('authorized_official_first_name') or '').strip()} {(ib.get('authorized_official_last_name') or '').strip()}".strip().lower()
            if ao_cand and ao_cand == ao_target:
                linked.append(item)
                seen_nums.add(num)
    uniq_locs: set[tuple[str, str, str]] = set()
    cities: set[str] = set()
    states: set[str] = set()
    for rec in linked:
        addrs = [a for a in (rec.get("addresses") or []) if (a.get("address_purpose") or "").upper() == "LOCATION"] + list(rec.get("practiceLocations") or [])
        if not addrs:
            addrs = list(rec.get("addresses") or [])
        for a in addrs:
            c = (a.get("city") or "").strip()
            st = (a.get("state") or "").strip().upper()
            a1 = (a.get("address_1") or "").strip().lower()
            uniq_locs.add((a1, c.lower(), st))
            if c:
                cities.add(c)
            if st:
                states.add(st)
    return len(uniq_locs), sorted(cities), sorted(states)


def is_too_large_post_resolve(row: dict[str, Any], cfg: dict[str, Any]) -> tuple[bool, str]:
    """Rule 2 second pass + Decision 1b enterprise size check."""
    is_ent, ent_reason = evaluate_enterprise_markers(row, cfg=cfg)
    if is_ent:
        return True, ent_reason
    pr_cfg = cfg.get("post_resolve_health_systems", {})
    org_markers = [m.lower() for m in pr_cfg.get("org_markers", [])]
    named_systems = [m.lower() for m in pr_cfg.get("named_systems", [])]
    tax_markers = [m.lower() for m in pr_cfg.get("taxonomy_markers", [])]

    tax = (row.get("taxonomy_description") or "").lower()
    for tm in tax_markers:
        if tm in tax:
            return True, f"taxonomy_marker:{tm}"

    site = (row.get("website") or "").strip()
    if site:
        host = urlparse(site).netloc.lower().split(":", 1)[0]
        if host.endswith(".edu"):
            return True, f"edu_domain:{host}"

    org = (row.get("organisation") or "").lower()
    npi_org = (row.get("npi_org_name") or "").lower()
    emails_txt = (row.get("published_emails") or "") + " " + (row.get("email") or "")
    combined_names = f"{org} {npi_org}"
    brand_pool = f"{combined_names} {site.lower()} {emails_txt.lower()}"

    for om in org_markers:
        if om in combined_names:
            return True, f"org_name_marker:{om}"

    if normalize_employer(row.get("organisation", "")) in ("mercy", "baptist") or normalize_employer(row.get("npi_org_name", "")) in ("mercy", "baptist"):
        return True, "named_system:exact_system"

    word_boundary_systems = {"hca", "bjc", "evms", "mayo", "baptist", "parkview"}
    for ns in named_systems:
        if ns in word_boundary_systems:
            if re.search(rf"\b{re.escape(ns)}\b", brand_pool) or (ns == "bjc" and "bjc.org" in emails_txt.lower()):
                return True, f"named_system:{ns}"
        elif ns in brand_pool:
            return True, f"named_system:{ns}"

    return False, ""


def apply_post_resolve_filter(
    data_dir: Path | None = None,
    cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Reject leads failing Rule 2 post-resolve size checks and log too_large_post_resolve."""
    target_dir = data_dir or DATA_DIR
    cfg = cfg or load_search_terms()
    leads = read_csv_rows(target_dir / "leads.csv")

    kept: list[dict[str, Any]] = []
    rejected_rows: list[dict[str, Any]] = []
    examples: list[dict[str, str]] = []

    for row in leads:
        is_large, reason = is_too_large_post_resolve(row, cfg)
        if is_large:
            rejected_rows.append(
                {
                    "signal_id": row.get("signal_id", ""),
                    "source_type": row.get("source_type", ""),
                    "source_external_id": row.get("source_external_id", ""),
                    "source_url": row.get("source_url", ""),
                    "signal_date": row.get("signal_date", ""),
                    "quote": row.get("quote", ""),
                    "organisation": row.get("organisation", ""),
                    "job_title": row.get("job_title", ""),
                    "state": row.get("state", ""),
                    "reject_code": "too_large_post_resolve",
                    "reject_detail": reason,
                    "checked_at": utc_now_iso(),
                }
            )
            if len(examples) < 10:
                examples.append(
                    {
                        "organisation": row.get("organisation", ""),
                        "npi_org_name": row.get("npi_org_name", ""),
                        "website": row.get("website", ""),
                        "reason": reason,
                    }
                )
        else:
            kept.append(row)

    write_csv_rows(target_dir / "leads.csv", LEADS_FIELDS, kept)
    if rejected_rows:
        upsert_csv_rows(target_dir / "signals_rejected.csv", SIGNALS_REJECTED_FIELDS, rejected_rows, "signal_id")

    return {"kept": len(kept), "rejected_post_resolve": len(rejected_rows), "examples": examples}


def resolve_lead_row(
    row: dict[str, Any],
    npi_fetcher: Callable[[str, str], tuple[list[dict[str, Any]], str]] | None = None,
    website_finder: Callable[[str, str, str, str], tuple[str, str]] | None = None,
    recheck_existing_website: bool = False,
    retry_unresolved: bool = False,
    rejected_sites_log: list[dict[str, str]] | None = None,
    cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Resolve one lead to NPI-2 details and verified official website without dropping failures."""
    cfg = cfg or load_search_terms()
    out = dict(row)
    org = (out.get("organisation") or "").strip()
    city = (out.get("city") or "").strip()
    state = (out.get("state") or "").strip()
    signal_url = (out.get("source_url") or "").strip()

    notes: list[str] = []
    if not org:
        out["resolve_note"] = "no_organisation_in_signal"
        return out

    # Only run NPI lookup if not already resolved (or retry requested for missing NPI)
    if not (out.get("npi") or "").strip() and (
        retry_unresolved or "no_npi_match_ge_85" not in (out.get("resolve_note") or "")
    ):
        fetcher = npi_fetcher or (lambda o, s: query_npi_registry(o, s, city=city))
        results, err = fetcher(org, state)
        if err:
            notes.append(err)
            log_error("stage3:resolve", "npi_registry", out.get("signal_id", ""), "npi_error", err)
        else:
            match, score = pick_best_npi_match(org, city, results)
            if match:
                basic = match.get("basic") or {}
                taxonomies = match.get("taxonomies") or []
                primary_tax = next((t for t in taxonomies if t.get("primary")), taxonomies[0] if taxonomies else {})
                addresses = match.get("addresses") or []
                loc_addr = next((a for a in addresses if a.get("address_purpose") == "LOCATION"), addresses[0] if addresses else {})
                ao_first = (basic.get("authorized_official_first_name") or "").strip()
                ao_last = (basic.get("authorized_official_last_name") or "").strip()

                out["npi"] = str(match.get("number") or "")
                out["npi_org_name"] = (basic.get("organization_name") or "").strip()
                out["taxonomy_description"] = (primary_tax.get("desc") or "").strip()
                out["authorized_official_name"] = f"{ao_first} {ao_last}".strip()
                out["authorized_official_title"] = (basic.get("authorized_official_title_or_position") or "").strip()
                raw_npi_phone = (loc_addr.get("telephone_number") or "").strip()
                ok_np, norm_np, np_note = validate_nanp_phone(raw_npi_phone)
                out["npi_phone"] = norm_np if ok_np else ""
                out["npi_city"] = (loc_addr.get("city") or "").strip()
                out["npi_state"] = (loc_addr.get("state") or "").strip().upper()
                loc_count, all_cities, all_states = count_cross_state_linked_locations(results, match)
                out["npi_location_count"] = str(loc_count)
                out["npi_all_cities"] = ";".join(all_cities)
                out["npi_all_states"] = ";".join(all_states)
                out["npi_last_updated"] = (basic.get("last_updated") or "").strip()
                out["npi_match_score"] = f"{score:.1f}"
                if out["npi_phone"] and not out.get("phone"):
                    out["phone"] = out["npi_phone"]
                    out["phone_note"] = ""
                elif raw_npi_phone and not ok_np and not out.get("phone"):
                    out["phone_note"] = np_note or "invalid_nanp"
            else:
                notes.append("no_npi_match_ge_85")
    elif not (out.get("npi") or "").strip():
        notes.append("no_npi_match_ge_85")

    existing_site = (out.get("website") or "").strip()
    if recheck_existing_website and existing_site:
        ok, reason = evaluate_website_candidate(existing_site, org, city=city, state=state)
        if not ok:
            if rejected_sites_log is not None:
                rejected_sites_log.append({"organisation": org, "url": existing_site, "reason": reason})
            out["website"] = ""
            out["website_source"] = "no_confident_site"
            out["published_emails"] = ""
            out["contact_form_url"] = ""
            out["email"] = ""
            out["email_verdict"] = ""
            out["verifier_raw"] = ""
            notes.append("no_confident_site")
    elif not existing_site:
        if website_finder is not None:
            site_url, site_src = website_finder(org, city, state, signal_url)
        else:
            site_url, site_src = default_website_finder(org, city, state, signal_url, rejected_log=rejected_sites_log)
        out["website"] = site_url
        out["website_source"] = site_src
        if site_url and website_finder is None:
            ent_hits = fetch_site_enterprise_markers(site_url, cfg=cfg, practice_org=org)
            if ent_hits:
                existing_toks = [t.strip() for t in (out.get("enterprise_markers") or "").split(";") if t.strip()]
                for eh in ent_hits:
                    if eh not in existing_toks:
                        existing_toks.append(eh)
                out["enterprise_markers"] = "; ".join(existing_toks)
        if not site_url:
            notes.append("no_confident_site")
    elif existing_site and website_finder is None and "mso_platform:" not in (out.get("enterprise_markers") or ""):
        ent_hits = fetch_site_enterprise_markers(existing_site, cfg=cfg, practice_org=org)
        if ent_hits:
            existing_toks = [t.strip() for t in (out.get("enterprise_markers") or "").split(";") if t.strip()]
            for eh in ent_hits:
                if eh not in existing_toks:
                    existing_toks.append(eh)
            out["enterprise_markers"] = "; ".join(existing_toks)

    out["resolve_note"] = "; ".join(notes) if notes else "resolved"
    return out


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    os.replace(tmp_path, path)


def _load_resolve_checkpoint(path: Path) -> set[str]:
    if not path.exists():
        return set()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return {str(x).strip() for x in (data.get("completed_ids") or []) if str(x).strip()}
    except Exception:
        return set()


def run_resolver(
    data_dir: Path | None = None,
    npi_fetcher: Callable[[str, str], tuple[list[dict[str, Any]], str]] | None = None,
    website_finder: Callable[[str, str, str, str], tuple[str, str]] | None = None,
    recheck_existing_websites: bool = False,
    retry_unresolved: bool = False,
    cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Resolve leads with per-lead durable checkpointing and post-resolve size filter."""
    load_env()
    target_dir = data_dir or DATA_DIR
    cfg = cfg or load_search_terms()
    leads = read_csv_rows(target_dir / "leads.csv")
    updated = list(leads)
    org_cache: dict[tuple[str, str, str], dict[str, Any]] = {}
    site_verify_cache: dict[tuple[str, str, str, str], tuple[bool, str]] = {}
    rejected_sites_log: list[dict[str, str]] = []

    checkpoint_path = target_dir / "resolve_checkpoint.json"
    resumed_from_checkpoint = checkpoint_path.exists()
    completed_ids = _load_resolve_checkpoint(checkpoint_path)
    skipped_checkpointed = 0
    processed_this_run = 0

    resolved_fields = (
        "npi", "npi_org_name", "taxonomy_description", "authorized_official_name",
        "authorized_official_title", "npi_phone", "npi_city", "npi_state",
        "npi_all_cities", "npi_all_states", "npi_location_count", "npi_last_updated",
        "npi_match_score", "phone", "phone_note", "website", "website_source",
        "enterprise_markers", "resolve_note",
    )

    for idx, row in enumerate(updated):
        sid = (row.get("signal_id") or "").strip()
        if sid and sid in completed_ids:
            skipped_checkpointed += 1
            continue
        missing_piece = (not (row.get("npi") or "").strip()) or (not (row.get("website") or "").strip())
        needs_resolve = recheck_existing_websites or not (row.get("resolve_note") or "").strip() or (retry_unresolved and missing_piece)
        if needs_resolve:
            org = (row.get("organisation") or "").strip()
            city = (row.get("city") or "").strip()
            state = to_state_abbr(row.get("state", "")) or (row.get("state") or "").strip().lower()
            existing_site = (row.get("website") or "").strip()
            ck = (normalize_employer(org), state, city.lower())

            if recheck_existing_websites and existing_site:
                sck = (existing_site.lower(), normalize_employer(org), state, city.lower())
                if sck in site_verify_cache:
                    ok, reason = site_verify_cache[sck]
                else:
                    ok, reason = evaluate_website_candidate(existing_site, org, city=city, state=row.get("state", ""))
                    site_verify_cache[sck] = (ok, reason)
                if not ok:
                    rejected_sites_log.append({"organisation": org, "url": existing_site, "reason": reason})
                    row["website"] = ""
                    row["website_source"] = "no_confident_site"
                    row["published_emails"] = ""
                    row["contact_form_url"] = ""
                    row["email"] = ""
                    row["email_verdict"] = ""
                    row["verifier_raw"] = ""
                    parts = [p for p in (row.get("resolve_note") or "").split("; ") if p and p != "resolved" and "website" not in p]
                    if "no_confident_site" not in parts:
                        parts.append("no_confident_site")
                    row["resolve_note"] = "; ".join(parts) if parts else "no_confident_site"
                updated[idx] = row
            elif ck[0] and ck in org_cache:
                cached = org_cache[ck]
                for f in resolved_fields:
                    if cached.get(f) or f in ("website", "website_source", "resolve_note"):
                        row[f] = cached.get(f, "")
                updated[idx] = row
            elif not (row.get("resolve_note") or "").strip() or (retry_unresolved and missing_piece):
                row = resolve_lead_row(
                    row,
                    npi_fetcher=npi_fetcher,
                    website_finder=website_finder,
                    recheck_existing_website=recheck_existing_websites,
                    retry_unresolved=retry_unresolved,
                    rejected_sites_log=rejected_sites_log,
                    cfg=cfg,
                )
                if ck[0]:
                    org_cache[ck] = {f: row.get(f, "") for f in resolved_fields}
                updated[idx] = row

            processed_this_run += 1
            # Per-lead durable checkpoint + leads.csv flush so worker restarts never lose work
            write_csv_rows(target_dir / "leads.csv", LEADS_FIELDS, updated)
            if sid:
                completed_ids.add(sid)
                _atomic_write_json(
                    checkpoint_path,
                    {"completed_ids": sorted(completed_ids), "total_leads": len(updated), "updated_at": utc_now_iso()},
                )
        elif sid:
            completed_ids.add(sid)

    write_csv_rows(target_dir / "leads.csv", LEADS_FIELDS, updated)
    post_res = apply_post_resolve_filter(data_dir=target_dir, cfg=cfg)
    if checkpoint_path.exists():
        checkpoint_path.unlink(missing_ok=True)

    final_leads = read_csv_rows(target_dir / "leads.csv")
    resolved_count = sum(1 for r in final_leads if (r.get("npi") or "").strip())
    website_count = sum(1 for r in final_leads if (r.get("website") or "").strip())
    phone_count = sum(1 for r in final_leads if (r.get("phone") or "").strip())

    # Deduplicate website rejection examples for crisp reporting
    unique_site_rejs: dict[tuple[str, str], dict[str, str]] = {}
    for item in rejected_sites_log:
        unique_site_rejs[(item["organisation"], item["url"])] = item

    append_run_log(
        component="stage3:resolve",
        status="ok",
        rows_in=len(leads),
        rows_out=resolved_count,
        error="",
        notes=(
            f"kept={len(final_leads)}, websites_found={website_count}, phone={phone_count}, "
            f"too_large_post_resolve={post_res['rejected_post_resolve']}, "
            f"websites_rejected_by_matcher={len(rejected_sites_log)}, "
            f"resumed={resumed_from_checkpoint}, skipped_checkpointed={skipped_checkpointed}, processed={processed_this_run}"
        ),
        path=target_dir / "run_log.csv",
    )
    return {
        "leads": len(final_leads),
        "resolved": resolved_count,
        "npi_resolved": resolved_count,
        "phone_found": phone_count,
        "websites_found": website_count,
        "too_large_post_resolve": post_res["rejected_post_resolve"],
        "too_large_examples": post_res["examples"],
        "websites_rejected_count": len(rejected_sites_log),
        "websites_rejected_examples": list(unique_site_rejs.values())[:10],
        "resumed_from_checkpoint": resumed_from_checkpoint,
        "skipped_checkpointed": skipped_checkpointed,
        "processed_this_run": processed_this_run,
    }
