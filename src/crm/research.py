"""Research Agent & Tool Intelligence Registry: evaluate tools/repos/APIs without spending or auto-installing."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import httpx
from fastapi import HTTPException
from sqlalchemy import Engine, select

from src.crm.orchestrator import ApprovalType, create_approval_request
from src.db.schema import tool_registry

RESEARCH_CATEGORIES = (
    "github_repos",
    "open_source_scraping_tools",
    "lead_enrichment_tools",
    "email_verification_tools",
    "calling_tools",
    "social_listening_tools",
    "google_maps_tools",
    "browser_assistance_tools",
    "public_datasets",
    "apis",
    "competitor_ideas",
)


def classify_tool_entry(
    *,
    name: str,
    category: str,
    setup_cost: str,
    monthly_cost: str,
    compliance_risk: str,
    duplicates_current: str,
) -> str:
    """Deterministic adopt_now / test_later / reject recommender respecting manual CRM guardrails."""
    comp = (compliance_risk or "").strip().lower()
    if comp == "high":
        return "reject"
    dup = (duplicates_current or "").strip().lower()
    if "full duplicate" in dup or "redundant" in dup:
        return "reject"
    has_cost = any(c in f"{setup_cost} {monthly_cost}" for c in ("1", "2", "3", "4", "5", "6", "7", "8", "9")) and "$0" not in f"{setup_cost}{monthly_cost}".replace(" ", "")
    if has_cost or comp == "medium":
        return "test_later"
    if category in ("public_datasets", "lead_enrichment_tools", "email_verification_tools"):
        return "adopt_now"
    return "test_later"


def run_research_discovery(
    engine: Engine,
    *,
    tenant_id: str,
    query: str,
    category: str = "github_repos",
    allow_live_github: bool = True,
) -> list[dict[str, Any]]:
    """Discover candidate repositories/tools without installing anything or incurring spend."""
    q_clean = (query or "b2b lead enrichment").strip()
    cat = category if category in RESEARCH_CATEGORIES else "github_repos"
    candidates: list[dict[str, str]] = []

    if allow_live_github:
        try:
            with httpx.Client(timeout=8.0, headers={"Accept": "application/vnd.github+json", "User-Agent": "DenialsDoctorCRM-ResearchAgent"}) as client:
                r = client.get("https://api.github.com/search/repositories", params={"q": q_clean, "sort": "stars", "per_page": 3})
                if r.status_code == 200:
                    for item in (r.json().get("items") or [])[:3]:
                        candidates.append(
                            {
                                "name": item.get("full_name") or item.get("name") or "github-repo",
                                "source_url": item.get("html_url") or "",
                                "description": (item.get("description") or "")[:240],
                                "stars": str(item.get("stargazers_count") or 0),
                            }
                        )
        except Exception:
            pass

    if not candidates:
        candidates = [
            {
                "name": f"Evaluated Public Discovery Candidate ({q_clean[:40]})",
                "source_url": "https://npiregistry.cms.hhs.gov/api/",
                "description": "Public government/industry registry lookup candidate reviewed for manual research.",
                "stars": "0",
            }
        ]

    created: list[dict[str, Any]] = []
    with engine.begin() as conn:
        existing_names = {
            r[0].lower()
            for r in conn.execute(select(tool_registry.c.name).where(tool_registry.c.tenant_id == tenant_id)).all()
        }
        for c in candidates:
            if c["name"].lower() in existing_names:
                continue
            cls = classify_tool_entry(
                name=c["name"],
                category=cat,
                setup_cost="$0",
                monthly_cost="$0",
                compliance_risk="medium" if "scraping" in cat or "social" in cat else "low",
                duplicates_current="Needs overlap check against current adapters",
            )
            row = conn.execute(
                tool_registry.insert()
                .values(
                    tenant_id=tenant_id,
                    name=c["name"],
                    category=cat,
                    source_url=c["source_url"],
                    classification=cls,
                    gap_filled=c.get("description") or f"Research candidate for {q_clean}",
                    duplicates_current="Unchecked; compare with existing stack before approval",
                    setup_cost="$0",
                    monthly_cost="$0",
                    maintenance_risk="medium",
                    compliance_risk="medium" if "scraping" in cat else "low",
                    expected_improvement="Evaluated for manual research productivity; no install performed.",
                    approval_status="not_requested",
                    notes=f"Stars: {c.get('stars', '0')} | Triggered by Research Agent query '{q_clean}'.",
                )
                .returning(*tool_registry.c)
            ).mappings().first()
            rd = dict(row)
            if rd.get("created_at"):
                rd["created_at"] = rd["created_at"].isoformat()
            created.append(rd)
    return created


def add_tool_registry_item(
    engine: Engine,
    *,
    tenant_id: str,
    payload: dict[str, Any],
    requested_by: str,
) -> dict[str, Any]:
    name = str(payload.get("name") or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="Tool name is required.")
    cls = str(payload.get("classification") or "test_later").strip().lower()
    if cls not in ("adopt_now", "test_later", "reject"):
        raise HTTPException(status_code=400, detail="Classification must be adopt_now, test_later, or reject.")

    setup_cost = str(payload.get("setup_cost") or "$0").strip()
    monthly_cost = str(payload.get("monthly_cost") or "$0").strip()
    has_spend = any(d.isdigit() and d != "0" for d in f"{setup_cost}{monthly_cost}")

    with engine.begin() as conn:
        row = conn.execute(
            tool_registry.insert()
            .values(
                tenant_id=tenant_id,
                name=name,
                category=str(payload.get("category") or "apis").strip(),
                source_url=str(payload.get("source_url") or "").strip(),
                classification=cls,
                gap_filled=str(payload.get("gap_filled") or "").strip(),
                duplicates_current=str(payload.get("duplicates_current") or "").strip(),
                setup_cost=setup_cost,
                monthly_cost=monthly_cost,
                maintenance_risk=str(payload.get("maintenance_risk") or "medium").strip(),
                compliance_risk=str(payload.get("compliance_risk") or "low").strip(),
                expected_improvement=str(payload.get("expected_improvement") or "").strip(),
                approval_status="pending" if has_spend else "not_requested",
                notes=str(payload.get("notes") or "").strip(),
            )
            .returning(*tool_registry.c)
        ).mappings().first()
    rd = dict(row)
    if rd.get("created_at"):
        rd["created_at"] = rd["created_at"].isoformat()

    if has_spend:
        create_approval_request(
            engine,
            tenant_id=tenant_id,
            request_type=ApprovalType.PAID_TOOL.value,
            title=f"Approve paid tool evaluation: {name}",
            summary=f"Setup: {setup_cost} | Monthly: {monthly_cost} | Gap: {rd['gap_filled']}",
            payload={"tool_id": int(rd["id"]), "name": name, "setup_cost": setup_cost, "monthly_cost": monthly_cost},
            requested_by=requested_by,
        )
    return rd
