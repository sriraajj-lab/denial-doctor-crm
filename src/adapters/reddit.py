"""Read-only Reddit OAuth adapter (script app required; no public .json fallback; stops on auth/403/429)."""
from __future__ import annotations

import os
import time
from datetime import datetime, timezone
from typing import Any

import requests

from src.common import (
    RATE_LIMITER,
    extract_verbatim_quote,
    load_env,
    load_search_terms,
    log_error,
    redact_if_phi,
    sha256_signal_id,
    utc_now_iso,
)


def _passes_deterministic_buyer_filter(text: str, reject_phrases: list[str]) -> bool:
    low = (text or "").lower()
    return not any(p.lower() in low for p in reject_phrases)


def _get_oauth_token(client_id: str, client_secret: str, user_agent: str, http: requests.Session) -> tuple[str, str]:
    token_url = "https://www.reddit.com/api/v1/access_token"
    RATE_LIMITER.wait_for_url(token_url)
    try:
        resp = http.post(
            token_url,
            auth=(client_id, client_secret),
            data={"grant_type": "client_credentials"},
            headers={"User-Agent": user_agent},
            timeout=20,
        )
    except requests.RequestException as exc:
        return "", f"OAuth token request failed: {exc}"
    if resp.status_code != 200:
        return "", f"OAuth token HTTP {resp.status_code}: {resp.text[:200]}"
    try:
        tok = (resp.json() or {}).get("access_token") or ""
    except ValueError as exc:
        return "", f"OAuth token invalid JSON: {exc}"
    if not tok:
        return "", f"OAuth access_token missing in response: {resp.text[:200]}"
    return tok, ""


def collect_reddit(
    cfg: dict[str, Any] | None = None,
    session: requests.Session | None = None,
) -> dict[str, Any]:
    """Read-only Reddit OAuth search across billing & clinic subreddits; no public .json fallback."""
    load_env()
    cfg = cfg or load_search_terms()
    reddit_cfg = cfg.get("reddit", {})
    subreddits: list[str] = reddit_cfg.get("subreddits", [])
    search_terms: list[str] = reddit_cfg.get("search_terms", [])
    reject_phrases: list[str] = reddit_cfg.get("buyer_reject_phrases", [])

    client_id = (os.getenv("REDDIT_CLIENT_ID") or "").strip()
    client_secret = (os.getenv("REDDIT_CLIENT_SECRET") or "").strip()
    user_agent = (os.getenv("REDDIT_USER_AGENT") or "").strip()

    if not client_id or not client_secret or not user_agent or "your_handle" in user_agent:
        err = "Reddit OAuth creds incomplete in .env (REDDIT_CLIENT_ID/SECRET/USER_AGENT required; public .json fallback disabled)"
        log_error("collect", "reddit", "", "not_configured", err)
        return {
            "adapter": "reddit",
            "status": "not_configured",
            "rows": [],
            "error": err,
            "filtered_non_buyer": 0,
        }

    http = session or requests.Session()
    oauth_token, tok_err = _get_oauth_token(client_id, client_secret, user_agent, http)
    if tok_err:
        log_error("collect", "reddit", "oauth", "oauth_error", tok_err)
        return {
            "adapter": "reddit",
            "status": "failed",
            "rows": [],
            "error": tok_err,
            "filtered_non_buyer": 0,
        }

    rows: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    filtered_non_buyer = 0

    for sub in subreddits:
        for term in search_terms:
            url = f"https://oauth.reddit.com/r/{sub}/search"
            headers = {"Authorization": f"bearer {oauth_token}", "User-Agent": user_agent}
            params = {"q": term, "restrict_sr": "on", "t": "month", "sort": "new", "limit": 25}
            RATE_LIMITER.wait_for_url(url)

            try:
                resp = http.get(url, params=params, headers=headers, timeout=25)
            except requests.RequestException as exc:
                err = f"Reddit OAuth request error on r/{sub} q='{term}': {exc}"
                log_error("collect", "reddit", f"{sub}:{term}", "request_error", err)
                return {
                    "adapter": "reddit",
                    "status": "failed" if not rows else "partial",
                    "rows": rows,
                    "error": err,
                    "filtered_non_buyer": filtered_non_buyer,
                }

            if resp.status_code == 429:
                retry_after = resp.headers.get("Retry-After", "")
                if retry_after.isdigit() and int(retry_after) <= 10:
                    time.sleep(int(retry_after))
                    RATE_LIMITER.wait_for_url(url)
                    resp = http.get(url, params=params, headers=headers, timeout=25)
                if resp.status_code == 429:
                    err = f"Reddit HTTP 429 on r/{sub} q='{term}': stopping cleanly (no further retries)."
                    log_error("collect", "reddit", f"{sub}:{term}", "http_429", err)
                    return {
                        "adapter": "reddit",
                        "status": "failed" if not rows else "partial",
                        "rows": rows,
                        "error": err,
                        "filtered_non_buyer": filtered_non_buyer,
                    }

            if resp.status_code in (401, 403) or resp.status_code >= 400:
                err = f"Reddit OAuth HTTP {resp.status_code} on r/{sub}: {resp.text[:200]}"
                log_error("collect", "reddit", f"{sub}:{term}", f"http_{resp.status_code}", err)
                return {
                    "adapter": "reddit",
                    "status": "failed" if not rows else "partial",
                    "rows": rows,
                    "error": err,
                    "filtered_non_buyer": filtered_non_buyer,
                }

            try:
                children = ((resp.json() or {}).get("data") or {}).get("children") or []
            except ValueError as exc:
                err = f"Invalid JSON from Reddit OAuth on r/{sub}: {exc}"
                log_error("collect", "reddit", f"{sub}:{term}", "json_error", err)
                continue

            for child in children:
                post = (child or {}).get("data") or {}
                post_id = str(post.get("id") or "")
                permalink = str(post.get("permalink") or "")
                if not post_id or not permalink:
                    continue
                sig_id = sha256_signal_id("REDDIT-PAIN", f"reddit:{post_id}")
                if sig_id in seen_ids:
                    continue

                title = str(post.get("title") or "").strip()
                body = str(post.get("selftext") or "").strip()
                combined = f"{title}\n{body}".strip()
                if not _passes_deterministic_buyer_filter(combined, reject_phrases):
                    filtered_non_buyer += 1
                    continue

                seen_ids.add(sig_id)
                created_utc = post.get("created_utc")
                signal_date = ""
                if created_utc:
                    signal_date = datetime.fromtimestamp(float(created_utc), tz=timezone.utc).strftime("%Y-%m-%d")

                full_url = f"https://www.reddit.com{permalink}" if permalink.startswith("/") else permalink
                raw_quote = extract_verbatim_quote(combined, keywords=search_terms)
                quote, phi1 = redact_if_phi(raw_quote)
                desc_safe, phi2 = redact_if_phi(combined[:5000])
                phi_risk = phi1 or phi2

                rows.append(
                    {
                        "signal_id": sig_id,
                        "source_type": "REDDIT-PAIN",
                        "source_external_id": f"reddit:{post_id}",
                        "source_url": full_url,
                        "signal_date": signal_date,
                        "quote": quote,
                        "organisation": "",
                        "person": str(post.get("author") or ""),
                        "role": "",
                        "job_title": title[:140],
                        "state": "",
                        "city": "",
                        "specialty": "",
                        "description_excerpt": "" if phi_risk else desc_safe,
                        "channel_hint": "reddit_only",
                        "collected_at": utc_now_iso(),
                        "phi_risk": "true" if phi_risk else "false",
                    }
                )

    return {
        "adapter": "reddit",
        "status": "ok",
        "rows": rows,
        "error": "",
        "mode": "oauth",
        "filtered_non_buyer": filtered_non_buyer,
    }
