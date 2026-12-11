"""Document Library: isolated PDF/DOCX/TXT/CSV storage, text extraction, traceable claims & website parser."""
from __future__ import annotations

import csv
import hashlib
import io
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
from bs4 import BeautifulSoup
from fastapi import HTTPException
from sqlalchemy import Engine, select

from src.crm.orchestrator import ApprovalType, create_approval_request, guardrail_no_phi
from src.crm.tenancy import profile_storage_dirs
from src.db.schema import business_profiles, document_claims, profile_documents

ALLOWED_DOC_CATEGORIES = frozenset({
    "website_notes",
    "pitch_deck",
    "case_study",
    "faq",
    "sales_script",
    "competitor_list",
    "past_client_list",
    "other",
})
ALLOWED_DOC_EXTS = frozenset({".pdf", ".docx", ".txt", ".csv", ".md"})

_CLAIM_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("exclusion", re.compile(r"\b(exclud|avoid|do not target|competitor|too large|out of scope|reject)\b", re.I)),
    ("objection", re.compile(r"\b(objection|already have|in-house|too busy|send me|not interested|cost|price concern)\b", re.I)),
    ("angle", re.compile(r"\b(hook|opener|angle|script|pitch|reach out|subject line|call opening)\b", re.I)),
    ("proof", re.compile(r"\b(recovered|case study|client|%|days? of ar|denial rate|benchmark|roi|result)\b", re.I)),
    ("scoring", re.compile(r"\b(score|priority|urgent|backlog|hiring|signal|weight|high intent)\b", re.I)),
    ("icp", re.compile(r"\b(target|icp|ideal customer|specialty|industry|buyer|title|practice|company size|geography)\b", re.I)),
)


def _sanitize_filename(name: str) -> str:
    base = Path(name or "document.txt").name
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", base).strip("._")
    return safe or "document.txt"


def extract_text_and_segments(content: bytes, ext: str) -> tuple[str, list[tuple[str, str]]]:
    """Extract clean text and source locators (Page N / Row N / Block N) for PDF, DOCX, TXT, CSV."""
    clean_ext = (ext or "").lower()
    segments: list[tuple[str, str]] = []

    if clean_ext == ".pdf":
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(content))
        for idx, page in enumerate(reader.pages, start=1):
            txt = (page.extract_text() or "").strip()
            if txt:
                segments.append((f"Page {idx}", txt))
    elif clean_ext == ".docx":
        from docx import Document

        doc = Document(io.BytesIO(content))
        for idx, para in enumerate(doc.paragraphs, start=1):
            txt = (para.text or "").strip()
            if txt:
                segments.append((f"Paragraph {idx}", txt))
        for t_idx, tbl in enumerate(doc.tables, start=1):
            row_texts = []
            for row in tbl.rows:
                vals = [c.text.strip() for c in row.cells if c.text.strip()]
                if vals:
                    row_texts.append(" | ".join(vals))
            if row_texts:
                segments.append((f"Table {t_idx}", "\n".join(row_texts)))
    elif clean_ext == ".csv":
        decoded = content.decode("utf-8", errors="replace")
        reader = csv.reader(io.StringIO(decoded))
        for idx, row in enumerate(reader, start=1):
            joined = " | ".join(cell.strip() for cell in row if cell.strip())
            if joined:
                segments.append((f"Row {idx}", joined))
    else:
        decoded = content.decode("utf-8", errors="replace")
        for idx, block in enumerate(re.split(r"\r?\n\r?\n+", decoded), start=1):
            txt = block.strip()
            if txt:
                segments.append((f"Section {idx}", txt))

    full_text = "\n\n".join(f"[{loc}] {txt}" for loc, txt in segments)
    return full_text, segments


def extract_traceable_claims(segments: list[tuple[str, str]]) -> list[dict[str, str]]:
    """Extract factual ICP, scoring, exclusion, angle, objection, and proof claims linked to exact excerpts."""
    claims: list[dict[str, str]] = []
    seen: set[str] = set()
    for loc, block in segments:
        sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+|\r?\n+", block) if len(s.strip()) >= 20]
        for sent in sentences:
            if sent.lower() in seen:
                continue
            matched_type = ""
            for ctype, pat in _CLAIM_PATTERNS:
                if pat.search(sent):
                    matched_type = ctype
                    break
            if not matched_type:
                continue
            seen.add(sent.lower())
            claims.append(
                {
                    "claim_type": matched_type,
                    "claim_text": sent[:280],
                    "source_excerpt": sent[:400],
                    "source_locator": loc,
                }
            )
            if len(claims) >= 25:
                return claims
    # Fallback: preserve at least one summary line from the first non-empty block for traceability
    if not claims and segments:
        first_loc, first_block = segments[0]
        excerpt = first_block.strip()[:300]
        if excerpt:
            claims.append(
                {
                    "claim_type": "icp",
                    "claim_text": excerpt[:280],
                    "source_excerpt": excerpt,
                    "source_locator": first_loc,
                }
            )
    return claims


def save_profile_document(
    engine: Engine,
    *,
    tenant_id: str,
    filename: str,
    content: bytes,
    doc_category: str,
    mime_type: str,
    uploaded_by: str,
    notes: str = "",
    base_data_dir: Path | None = None,
) -> dict[str, Any]:
    """Store uploaded PDF/DOCX/TXT/CSV in profile-isolated directory and extract traceable claims."""
    safe_name = _sanitize_filename(filename)
    ext = Path(safe_name).suffix.lower() or ".txt"
    if ext not in ALLOWED_DOC_EXTS:
        raise HTTPException(
            status_code=400,
            detail="Unsupported document type. Allowed formats: PDF, DOCX, TXT, CSV, MD.",
        )
    cat = (doc_category or "other").strip().lower()
    if cat not in ALLOWED_DOC_CATEGORIES:
        cat = "other"
    if len(content) > 15 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="Document exceeds 15 MB limit.")

    full_text, segments = extract_text_and_segments(content, ext)
    guardrail_no_phi(full_text)
    sha = hashlib.sha256(content).hexdigest()
    dirs = profile_storage_dirs(tenant_id, base_data_dir=base_data_dir)
    dest_path = dirs["documents"] / f"{sha[:12]}_{safe_name}"
    dest_path.write_bytes(content)

    extracted_claims = extract_traceable_claims(segments)
    with engine.begin() as conn:
        doc_row = conn.execute(
            profile_documents.insert()
            .values(
                tenant_id=tenant_id,
                filename=safe_name,
                stored_path=str(dest_path),
                file_ext=ext.lstrip("."),
                mime_type=mime_type or "application/octet-stream",
                file_size=len(content),
                doc_category=cat,
                extracted_text=full_text[:50_000],
                sha256=sha,
                uploaded_by=uploaded_by,
                notes=notes.strip(),
            )
            .returning(*profile_documents.c)
        ).mappings().first()
        doc_d = dict(doc_row)

        saved_claims = []
        for cl in extracted_claims:
            cl_row = conn.execute(
                document_claims.insert()
                .values(
                    tenant_id=tenant_id,
                    document_id=doc_d["id"],
                    claim_type=cl["claim_type"],
                    claim_text=cl["claim_text"],
                    source_excerpt=cl["source_excerpt"],
                    source_locator=cl["source_locator"],
                    approved=False,
                )
                .returning(*document_claims.c)
            ).mappings().first()
            c_dict = dict(cl_row)
            c_dict["created_at"] = c_dict["created_at"].isoformat() if c_dict.get("created_at") else None
            saved_claims.append(c_dict)

    doc_d["created_at"] = doc_d["created_at"].isoformat() if doc_d.get("created_at") else None
    doc_d["claims"] = saved_claims
    return doc_d


def list_profile_documents(engine: Engine, tenant_id: str) -> list[dict[str, Any]]:
    with engine.connect() as conn:
        docs = [
            dict(r)
            for r in conn.execute(
                select(profile_documents)
                .where(profile_documents.c.tenant_id == tenant_id)
                .order_by(profile_documents.c.created_at.desc())
            ).mappings()
        ]
        claims = [
            dict(r)
            for r in conn.execute(
                select(document_claims)
                .where(document_claims.c.tenant_id == tenant_id)
                .order_by(document_claims.c.id.asc())
            ).mappings()
        ]

    claims_by_doc: dict[int, list[dict[str, Any]]] = {}
    for c in claims:
        if c.get("created_at"):
            c["created_at"] = c["created_at"].isoformat()
        claims_by_doc.setdefault(int(c["document_id"]), []).append(c)

    out = []
    for d in docs:
        if d.get("created_at"):
            d["created_at"] = d["created_at"].isoformat()
        d["preview"] = (d.get("extracted_text") or "")[:360]
        d["claims"] = claims_by_doc.get(int(d["id"]), [])
        out.append(d)
    return out


def analyze_business_website(url: str) -> dict[str, Any]:
    """Fetch public business website HTML locally to pre-fill suggested profile fields."""
    raw = (url or "").strip()
    if not raw.startswith(("http://", "https://")):
        raise HTTPException(status_code=400, detail="Website URL must start with https:// or http://")
    parsed = urlparse(raw)
    if not parsed.netloc or parsed.hostname in ("localhost", "127.0.0.1", "0.0.0.0"):
        raise HTTPException(status_code=400, detail="Public website URL required.")

    try:
        with httpx.Client(timeout=12.0, follow_redirects=True, headers={"User-Agent": "DenialsDoctorCRM-ProfileReader/1.0"}) as client:
            resp = client.get(raw)
        if resp.status_code >= 400:
            return {"status": "unreachable", "http_status": resp.status_code, "suggestions": {}}
        soup = BeautifulSoup(resp.text, "html.parser")
        title = (soup.title.string or "").strip() if soup.title and soup.title.string else ""
        meta_desc_el = soup.find("meta", attrs={"name": re.compile(r"^description$", re.I)})
        meta_desc = (meta_desc_el.get("content") or "").strip() if meta_desc_el else ""
        h1_texts = [h.get_text(" ", strip=True) for h in soup.find_all("h1")[:3] if h.get_text(strip=True)]
        h2_texts = [h.get_text(" ", strip=True) for h in soup.find_all("h2")[:8] if h.get_text(strip=True)]
        return {
            "status": "ok",
            "title": title,
            "meta_description": meta_desc,
            "headings": h1_texts + h2_texts,
            "suggestions": {
                "business_name": title.split("|")[0].split("-")[0].strip()[:120] if title else "",
                "offer": meta_desc or (h1_texts[0] if h1_texts else ""),
                "services": "; ".join(h2_texts[:5]),
            },
        }
    except Exception as exc:
        return {"status": "fetch_error", "error": str(exc), "suggestions": {}}


def propose_icp_from_docs(engine: Engine, *, tenant_id: str, requested_by: str) -> dict[str, Any]:
    """Build traceable ICP update proposal from business profile + uploaded docs and queue for Owner Approval."""
    with engine.connect() as conn:
        prof = conn.execute(select(business_profiles).where(business_profiles.c.tenant_id == tenant_id)).mappings().first()
        claims = [
            dict(r)
            for r in conn.execute(
                select(document_claims).where(document_claims.c.tenant_id == tenant_id).order_by(document_claims.c.id.asc())
            ).mappings()
        ]
    if not prof:
        raise HTTPException(status_code=404, detail="Business profile not found.")
    if prof["status"] != "active" and not (prof.get("offer") or "").strip() and not claims:
        raise HTTPException(
            status_code=400,
            detail=f"{prof['business_name']} needs business information or uploaded documents before generating an ICP.",
        )

    icp_claims = [c for c in claims if c["claim_type"] in ("icp", "scoring", "exclusion", "angle", "proof")]
    rules = {
        "target_customers": prof.get("target_customers") or "",
        "buyer_titles": prof.get("buyer_titles") or "",
        "exclusions": prof.get("exclusions") or "",
        "claim_count_considered": len(icp_claims),
        "derived_claims": [
            {"id": int(c["id"]), "type": c["claim_type"], "text": c["claim_text"], "locator": c["source_locator"]}
            for c in icp_claims[:12]
        ],
    }
    return create_approval_request(
        engine,
        tenant_id=tenant_id,
        request_type=ApprovalType.ICP_CHANGE.value,
        title=f"Approve ICP update from {len(icp_claims)} document claims",
        summary="Generated traceable ICP, scoring, and exclusion suggestions from profile and uploaded documents.",
        payload={"icp_rules": rules, "claim_ids": [int(c["id"]) for c in icp_claims]},
        requested_by=requested_by,
    )
