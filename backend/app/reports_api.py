"""Report and audit-log endpoints. `reports.view` and `audit.view` are separate permissions; Dispatch has neither.
Each CSV download is recorded in the export log, which the audit-log viewer then shows."""

from fastapi import APIRouter, Depends, Query, Response

from . import reports
from . import services as svc
from .auth import User, require

router = APIRouter()

EXPORT_LIMIT = 5000  # rows in an audit-log CSV (the newest matching)


def _csv_response(text: str, name: str) -> Response:
    return Response(text, media_type="text/csv; charset=utf-8", headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.get("/api/reports/{name}")
async def report(
    name: str,
    date_from: str | None = Query(default=None, alias="from", max_length=10),
    date_to: str | None = Query(default=None, alias="to", max_length=10),
    division_id: int | None = None,
    area_id: int | None = None,
    priority: str | None = Query(default=None, max_length=10),
    format: str = Query(default="json", pattern="^(json|csv)$"),
    table: str | None = Query(default=None, max_length=40),
    user: User = Depends(require("reports.view")),
):
    f = reports.parse_filters(date_from, date_to, division_id, area_id, priority)
    built = reports.build(name, f, clinical=user.can("clinical.view"))
    if format == "json":
        return built
    text, rows = reports.to_csv(built, table)
    with svc._tx():
        reports.log_export(user.actor, name if table is None else f"{name}/{table}", f.public(), rows)  # the audit actor is the login
    return _csv_response(text, f"report-{name}-{f.date_from}-to-{f.date_to}.csv")


@router.get("/api/audit-log")
async def audit_log(
    date_from: str | None = Query(default=None, alias="from", max_length=10),
    date_to: str | None = Query(default=None, alias="to", max_length=10),
    actor: str | None = Query(default=None, max_length=80),
    type: str | None = Query(default=None, max_length=30),
    case_code: str | None = Query(default=None, max_length=40),
    page: int = Query(default=1, ge=1, le=10000),
    page_size: int = Query(default=50, ge=1, le=200),
    format: str = Query(default="json", pattern="^(json|csv)$"),
    user: User = Depends(require("audit.view")),
):
    clinical = user.can("clinical.view")
    if format == "json":
        return reports.audit_feed(date_from, date_to, actor, type or None, case_code or None, page, page_size, clinical)
    feed = reports.audit_feed(date_from, date_to, actor, type or None, case_code or None, 1, EXPORT_LIMIT, clinical)
    filters = {**feed["filters"], "actor": actor or None, "type": type or None, "case_code": case_code or None}
    with svc._tx():
        reports.log_export(user.actor, "audit_log", filters, len(feed["items"]))
    feed["filters"] = filters
    return _csv_response(reports.audit_csv(feed), f"audit-log-{feed['filters']['from']}-to-{feed['filters']['to']}.csv")
