"""Daily Reports, Combined Owner Report, PDF/CSV Exports, Employee Activity & Quality Flags."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel
from sqlalchemy import select

from src.api.helpers import get_tenant_id
from src.crm.auth import require_authenticated_user, require_owner_role
from src.crm.orchestrator import ApprovalType, create_approval_request
from src.crm.quality import audit_tenant_quality_checks
from src.crm.reports import (
    compute_combined_owner_report,
    compute_profile_daily_report,
    render_report_csv,
    render_report_pdf,
)
from src.db.schema import quality_flags

router = APIRouter(prefix="/api", tags=["reports_and_quality"])


class ResolveFlagRequest(BaseModel):
    resolution_note: str = "Reviewed and resolved"


class RequestReportDeliveryBody(BaseModel):
    channel: str = "email"  # email | telegram
    report_date: str = ""


@router.get("/reports/daily")
def api_profile_daily_report(
    request: Request,
    report_date: str = "",
    current_user: dict[str, Any] = Depends(require_authenticated_user),
) -> dict[str, Any]:
    tid = get_tenant_id(request)
    return compute_profile_daily_report(
        request.app.state.engine,
        tid,
        report_date=report_date or None,
        persist=True,
    )


@router.get("/reports/daily/export.csv")
def api_export_daily_csv(
    request: Request,
    report_date: str = "",
    current_user: dict[str, Any] = Depends(require_authenticated_user),
) -> Response:
    tid = get_tenant_id(request)
    rep = compute_profile_daily_report(request.app.state.engine, tid, report_date=report_date or None)
    data = render_report_csv(rep)
    fname = f"{tid}_daily_report_{rep['report_date']}.csv"
    return Response(
        content=data,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


@router.get("/reports/daily/export.pdf")
def api_export_daily_pdf(
    request: Request,
    report_date: str = "",
    current_user: dict[str, Any] = Depends(require_authenticated_user),
) -> Response:
    tid = get_tenant_id(request)
    rep = compute_profile_daily_report(request.app.state.engine, tid, report_date=report_date or None)
    data = render_report_pdf(rep)
    fname = f"{tid}_daily_report_{rep['report_date']}.pdf"
    return Response(
        content=data,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


@router.get("/reports/owner-combined")
def api_combined_owner_report(
    request: Request,
    report_date: str = "",
    current_user: dict[str, Any] = Depends(require_authenticated_user),
) -> dict[str, Any]:
    """Combined multi-profile summary strictly restricted to multi-profile Owner accounts."""
    if current_user.get("role") != "owner":
        raise HTTPException(status_code=403, detail="Only owners may view the Combined Owner Report.")
    allowed = current_user.get("allowed_tenants") or []
    if "*" not in allowed and not ({"denialsdoctor", "dharmasolutions"} <= set(allowed)):
        raise HTTPException(status_code=403, detail="Cross-profile owner permission required.")
    return compute_combined_owner_report(request.app.state.engine, report_date=report_date or None)


@router.post("/reports/daily/request-delivery")
def api_request_external_report_delivery(
    payload: RequestReportDeliveryBody,
    request: Request,
    current_user: dict[str, Any] = Depends(require_authenticated_user),
) -> dict[str, Any]:
    """External report delivery is disabled by default and requires explicit approval."""
    tid = get_tenant_id(request)
    req = create_approval_request(
        request.app.state.engine,
        tenant_id=tid,
        request_type=ApprovalType.EXTERNAL_REPORT_SEND.value,
        title=f"Approve sending daily report via {payload.channel}",
        summary=f"Optional external report delivery via {payload.channel} (disabled by default).",
        payload={"channel": payload.channel, "report_date": payload.report_date},
        requested_by=current_user.get("full_name") or current_user["email"],
    )
    return {"status": "approval_queued", "approval": req}


@router.get("/quality/flags")
def api_list_quality_flags(
    request: Request,
    status: str = "all",
    current_user: dict[str, Any] = Depends(require_authenticated_user),
) -> dict[str, Any]:
    tid = get_tenant_id(request)
    with request.app.state.engine.connect() as conn:
        q = select(quality_flags).where(quality_flags.c.tenant_id == tid).order_by(quality_flags.c.created_at.desc())
        if status in ("open", "resolved"):
            q = q.where(quality_flags.c.status == status)
        rows = [dict(r) for r in conn.execute(q).mappings()]
    for r in rows:
        for dk in ("created_at", "resolved_at"):
            if r.get(dk):
                r[dk] = r[dk].isoformat()
    return {"tenant_id": tid, "total": len(rows), "items": rows}


@router.post("/quality/audit")
def api_run_quality_audit(
    request: Request,
    current_user: dict[str, Any] = Depends(require_authenticated_user),
) -> dict[str, Any]:
    tid = get_tenant_id(request)
    created = audit_tenant_quality_checks(request.app.state.engine, tid)
    return {"status": "audited", "new_flags_created": len(created), "flags": created}


@router.post("/quality/flags/{flag_id}/resolve")
def api_resolve_quality_flag(
    flag_id: int,
    payload: ResolveFlagRequest,
    request: Request,
    current_user: dict[str, Any] = Depends(require_authenticated_user),
) -> dict[str, Any]:
    require_owner_role(current_user)
    tid = get_tenant_id(request)
    now = datetime.now(timezone.utc)
    with request.app.state.engine.begin() as conn:
        row = conn.execute(select(quality_flags).where(quality_flags.c.id == flag_id, quality_flags.c.tenant_id == tid)).mappings().first()
        if not row:
            raise HTTPException(status_code=404, detail="Quality flag not found in this profile.")
        conn.execute(
            quality_flags.update()
            .where(quality_flags.c.id == flag_id, quality_flags.c.tenant_id == tid)
            .values(status="resolved", resolution_note=payload.resolution_note.strip(), resolved_at=now)
        )
    return {"status": "resolved", "flag_id": flag_id}
