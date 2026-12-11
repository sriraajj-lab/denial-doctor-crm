"""Stage 5: Email Verifier behind clean provider interface (dns_only | reacher)."""
from __future__ import annotations

import json
import os
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import dns.exception
import dns.resolver
import requests

from src.common import (
    DATA_DIR,
    LEADS_FIELDS,
    append_run_log,
    load_env,
    log_error,
    read_csv_rows,
    write_csv_rows,
)

VALID_VERDICTS = {"valid", "invalid", "catch_all", "unknown"}
EMAIL_SYNTAX_RE = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$")


@dataclass
class VerificationResult:
    email: str
    verdict: str  # strict: valid | invalid | catch_all | unknown
    syntax_ok: bool
    mx_ok: bool
    raw_result: dict[str, Any]


def check_syntax_and_mx(email: str, resolver_fn: Any | None = None) -> tuple[bool, bool, list[str]]:
    """Run deterministic RFC syntax check and DNS MX lookup via dnspython."""
    addr = (email or "").strip().lower()
    if not EMAIL_SYNTAX_RE.match(addr):
        return False, False, []
    domain = addr.split("@", 1)[1]
    try:
        if resolver_fn is not None:
            records = resolver_fn(domain)
        else:
            answers = dns.resolver.resolve(domain, "MX", lifetime=10.0)
            records = [str(r.exchange).rstrip(".") for r in answers]
        # Null MX check: RFC 7505 empty exchange '.' rejects mail
        usable = [r for r in records if r and r != "."]
        return True, len(usable) > 0, usable
    except (dns.exception.DNSException, Exception):
        return True, False, []


def map_reacher_payload(email: str, payload: dict[str, Any]) -> VerificationResult:
    """Strictly map Reacher JSON output to valid | invalid | catch_all | unknown."""
    reachable = str(payload.get("is_reachable") or "unknown").lower()
    syntax = payload.get("syntax") or {}
    mx = payload.get("mx") or {}
    smtp = payload.get("smtp") or {}

    syntax_ok = bool(syntax.get("is_valid_syntax", True))
    mx_ok = bool(mx.get("accepts_mail", False))
    is_catch_all = bool(smtp.get("is_catch_all", False))
    is_deliverable = bool(smtp.get("is_deliverable", False))
    is_disabled = bool(smtp.get("is_disabled", False))

    if not syntax_ok or not mx_ok or reachable == "invalid" or is_disabled:
        verdict = "invalid"
    elif is_catch_all:
        verdict = "catch_all"
    elif reachable == "safe" and is_deliverable:
        verdict = "valid"
    else:
        verdict = "unknown"

    return VerificationResult(
        email=email,
        verdict=verdict,
        syntax_ok=syntax_ok,
        mx_ok=mx_ok,
        raw_result=payload,
    )


class EmailVerifier(ABC):
    provider_name: str = ""

    @abstractmethod
    def verify(self, email: str) -> VerificationResult:
        raise NotImplementedError


class DnsOnlyVerifier(EmailVerifier):
    """Syntax + MX check; per Directive #3, mailbox verdict is ALWAYS 'unknown' until Reacher passes CP6."""

    provider_name = "dns_only"

    def __init__(self, mx_resolver_fn: Any | None = None) -> None:
        self._mx_resolver_fn = mx_resolver_fn

    def verify(self, email: str) -> VerificationResult:
        syntax_ok, mx_ok, mx_records = check_syntax_and_mx(email, resolver_fn=self._mx_resolver_fn)
        return VerificationResult(
            email=email,
            verdict="unknown",
            syntax_ok=syntax_ok,
            mx_ok=mx_ok,
            raw_result={
                "provider": "dns_only",
                "syntax_ok": syntax_ok,
                "mx_ok": mx_ok,
                "mx_records": mx_records,
                "note": "VERIFIER_PROVIDER=dns_only maps all emails to unknown; route via phone/contact form.",
            },
        )


class ReacherVerifier(EmailVerifier):
    """Calls local Reacher Docker HTTP container over port 25 and logs raw response alongside verdict."""

    provider_name = "reacher"

    def __init__(
        self,
        base_url: str | None = None,
        session: requests.Session | None = None,
        mx_resolver_fn: Any | None = None,
    ) -> None:
        self.base_url = (base_url or os.getenv("REACHER_BASE_URL") or "http://localhost:8080").rstrip("/")
        self.session = session or requests.Session()
        self._mx_resolver_fn = mx_resolver_fn

    def verify(self, email: str) -> VerificationResult:
        syntax_ok, mx_ok, mx_records = check_syntax_and_mx(email, resolver_fn=self._mx_resolver_fn)
        if not syntax_ok or not mx_ok:
            return VerificationResult(
                email=email,
                verdict="invalid",
                syntax_ok=syntax_ok,
                mx_ok=mx_ok,
                raw_result={
                    "provider": "reacher_preflight_dns",
                    "syntax_ok": syntax_ok,
                    "mx_ok": mx_ok,
                    "mx_records": mx_records,
                },
            )

        endpoint = f"{self.base_url}/v0/check_email"
        try:
            resp = self.session.post(endpoint, json={"to_email": email}, timeout=30)
            if resp.status_code == 404:
                resp = self.session.post(f"{self.base_url}/v1/check_email", json={"to_email": email}, timeout=30)
            resp.raise_for_status()
            payload = resp.json()
            return map_reacher_payload(email, payload)
        except Exception as exc:
            return VerificationResult(
                email=email,
                verdict="unknown",
                syntax_ok=syntax_ok,
                mx_ok=mx_ok,
                raw_result={"provider": "reacher", "error": str(exc)},
            )


def _map_api_verifier_result(provider: str, email: str, payload: dict[str, Any], syntax_ok: bool, mx_ok: bool) -> VerificationResult:
    """Normalize MillionVerifier / ZeroBounce JSON payloads to strict valid | invalid | catch_all | unknown."""
    if provider == "millionverifier":
        res = str(payload.get("result") or "").strip().lower()
        code = payload.get("resultcode")
        if res == "ok" or code == 1:
            verdict = "valid"
        elif res in ("catch_all", "catch-all") or code == 2:
            verdict = "catch_all"
        elif res in ("invalid", "disposable") or code in (5, 6):
            verdict = "invalid"
        else:
            verdict = "unknown"
    else:
        status = str(payload.get("status") or "").strip().lower()
        if status == "valid":
            verdict = "valid"
        elif status in ("catch-all", "catch_all"):
            verdict = "catch_all"
        elif status in ("invalid", "spamtrap", "abuse", "do_not_mail"):
            verdict = "invalid"
        else:
            verdict = "unknown"

    return VerificationResult(
        email=email,
        verdict=verdict,
        syntax_ok=syntax_ok,
        mx_ok=mx_ok,
        raw_result=payload,
    )


class _HttpApiEmailVerifier(EmailVerifier):
    """Shared HTTP API verifier base with DNS/syntax pre-flight & safe missing-key/error fallback."""

    endpoint_url: str = ""
    api_key_param: str = "api_key"

    def __init__(
        self,
        api_key: str | None = None,
        session: requests.Session | None = None,
        mx_resolver_fn: Any | None = None,
    ) -> None:
        self.api_key = (api_key if api_key is not None else (os.getenv("VERIFIER_API_KEY") or "")).strip()
        self.session = session or requests.Session()
        self._mx_resolver_fn = mx_resolver_fn

    def _build_params(self, email: str) -> dict[str, str]:
        return {self.api_key_param: self.api_key, "email": email}

    def verify(self, email: str) -> VerificationResult:
        syntax_ok, mx_ok, mx_records = check_syntax_and_mx(email, resolver_fn=self._mx_resolver_fn)
        if not syntax_ok or not mx_ok:
            return VerificationResult(
                email=email,
                verdict="invalid",
                syntax_ok=syntax_ok,
                mx_ok=mx_ok,
                raw_result={
                    "provider": f"{self.provider_name}_preflight_dns",
                    "syntax_ok": syntax_ok,
                    "mx_ok": mx_ok,
                    "mx_records": mx_records,
                },
            )
        if not self.api_key:
            return VerificationResult(
                email=email,
                verdict="unknown",
                syntax_ok=syntax_ok,
                mx_ok=mx_ok,
                raw_result={"provider": self.provider_name, "error": "VERIFIER_API_KEY not configured"},
            )
        try:
            resp = self.session.get(self.endpoint_url, params=self._build_params(email), timeout=20)
            resp.raise_for_status()
            payload = resp.json()
            return _map_api_verifier_result(self.provider_name, email, payload, syntax_ok, mx_ok)
        except Exception as exc:
            return VerificationResult(
                email=email,
                verdict="unknown",
                syntax_ok=syntax_ok,
                mx_ok=mx_ok,
                raw_result={"provider": self.provider_name, "error": str(exc)},
            )


class MillionVerifier(_HttpApiEmailVerifier):
    """MillionVerifier v3 HTTP API adapter behind VERIFIER_PROVIDER=millionverifier."""

    provider_name = "millionverifier"
    endpoint_url = "https://api.millionverifier.com/api/v3/"
    api_key_param = "api"


class ZeroBounceVerifier(_HttpApiEmailVerifier):
    """ZeroBounce v2 HTTP API adapter behind VERIFIER_PROVIDER=zerobounce."""

    provider_name = "zerobounce"
    endpoint_url = "https://api.zerobounce.net/v2/validate"
    api_key_param = "api_key"


def get_verifier(provider: str | None = None, **kwargs: Any) -> EmailVerifier:
    load_env()
    selected = (provider or os.getenv("VERIFIER_PROVIDER") or "dns_only").strip().lower()
    if selected == "reacher":
        return ReacherVerifier(**kwargs)
    if selected == "millionverifier":
        return MillionVerifier(**kwargs)
    if selected == "zerobounce":
        return ZeroBounceVerifier(**kwargs)
    return DnsOnlyVerifier(**kwargs)


def verify_cp6_fixtures(
    fixtures_csv: Path,
    verifier: EmailVerifier | None = None,
) -> dict[str, Any]:
    """Run CP6 verification against tests/fixtures/cp6_emails.csv (never hardcoded)."""
    if not fixtures_csv.exists():
        return {"status": "missing_fixture", "rows": [], "passed": False}

    rows = read_csv_rows(fixtures_csv)
    if not rows:
        return {"status": "empty_fixture", "rows": [], "passed": False}

    ver = verifier or get_verifier()
    checks: list[dict[str, Any]] = []
    all_matched = True
    gmail_m365_home_unknowns: list[str] = []

    for r in rows:
        email = (r.get("email") or "").strip()
        expected = (r.get("expected") or "").strip().lower()
        res = ver.verify(email)
        dom = email.split("@", 1)[1].lower() if "@" in email else ""
        note = ""
        if expected == "invalid" and res.verdict == "catch_all":
            # Decision #1: catch_all on expected-invalid domain informs about domain config, not verifier failure
            matched = True
            note = "domain is catch-all"
        else:
            matched = res.verdict == expected

        if ver.provider_name == "reacher" and res.verdict == "unknown" and dom in ("gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com"):
            gmail_m365_home_unknowns.append(email)
            note = (note + "; " if note else "") + "residential-IP SMTP unknown on consumer/M365 MX"

        if not matched:
            all_matched = False
        checks.append(
            {
                "email": email,
                "expected": expected,
                "actual": res.verdict,
                "syntax_ok": res.syntax_ok,
                "mx_ok": res.mx_ok,
                "raw": res.raw_result,
                "matched": matched,
                "note": note,
            }
        )

    return {
        "status": "pass" if all_matched else "fail",
        "provider": ver.provider_name,
        "rows": checks,
        "gmail_m365_home_unknowns": gmail_m365_home_unknowns,
        "passed": all_matched,
    }


def run_email_verifier(
    data_dir: Path | None = None,
    verifier: EmailVerifier | None = None,
) -> dict[str, Any]:
    """Verify published emails in data/leads.csv; only 'valid' emails become eligible for email route."""
    target_dir = data_dir or DATA_DIR
    ver = verifier or get_verifier()
    leads = read_csv_rows(target_dir / "leads.csv")

    counts = {"valid": 0, "invalid": 0, "catch_all": 0, "unknown": 0}
    updated: list[dict[str, Any]] = []

    for row in leads:
        em = (row.get("email") or "").strip()
        if em:
            res = ver.verify(em)
            row["email_verdict"] = res.verdict
            row["verifier_raw"] = json.dumps(res.raw_result, ensure_ascii=False)[:1000]
            counts[res.verdict] = counts.get(res.verdict, 0) + 1
            if "error" in res.raw_result:
                log_error("stage5:verify", ver.provider_name, row.get("signal_id", ""), "verifier_error", str(res.raw_result["error"]), path=target_dir / "errors.csv")
        else:
            row["email_verdict"] = ""
            row["verifier_raw"] = ""
        updated.append(row)

    write_csv_rows(target_dir / "leads.csv", LEADS_FIELDS, updated)
    append_run_log(
        component=f"stage5:verify:{ver.provider_name}",
        status="ok",
        rows_in=len(leads),
        rows_out=counts["valid"],
        error="",
        notes=json.dumps(counts),
        path=target_dir / "run_log.csv",
    )
    return {"provider": ver.provider_name, "counts": counts}
