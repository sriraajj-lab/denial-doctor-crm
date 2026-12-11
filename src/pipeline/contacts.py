"""Stage 4: Contact Finder — direct HTTP GET primary, unauthenticated r.jina.ai fallback (Rule 6)."""
from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

from src.common import (
    DATA_DIR,
    LEADS_FIELDS,
    RATE_LIMITER,
    append_run_log,
    load_env,
    log_error,
    read_csv_rows,
    validate_nanp_phone,
    write_csv_rows,
)

EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")
PHONE_RE = re.compile(r"(?:\+?1[\s\-.]?)?\(?\d{3}\)?[\s\-.]?\d{3}[\s\-.]?\d{4}")
STAFF_TITLE_RE = re.compile(
    r"([A-Z][a-z]{1,20}(?:\s+(?:[A-Z]\.?\s+)?[A-Z][a-z'.-]{1,20}))\s*(?:,|-|\||—|:)\s*"
    r"(Office Manager|Practice Administrator|Practice Manager|Billing Manager|Revenue Cycle Manager|Administrator|Owner)",
)
_NON_NAME_WORDS = {"career", "healthcare", "medical", "practice", "clinic", "hospital", "center", "job", "position", "team", "apply"}
SUBPAGE_KEYWORDS = ("contact", "about", "team", "staff", "provider", "billing", "insurance")
IGNORED_EMAIL_DOMAINS = {"example.com", "sentry.io", "wixpress.com", "squarespace.com", "domain.com"}
GENERIC_PREFIXES = ("noreply@", "no-reply@", "donotreply@")
IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".css", ".js")


def _extract_html_signals(html: str, page_url: str) -> tuple[str, list[str], list[str], bool]:
    """Parse HTML locally into clean text, explicit mailto links, same-host candidate links, and form flag."""
    soup = BeautifulSoup(html, "html.parser")
    mailtos: list[str] = []
    links: list[str] = []
    has_form = bool(soup.find("form"))

    for a in soup.find_all("a", href=True):
        href = (a.get("href") or "").strip()
        if href.lower().startswith("mailto:"):
            addr = href[7:].split("?", 1)[0].strip().lower()
            if addr and EMAIL_RE.match(addr):
                mailtos.append(addr)
        elif href:
            links.append(href)

    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    text = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))
    return text, mailtos, links, has_form


def _fetch_direct_then_jina(url: str, session: requests.Session) -> tuple[str, list[str], list[str], bool]:
    """Primary: direct HTTP GET (30s, 2s host pause). Fallback: unauthenticated r.jina.ai (never fail on 402/401)."""
    RATE_LIMITER.wait_for_url(url)
    try:
        resp = session.get(
            url,
            timeout=30,
            headers={"User-Agent": "DenialsDoctorPhase0/0.2 (+https://denialsdoctor.com)"},
        )
        if resp.status_code == 200 and "<html" in resp.text[:1500].lower():
            text, mailtos, links, has_form = _extract_html_signals(resp.text, url)
            if len(text) >= 80:
                return text, mailtos, links, has_form
        elif resp.status_code == 200 and resp.text.strip():
            return resp.text, [], [], False
    except requests.RequestException:
        pass

    # Fallback: unauthenticated r.jina.ai at slower pace (3.5s) — never fail lead on 402/401
    jina_url = f"https://r.jina.ai/{url}"
    for _ in range(2):
        RATE_LIMITER.wait_for_url(jina_url)
        time.sleep(1.5)
        try:
            resp = session.get(
                jina_url,
                timeout=30,
                headers={"User-Agent": "DenialsDoctorPhase0/0.2 (+https://denialsdoctor.com)"},
            )
            if resp.status_code == 200:
                txt = resp.text
                links = re.findall(r"https?://[^\s\)\"<>]+|/[A-Za-z0-9\-_/]+", txt)
                has_form = ("contact" in url.lower()) or ("send message" in txt.lower())
                return txt, [], links, has_form
            if resp.status_code in (401, 402):
                return "", [], [], False
            if resp.status_code == 429:
                ra = resp.headers.get("Retry-After", "")
                if ra.isdigit() and int(ra) <= 10:
                    time.sleep(int(ra))
                    continue
                return "", [], [], False
            break
        except requests.RequestException:
            continue
    return "", [], [], False


def _discover_candidate_urls(base_url: str, found_links: list[str]) -> list[str]:
    parsed_base = urlparse(base_url)
    base_root = f"{parsed_base.scheme}://{parsed_base.netloc}"
    found: list[str] = []
    seen = {base_url.rstrip("/")}

    for href in found_links:
        full = urljoin(base_root + "/", href)
        p = urlparse(full)
        if p.netloc.lower() != parsed_base.netloc.lower():
            continue
        clean = f"{p.scheme}://{p.netloc}{p.path}".rstrip("/")
        if clean in seen:
            continue
        if any(k in p.path.lower() for k in SUBPAGE_KEYWORDS):
            seen.add(clean)
            found.append(clean)
            if len(found) >= 4:
                break

    for suffix in ("/contact", "/contact-us", "/about", "/team"):
        if len(found) >= 4:
            break
        cand = base_root + suffix
        if cand not in seen:
            seen.add(cand)
            found.append(cand)

    return [base_url] + found[:4]


def find_contacts_for_site(
    website: str,
    session: requests.Session | None = None,
    fetcher: Any | None = None,
) -> dict[str, Any]:
    """Fetch <=5 pages per site via direct HTTP primary (+ unauth r.jina.ai fallback)."""
    http = session or requests.Session()

    if fetcher is not None:
        home_txt, home_err = fetcher(website)
        if not home_txt:
            return {"emails": [], "staff": [], "phone": "", "contact_form_url": "", "error": home_err}
        pages = [(website, home_txt, [], "contact" in website.lower())]
        links = re.findall(r"https?://[^\s\)\"<>]+|/[A-Za-z0-9\-_/]+", home_txt)
        for sub_url in _discover_candidate_urls(website, links)[1:5]:
            txt, _ = fetcher(sub_url)
            if txt:
                pages.append((sub_url, txt, [], "contact" in sub_url.lower()))
    else:
        home_txt, home_mailtos, home_links, home_form = _fetch_direct_then_jina(website, http)
        if not home_txt:
            return {
                "emails": [],
                "staff": [],
                "phone": "",
                "contact_form_url": "",
                "error": "direct_and_fallback_empty",
            }
        pages = [(website, home_txt, home_mailtos, home_form)]
        for sub_url in _discover_candidate_urls(website, home_links)[1:5]:
            txt, mailtos, _, has_form = _fetch_direct_then_jina(sub_url, http)
            if txt:
                pages.append((sub_url, txt, mailtos, has_form))

    emails: list[str] = []
    staff: list[tuple[str, str]] = []
    phone = ""
    contact_form_url = ""

    for page_url, text, explicit_mailtos, has_form in pages:
        for em in explicit_mailtos + EMAIL_RE.findall(text):
            low = em.lower().strip()
            dom = low.split("@", 1)[1] if "@" in low else ""
            if not dom or dom in IGNORED_EMAIL_DOMAINS or any(low.startswith(p) for p in GENERIC_PREFIXES):
                continue
            if any(low.endswith(ext) for ext in IMAGE_EXTS):
                continue
            if low not in emails:
                emails.append(low)

        for name, title in STAFF_TITLE_RE.findall(text):
            clean_name = name.strip()
            if any(w in _NON_NAME_WORDS for w in clean_name.lower().split()):
                continue
            pair = (clean_name, title.strip())
            if pair not in staff:
                staff.append(pair)

        if not phone:
            for pm in PHONE_RE.finditer(text):
                ok_p, norm_p, _ = validate_nanp_phone(pm.group(0).strip())
                if ok_p:
                    phone = norm_p
                    break

        if not contact_form_url and (has_form or "contact" in page_url.lower()):
            if "contact" in page_url.lower() or "appointment" in page_url.lower() or has_form:
                contact_form_url = page_url

    raw_phone_seen = any(PHONE_RE.search(t) for _, t, _, _ in pages)
    phone_note = "invalid_nanp" if (raw_phone_seen and not phone) else ""
    return {
        "emails": emails,
        "staff": staff,
        "phone": phone,
        "phone_note": phone_note,
        "contact_form_url": contact_form_url,
        "error": "",
    }


def run_contact_finder(
    data_dir: Path | None = None,
    fetcher: Any | None = None,
    force_refetch: bool = False,
) -> dict[str, Any]:
    """Populate published emails, named staff, phone, and contact_form_url on resolved leads."""
    load_env()
    target_dir = data_dir or DATA_DIR
    leads = read_csv_rows(target_dir / "leads.csv")
    emails_found = 0
    forms_found = 0
    sites_fetched = 0
    named_staff_found: list[dict[str, str]] = []
    emails_per_site: dict[str, list[str]] = {}
    updated = list(leads)
    site_cache: dict[str, dict[str, Any]] = {}

    for idx, row in enumerate(updated):
        site = (row.get("website") or "").strip()
        if site and (force_refetch or not (row.get("published_emails") or row.get("contact_form_url"))):
            norm_site = site.rstrip("/").lower()
            if norm_site in site_cache:
                res = site_cache[norm_site]
            else:
                res = find_contacts_for_site(site, fetcher=fetcher)
                site_cache[norm_site] = res
                sites_fetched += 1
                if res.get("error"):
                    log_error("stage4:contacts", site, row.get("signal_id", ""), "fetch_warning", res["error"], path=target_dir / "errors.csv")
            published = res.get("emails") or []
            if published:
                emails_per_site[site] = published
            row["published_emails"] = "; ".join(published)
            if published:
                row["email"] = published[0]
            elif force_refetch:
                row["email"] = ""

            if res.get("staff"):
                row["contact_name"], row["contact_title"] = res["staff"][0]
                named_staff_found.append(
                    {
                        "organisation": row.get("organisation", ""),
                        "website": site,
                        "name": res["staff"][0][0],
                        "title": res["staff"][0][1],
                    }
                )
            elif (row.get("authorized_official_name") or "").strip() and not (row.get("contact_name") or "").strip():
                row["contact_name"] = row["authorized_official_name"]
                row["contact_title"] = row.get("authorized_official_title", "")
            if res.get("phone"):
                ok_p, norm_p, p_note = validate_nanp_phone(res["phone"])
                if ok_p and not (row.get("phone") or "").strip():
                    row["phone"] = norm_p
                    row["phone_note"] = ""
                elif not ok_p and not (row.get("phone") or "").strip():
                    row["phone_note"] = p_note or "invalid_nanp"
            elif res.get("phone_note") and not (row.get("phone") or "").strip():
                row["phone_note"] = res["phone_note"]
            if res.get("contact_form_url"):
                row["contact_form_url"] = res["contact_form_url"]
            elif force_refetch:
                row["contact_form_url"] = ""
        else:
            if not site:
                row["published_emails"] = ""
                row["contact_form_url"] = ""
                row["email"] = ""
                row["email_verdict"] = ""
                row["verifier_raw"] = ""
            if (row.get("authorized_official_name") or "").strip() and not (row.get("contact_name") or "").strip():
                row["contact_name"] = row["authorized_official_name"]
                row["contact_title"] = row.get("authorized_official_title", "")

        # Validate any existing phone cleanly against NANPA
        if (row.get("phone") or "").strip():
            ok_ep, norm_ep, ep_note = validate_nanp_phone(row["phone"])
            if ok_ep:
                row["phone"] = norm_ep
            else:
                row["phone"] = ""
                row["phone_note"] = ep_note or "invalid_nanp"

        if (idx + 1) % 10 == 0:
            write_csv_rows(target_dir / "leads.csv", LEADS_FIELDS, updated)

        if (row.get("email") or "").strip():
            emails_found += 1
        if (row.get("contact_form_url") or "").strip():
            forms_found += 1

    write_csv_rows(target_dir / "leads.csv", LEADS_FIELDS, updated)
    append_run_log(
        component="stage4:contacts",
        status="ok",
        rows_in=len(leads),
        rows_out=emails_found,
        error="",
        notes=f"unique_sites_fetched={sites_fetched}, contact_forms_found={forms_found}, staff_found={len(named_staff_found)}",
        path=target_dir / "run_log.csv",
    )
    return {
        "leads": len(updated),
        "unique_sites_fetched": sites_fetched,
        "emails_found": emails_found,
        "contact_forms_found": forms_found,
        "emails_per_site": emails_per_site,
        "named_staff": named_staff_found,
    }
