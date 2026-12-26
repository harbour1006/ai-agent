"""8E admin insights: usage, reports, reconciliation, snapshots and audit reads."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError

from app.api.admin import forbidden, missing, no_store
from app.api.admin.reads import Reader
from app.api.admin.writes import _token
from app.api.auth import require_csrf
from app.api.auth.sessions import authenticated
from app.core import catalog, insights, report_scope
from app.core.admin_operations import AdminOperations
from app.core.errors import GatewayError
from app.core.invitations import lock_admin
from app.core.reconciliation_run import execute_upload, review
from app.core.upstream_balance import estimate_balance, record_snapshot
from app.core.upstream_detail import InputError, load_day_upload
from app.db.models import (
    AuditEvent,
    ReconciliationFinding,
    ReconciliationRun,
    UpstreamBalanceSnapshot,
)


async def _database_guard():
    try:
        yield
    except SQLAlchemyError:
        raise GatewayError(
            503, "数据暂不可用，请稍后核查", "server_error", "insights_unavailable"
        ) from None


router = APIRouter(prefix="/api/admin", dependencies=[Depends(no_store), Depends(_database_guard)])
MAX_TOTAL = 32 * 1024 * 1024
MAX_PAGE = 8 * 1024 * 1024
MAX_MANIFEST = 64 * 1024
MAX_PAGES = 2000
MAX_RECORDS = 100_000


class Paging(BaseModel):
    model_config = ConfigDict(extra="ignore")
    page: int = Field(1, ge=1, le=1_000_000)
    page_size: int = Field(20, ge=1, le=100)


class RangeQuery(Paging):
    date_from: date | None = None
    date_to: date | None = None


class UsageQuery(RangeQuery):
    customer_id: UUID | None = None
    key_id: UUID | None = None
    model: str | None = Field(None, max_length=200)
    outcome: str | None = Field(None, max_length=40)
    usage_source: Literal["upstream", "estimated", "none"] | None = None
    estimated: bool | None = None
    needs_reconcile: bool | None = None
    request_id: str | None = Field(None, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")


class ReportQuery(RangeQuery):
    customer_id: UUID | None = None
    model: str | None = Field(None, max_length=200)


class RunQuery(RangeQuery):
    status: Literal["completed", "incomplete", "failed"] | None = None


class UploadBody(BaseModel):
    source_confirmed: bool = Field(default=False, strict=True)
    model_config = ConfigDict(extra="forbid")
    date: date
    manifest: str
    pages: dict[str, str]

    @field_validator("manifest")
    @classmethod
    def nonempty_manifest(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("manifest is empty")
        return value


class FindingReview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    conclusion: Literal["follow_up", "no_adjustment"]
    reason: str = Field(min_length=1, max_length=160)


class SnapshotBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    account: str = "default"
    amount: str = Field(pattern=r"^[0-9]{1,13}(\.[0-9]{1,6})?$")
    observed_at: datetime | None = None


class AuditQuery(RangeQuery):
    action: str | None = Field(None, max_length=64)
    object_type: str | None = Field(None, max_length=64)
    object_id: str | None = Field(None, max_length=200)
    operator: str | None = Field(None, max_length=200)
    result: str | None = Field(None, max_length=32)


def page_result(params, total: int, items: list, **extra) -> dict:
    return {
        "items": items,
        "total": total,
        **extra,
        "page": params.page,
        "page_size": params.page_size,
    }


@router.get("/usage")
async def usage(
    request: Request,
    actor: Reader,
    params: Annotated[UsageQuery, Query()],
):
    insights.check_usage_filters(actor, key_id=params.key_id, request_id=params.request_id)
    interval = insights.resolve_range(params.date_from, params.date_to)
    filters = insights.Filters(
        range_=interval,
        customer_id=params.customer_id,
        key_id=params.key_id,
        model=params.model,
        outcome=params.outcome,
        usage_source=params.usage_source,
        estimated=params.estimated,
        needs_reconcile=params.needs_reconcile,
        request_id=params.request_id,
    )
    async with request.app.state.sessions() as db:
        result = await insights.list_usage(
            db, actor, filters, page=params.page, page_size=params.page_size
        )
    result.update(
        date_from=interval.start_date.isoformat(),
        date_to=interval.end_date.isoformat(),
        generated_at=datetime.now(UTC).isoformat(),
    )
    return result


@router.get("/usage/{usage_id}")
async def usage_detail(request: Request, actor: Reader, usage_id: UUID):
    async with request.app.state.sessions() as db:
        item = await insights.usage_detail(db, actor, usage_id)
    if item is None:
        raise missing()
    return item


@router.get("/reports/operations")
async def operations_report(
    request: Request, actor: Reader, params: Annotated[ReportQuery, Query()]
):
    interval = insights.resolve_range(params.date_from, params.date_to)
    settings = request.app.state.proxy.settings
    async with request.app.state.sessions() as db:
        return await insights.operations_report(
            db,
            actor,
            interval,
            customer_id=params.customer_id,
            model=params.model,
            billing_effective_at=getattr(settings, "billing_effective_at", None),
        )


def _run_item(run: ReconciliationRun, actor) -> dict:
    summary = run.summary or {}
    item = {
        "id": run.id,
        "date": insights.utc(run.period_start).astimezone(insights.BEIJING).date().isoformat(),
        "period_start": insights.dstr(run.period_start),
        "period_end": insights.dstr(run.period_end),
        "status": run.status,
        "previous_run_id": run.previous_run_id,
        "rules_version": run.rules_version,
        "started_at": insights.dstr(run.started_at),
        "finished_at": insights.dstr(run.finished_at),
        "summary": (
            {k: v for k, v in summary.items() if k != "keys"}
            if actor.role == "finance" and actor.reports_open
            else summary
        )
        if actor.role != "operator"
        else insights.redact_run_summary(summary),
    }
    if actor.role != "operator":
        item.update(
            environment=run.environment,
            source_scope=run.source_scope,
            source_digest=run.source_digest,
        )
    return item


@router.get("/reconciliation/runs")
async def reconciliation_runs(
    request: Request, actor: Reader, params: Annotated[RunQuery, Query()]
):
    interval = insights.resolve_range(params.date_from, params.date_to)
    settings = request.app.state.proxy.settings
    env = insights.web_environment(settings)
    query = select(ReconciliationRun).where(
        *report_scope.batches(ReconciliationRun.id),
        ReconciliationRun.environment == env,
        ReconciliationRun.period_start >= interval.start,
        ReconciliationRun.period_start < interval.end,
    )
    if params.status:
        query = query.where(ReconciliationRun.status == params.status)
    async with request.app.state.sessions() as db:
        total = await db.scalar(select(func.count()).select_from(query.order_by(None).subquery()))
        rows = (
            await db.scalars(
                query.order_by(ReconciliationRun.started_at.desc(), ReconciliationRun.id.desc())
                .offset((params.page - 1) * params.page_size)
                .limit(params.page_size)
            )
        ).all()
    return page_result(
        params,
        total or 0,
        [_run_item(r, actor) for r in rows],
        date_from=interval.start_date.isoformat(),
        date_to=interval.end_date.isoformat(),
    )


@router.get("/reconciliation/runs/{run_id}")
async def reconciliation_run_detail(request: Request, actor: Reader, run_id: UUID):
    settings = request.app.state.proxy.settings
    env = insights.web_environment(settings)
    async with request.app.state.sessions() as db:
        run = await db.scalar(
            select(ReconciliationRun).where(
                *report_scope.batches(ReconciliationRun.id), ReconciliationRun.id == run_id
            )
        )
        if not run or run.environment != env:
            raise missing()
        result = _run_item(run, actor)
        if actor.role == "operator":
            rows = (
                await db.execute(
                    select(
                        ReconciliationFinding.finding_type,
                        ReconciliationFinding.severity,
                        func.count(ReconciliationFinding.id),
                    )
                    .join(ReconciliationRun)
                    .where(
                        ReconciliationFinding.run_id == run.id,
                        ReconciliationRun.environment == env,
                    )
                    .group_by(ReconciliationFinding.finding_type, ReconciliationFinding.severity)
                    .order_by(ReconciliationFinding.severity, ReconciliationFinding.finding_type)
                )
            ).all()
            result["finding_types"] = [{"type": t, "severity": s, "count": n} for t, s, n in rows]
            result["findings"] = []
            return result
        findings = (
            await db.scalars(
                select(ReconciliationFinding)
                .where(ReconciliationFinding.run_id == run.id)
                .order_by(ReconciliationFinding.created_at, ReconciliationFinding.id)
            )
        ).all()
        finding_ids = [str(f.id) for f in findings]
        reviews = []
        if finding_ids:
            reviews = (
                await db.scalars(
                    select(AuditEvent)
                    .where(
                        AuditEvent.identity_scope == str(actor.tenant_id),
                        AuditEvent.action == "reconcile.review",
                        AuditEvent.object_id.in_(finding_ids),
                    )
                    .order_by(AuditEvent.created_at, AuditEvent.id)
                )
            ).all()
        by_finding: dict[str, list[dict]] = {}
        for review_event in reviews:
            details = review_event.details or {}
            if details.get("run_id") not in (None, str(run.id)):
                continue
            by_finding.setdefault(review_event.object_id, []).append(
                {
                    "id": review_event.id,
                    "at": insights.dstr(review_event.created_at),
                    "operator": review_event.operator,
                    "reason": details.get("reason"),
                    "conclusion": details.get("conclusion"),
                    "source": details.get("source"),
                }
            )
        result["findings"] = [
            {
                "id": f.id,
                "type": f.finding_type,
                "severity": f.severity,
                "request_id": f.request_id,
                "upstream_request_id": f.upstream_request_id,
                "customer_id": f.customer_id,
                **(
                    {"key_id": f.key_id}
                    if actor.role != "finance" or not actor.reports_open
                    else {}
                ),
                "model": f.model,
                "details": f.details,
                "created_at": insights.dstr(f.created_at),
                "reviews": by_finding.get(str(f.id), []),
                "review": (by_finding[str(f.id)][-1] if by_finding.get(str(f.id)) else None),
            }
            for f in findings
        ]
        return result


def _check_upload_limits(body: UploadBody) -> None:
    try:
        manifest_bytes = len(body.manifest.encode("utf-8"))
        page_bytes = [len(v.encode("utf-8")) for v in body.pages.values()]
    except UnicodeEncodeError:
        raise GatewayError(
            400, "日账文件编码无效", "invalid_request_error", "invalid_export"
        ) from None
    if manifest_bytes > MAX_MANIFEST:
        raise GatewayError(413, "清单文件超过大小限制", "invalid_request_error", "upload_too_large")
    if len(body.pages) > MAX_PAGES:
        raise GatewayError(
            413, "分页数量超过限制", "invalid_request_error", "upload_too_many_pages"
        )
    if any(size > MAX_PAGE for size in page_bytes):
        raise GatewayError(413, "单页文件超过大小限制", "invalid_request_error", "upload_too_large")
    if any(len(name) > 255 for name in body.pages):
        raise GatewayError(400, "分页文件名无效", "invalid_request_error", "invalid_export")
    if manifest_bytes + sum(page_bytes) > MAX_TOTAL:
        raise GatewayError(
            413, "上传文件总大小超过限制", "invalid_request_error", "upload_too_large"
        )


def reauthorize(request, actor):
    async def recheck(db):
        current, _, _ = await authenticated(request, db)
        if (
            current.id != actor.id
            or current.tenant_id != actor.tenant_id
            or current.role not in ("finance", "super_admin")
        ):
            raise forbidden()

    return recheck


@router.post("/reconciliation/upload")
async def upload_reconciliation(request: Request, body: UploadBody):
    require_csrf(request)
    settings = request.app.state.proxy.settings
    async with request.app.state.sessions.begin() as db:
        await lock_admin(db)
        actor, _, _ = await authenticated(request, db)
        if actor.role not in ("super_admin", "finance"):
            raise forbidden()
    _token(request)  # require an idempotency header for browser retries
    if actor.reports_open and not body.source_confirmed:
        raise GatewayError(
            400, "请确认本租户采购账号与完整日账来源", "invalid_request_error", "source_required"
        )
    _check_upload_limits(body)
    try:
        rows, source = load_day_upload(body.date, body.manifest, body.pages)
    except InputError as exc:
        raise GatewayError(
            400, "日账文件校验失败：" + str(exc), "invalid_request_error", "invalid_export"
        ) from None
    if len(rows) > MAX_RECORDS:
        raise GatewayError(413, "单日记录数量超过限制", "invalid_request_error", "upload_too_large")
    sessions = request.app.state.sessions
    ops = insights.operations_settings(settings)
    ops.recheck = reauthorize(request, actor)
    try:
        result = await execute_upload(sessions, ops, body.date, str(actor.id), rows, source)
        if actor.role == "finance" and actor.reports_open:
            result = {
                **result,
                "summary": {k: v for k, v in result["summary"].items() if k != "keys"},
            }
        return result
    except (SQLAlchemyError, OSError, TimeoutError):
        raise GatewayError(
            503, "对账执行暂不可用，请稍后重试", "server_error", "reconciliation_unavailable"
        ) from None


@router.post("/reconciliation/findings/{finding_id}/review")
async def review_finding(request: Request, body: FindingReview, finding_id: UUID):
    require_csrf(request)
    settings = request.app.state.proxy.settings
    async with request.app.state.sessions.begin() as db:
        await lock_admin(db)
        actor, _, _ = await authenticated(request, db)
        if actor.role not in ("super_admin", "finance"):
            raise forbidden()
    env = insights.web_environment(settings)
    try:
        return await review(
            request.app.state.sessions,
            finding_id,
            env,
            str(actor.id),
            body.reason,
            body.conclusion,
            source="web",
            recheck=reauthorize(request, actor) if actor.reports_open else None,
        )
    except ValueError as exc:
        if str(exc) == "unknown finding":
            raise missing() from None
        raise GatewayError(
            400, "复核原因或结论无效", "invalid_request_error", "invalid_review"
        ) from None


def _configured_accounts(settings) -> set[str]:
    if settings.model_config_source == "database":
        return {catalog.ACCOUNT}
    return {m.upstream_account for m in settings.models or []}


def _snapshot_item(snapshot: UpstreamBalanceSnapshot) -> dict:
    return {
        "id": snapshot.id,
        "account": snapshot.account,
        "balance": insights.amount6(snapshot.balance_micro),
        "observed_at": insights.dstr(snapshot.observed_at),
        "operator": snapshot.operator,
        "created_at": insights.dstr(snapshot.created_at),
    }


@router.get("/upstream-balances")
async def upstream_balances(request: Request, actor: Reader, account: str = "default"):
    if not insights.financial(actor):
        raise forbidden()
    settings = request.app.state.proxy.settings
    if account not in _configured_accounts(settings):
        raise GatewayError(400, "上游账号未配置", "invalid_request_error", "invalid_account")
    as_of = datetime.now(UTC)
    async with request.app.state.sessions() as db:
        snapshots = (
            await db.scalars(
                select(UpstreamBalanceSnapshot)
                .where(
                    *report_scope.snapshots(UpstreamBalanceSnapshot.id),
                    UpstreamBalanceSnapshot.account == account,
                )
                .order_by(
                    UpstreamBalanceSnapshot.observed_at.desc(),
                    UpstreamBalanceSnapshot.created_at.desc(),
                    UpstreamBalanceSnapshot.id.desc(),
                )
                .limit(200)
            )
        ).all()
        estimate = await estimate_balance(db, account, as_of)
    usage = estimate.usage
    notes = [
        "非官方实时余额，仅为基于人工快照与本地估算成本的参考值。",
        "仅计已核实采购归属的消耗，不含未知历史和站外调用，分时价格未确认。"
        if actor.reports_open
        else "假设历史调用均归属该上游账号，未计站外调用，价格档位未确认。",
        "充值或校准后请录入新快照；旧快照不会修改或删除。",
    ]
    if estimate.observed_at is None:
        notes.append(
            "暂无快照，仅报告已核实归属的历史估算消耗。"
            if actor.reports_open
            else "暂无快照，仅报告全部历史估算消耗。"
        )
    if usage.missing_cost:
        notes.append("存在缺失成本记录，估算剩余金额仅扣除已知成本。")
    return {
        "account": account,
        "generated_at": insights.dstr(as_of),
        "mock_enabled": settings.mock_payment_enabled,
        "snapshots": [_snapshot_item(s) for s in snapshots],
        "estimate": {
            "as_of": insights.dstr(estimate.as_of),
            "observed_at": insights.dstr(estimate.observed_at),
            "balance": (
                None if estimate.balance_micro is None else insights.amount6(estimate.balance_micro)
            ),
            "consumed": insights.money8(usage.known_cost),
            "remaining": (None if estimate.remaining is None else f"{estimate.remaining:.8f}"),
            "usage": {
                "requests": usage.requests,
                "estimated": usage.estimated,
                "pending_review": usage.pending_review,
                "missing_cost": usage.missing_cost,
                "prompt_tokens": usage.prompt_tokens,
                "cached_tokens": usage.cached_tokens,
                "completion_tokens": usage.completion_tokens,
            },
            "notes": notes,
        },
    }


@router.post("/upstream-balances")
async def record_upstream_balance(request: Request, body: SnapshotBody):
    require_csrf(request)
    settings = request.app.state.proxy.settings
    amount_micro = int(Decimal(body.amount) * 1_000_000)
    if not 0 <= amount_micro < 2**63:
        raise GatewayError(400, "金额超出范围", "invalid_request_error", "invalid_amount")
    now = datetime.now(UTC)
    observed_at = body.observed_at or now
    if observed_at.utcoffset() is None:
        raise GatewayError(400, "观测时间必须包含时区", "invalid_request_error", "invalid_time")
    if observed_at > now:
        if observed_at - now > timedelta(seconds=60):
            raise GatewayError(
                400, "观测时间不能晚于当前时间", "invalid_request_error", "invalid_time"
            )
        # Browser clock skew: use the server observation instant.
        observed_at = now
    token = _token(request)
    try:
        async with request.app.state.sessions.begin() as db:
            await lock_admin(db)
            actor, _, _ = await authenticated(request, db)
            if actor.role not in ("super_admin", "finance"):
                raise forbidden()
            if body.account not in _configured_accounts(settings):
                raise GatewayError(
                    400, "上游账号未配置", "invalid_request_error", "invalid_account"
                )
            payload = {
                "account": body.account,
                "amount_micro": amount_micro,
                "observed_at": (
                    None
                    if body.observed_at is None
                    else body.observed_at.astimezone(UTC).isoformat()
                ),
            }
            ops = AdminOperations(db, actor, [])
            record = await ops._submission("upstream.snapshot", token, payload)
            if record.resource_id:
                snapshot = await db.scalar(
                    select(UpstreamBalanceSnapshot).where(
                        *report_scope.snapshots(UpstreamBalanceSnapshot.id),
                        UpstreamBalanceSnapshot.id == record.resource_id,
                    )
                )
                if snapshot is None:
                    raise GatewayError(
                        409,
                        "原回执不存在，请重新加载",
                        "invalid_request_error",
                        "snapshot_replay_failed",
                    )
                return {"snapshot": _snapshot_item(snapshot), "replayed": True}
            snapshot_id = await record_snapshot(
                db, body.account, amount_micro, observed_at, str(actor.id), source="web"
            )
            record.resource_id = snapshot_id
            db.add(record)
            snapshot = await db.get(UpstreamBalanceSnapshot, snapshot_id)
            return {"snapshot": _snapshot_item(snapshot), "replayed": False}
    except ValueError:
        raise GatewayError(
            400, "余额或观测时间无效，请检查金额与时间", "invalid_request_error", "invalid_snapshot"
        ) from None
    except SQLAlchemyError:
        raise GatewayError(
            503, "余额快照暂不可用，请稍后重试", "server_error", "snapshot_unavailable"
        ) from None


@router.get("/audit")
async def audit(request: Request, actor: Reader, params: Annotated[AuditQuery, Query()]):
    if actor.role not in ("super_admin", "finance"):
        raise forbidden()
    interval = insights.resolve_range(params.date_from, params.date_to)
    query = select(AuditEvent).where(
        AuditEvent.identity_scope == str(actor.tenant_id),
        AuditEvent.created_at >= interval.start,
        AuditEvent.created_at < interval.end,
    )
    if params.action:
        query = query.where(AuditEvent.action == params.action)
    if params.object_type:
        query = query.where(AuditEvent.object_type == params.object_type)
    if params.object_id:
        query = query.where(AuditEvent.object_id == params.object_id)
    if params.operator:
        query = query.where(AuditEvent.operator == params.operator)
    if params.result:
        query = query.where(AuditEvent.result == params.result)
    if actor.role == "finance":
        query = query.where(AuditEvent.action.in_(insights.FINANCIAL_AUDIT_ACTIONS))
    async with request.app.state.sessions() as db:
        total = await db.scalar(select(func.count()).select_from(query.order_by(None).subquery()))
        rows = (
            await db.scalars(
                query.order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc())
                .offset((params.page - 1) * params.page_size)
                .limit(params.page_size)
            )
        ).all()
    return page_result(
        params,
        total or 0,
        [insights.audit_item(e, actor) for e in rows],
        date_from=interval.start_date.isoformat(),
        date_to=interval.end_date.isoformat(),
    )
