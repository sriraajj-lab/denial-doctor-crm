"""Server-side host routing, profile isolation, and per-tenant filesystem storage."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from fastapi import HTTPException, Request

from src.common import DATA_DIR
from src.db.schema import DEFAULT_TENANT_ID, DHARMA_TENANT_ID, HOST_TO_TENANT

LOCAL_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "testserver", "::1"})
FORBIDDEN_TENANT_QUERY_PARAMS = ("tenant_id", "profile", "profile_id", "tenant", "switch_profile")
FORBIDDEN_TENANT_HEADERS = ("x-tenant-id", "x-profile-id", "x-switch-tenant")
_SAFE_TENANT_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,62}$")


def parse_host_header(raw_host: str) -> str:
    """Extract lowercase hostname without port or trailing dot."""
    h = (raw_host or "").strip().lower()
    if h.startswith("["):
        # IPv6 literal [::1]:8000
        end = h.find("]")
        return h[1:end] if end != -1 else h
    if ":" in h:
        h = h.split(":", 1)[0]
    return h.rstrip(".")


def get_host_tenant_map() -> dict[str, str]:
    """Return authoritative server-side host -> tenant_id mapping."""
    mapping = dict(HOST_TO_TENANT)
    extra = (os.getenv("HOST_TENANT_MAP_JSON") or "").strip()
    if extra:
        try:
            parsed = json.loads(extra)
            if isinstance(parsed, dict):
                for k, v in parsed.items():
                    ks = parse_host_header(str(k))
                    vs = str(v or "").strip().lower()
                    if ks and _SAFE_TENANT_RE.match(vs):
                        mapping[ks] = vs
        except json.JSONDecodeError:
            pass
    return mapping


def reject_tenant_spoofing(request: Request) -> None:
    """Explicitly reject URL params or headers attempting cross-profile access."""
    qp = request.query_params
    for key in FORBIDDEN_TENANT_QUERY_PARAMS:
        if key in qp and str(qp.get(key) or "").strip():
            raise HTTPException(
                status_code=403,
                detail="Cross-profile switching via URL parameter is disabled for host isolation.",
            )
    for hdr in FORBIDDEN_TENANT_HEADERS:
        if request.headers.get(hdr):
            raise HTTPException(
                status_code=403,
                detail="Cross-profile switching via request header is disabled for host isolation.",
            )


def resolve_request_tenant(request: Request, *, enforce_spoof_check: bool = True) -> tuple[str, str]:
    """Resolve authoritative tenant_id purely from server Host header & deployment mode."""
    if enforce_spoof_check:
        reject_tenant_spoofing(request)

    raw_host = request.headers.get("x-forwarded-host") or request.headers.get("host") or ""
    host = parse_host_header(raw_host)
    fixed_tid = (os.getenv("FIXED_TENANT_ID") or "").strip().lower()
    app_default_tid = str(getattr(request.app.state, "tenant_id", "") or DEFAULT_TENANT_ID).strip().lower()
    strict_hosts = bool(getattr(request.app.state, "strict_host_routing", False)) or (
        (os.getenv("STRICT_HOST_ROUTING") or "false").strip().lower() == "true"
    )
    host_map = get_host_tenant_map()

    if host in host_map:
        resolved = host_map[host]
        if fixed_tid and resolved != fixed_tid:
            raise HTTPException(
                status_code=403,
                detail="Host does not match this dedicated profile container.",
            )
        return resolved, host

    if host in LOCAL_LOOPBACK_HOSTS and not strict_hosts:
        target = fixed_tid or app_default_tid or DEFAULT_TENANT_ID
        return target, host or "localhost"

    raise HTTPException(
        status_code=403,
        detail="Unrecognized CRM host. Access is restricted to configured CRM subdomains.",
    )


def profile_storage_dirs(tenant_id: str, *, base_data_dir: Path | None = None) -> dict[str, Path]:
    """Return isolated storage directories (documents, logs, reports, backups) for one profile."""
    clean_tid = (tenant_id or "").strip().lower()
    if not _SAFE_TENANT_RE.match(clean_tid):
        raise ValueError(f"Invalid tenant_id for storage path: {tenant_id!r}")
    root = (base_data_dir or DATA_DIR) / "profiles" / clean_tid
    dirs = {
        "root": root,
        "documents": root / "documents",
        "logs": root / "logs",
        "reports": root / "reports",
    }
    for d in dirs.values():
        d.mkdir(parents=True, exist_ok=True)
    return dirs


def enforce_record_ownership(record_tenant_id: str, active_tenant_id: str) -> None:
    """Server-side assertion preventing cross-profile row access or modification."""
    if (record_tenant_id or "").strip().lower() != (active_tenant_id or "").strip().lower():
        raise HTTPException(status_code=403, detail="Cross-profile data access denied.")


def is_known_subdomain(hostname: str) -> bool:
    return parse_host_header(hostname) in get_host_tenant_map()


def all_configured_profiles() -> tuple[str, ...]:
    return (DEFAULT_TENANT_ID, DHARMA_TENANT_ID)
