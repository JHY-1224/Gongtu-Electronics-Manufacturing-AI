"""Versioned read-only REST and deterministic replay for two independent sources."""

import base64
import hmac
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import Field
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.exceptions import HTTPException as StarletteHTTPException

from ..contracts import Contract, EventTime, Identity
from .fixtures import COMPANY, DEMO, GATEWAY, MES, generate

VERSION = "1.0"
bearer = HTTPBearer(auto_error=False)


class Demo(Contract):
    data_origin: Literal["synthetic"] = "synthetic"
    environment: Literal["demo"] = "demo"
    is_production: Literal[False] = False


class WireRecord(Demo):
    source_record_id: Identity
    resource: Identity
    event_time: EventTime
    source_time: EventTime
    fields: dict[str, Any]


class Change(WireRecord):
    cursor: int = Field(gt=0)


class Envelope(Demo):
    api_version: str = VERSION
    dataset_revision: Identity


class Page(Envelope):
    total: int
    page: int
    page_size: int
    records: list[WireRecord]


class ErrorBody(Contract):
    code: str
    message: str


class ErrorEnvelope(Envelope):
    error: ErrorBody


class Feed(Envelope):
    next_cursor: int
    has_more: bool
    records: list[Change]


class Filters(Contract):
    since: EventTime | None = None
    until: EventTime | None = None
    as_of: EventTime | None = None
    sn: Identity | None = None
    board_id: Identity | None = None
    work_order: Identity | None = None
    equipment_id: Identity | None = None
    line_id: Identity | None = None
    code: Identity | None = None
    record_id: Identity | None = None
    stage: Identity | None = None
    factory_id: Identity | None = None
    batch: Identity | None = None
    station_id: Identity | None = None
    workshop_id: Identity | None = None
    route_id: Identity | None = None
    model_id: Identity | None = None
    material_lot: Identity | None = None
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=50, ge=1, le=100)


def create_service(service, read_token, replay_token, *, dataset=None):
    if service not in {"mes", "equipment"}:
        raise ValueError("Unknown mock service")
    if not read_token or not replay_token or read_token == replay_token:
        raise ValueError("需要不同的只读令牌和回放令牌")
    resources = MES if service == "mes" else GATEWAY
    raw = generate() if dataset is None else dataset
    meta = dict(DEMO, api_version=VERSION, dataset_revision=raw["dataset_revision"])
    tables = {key: [WireRecord.model_validate(row) for row in raw["records"][key]] for key in resources}
    entries = sorted((row for rows in tables.values() for row in rows), key=lambda row: row.source_time)
    feed = [Change(**row.model_dump(), cursor=index) for index, row in enumerate(entries, 1)]
    app = FastAPI(title=f"DEMO · {COMPANY} · {'Mock MES' if service == 'mes' else 'Mock Equipment Gateway'}",
                  version=VERSION, description="SYNTHETIC DEMO · 非生产。使用 Authorization: Bearer 令牌。",
                  responses={code: {"model": ErrorEnvelope} for code in (401, 403, 404, 422)})
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "[::1]"])

    def matches(candidate, expected):
        return hmac.compare_digest(candidate.encode(), expected.encode())

    def authorized(credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]):
        token = credentials.credentials if credentials else ""
        if matches(token, replay_token):
            return "replay"
        if matches(token, read_token):
            return "read"
        raise HTTPException(401, "需要有效的演示 API 令牌", headers={"WWW-Authenticate": "Bearer"})

    def error(status, message, headers=None):
        code = {401: "unauthorized", 403: "forbidden", 404: "not_found", 422: "invalid_request"}.get(status, "api_error")
        return JSONResponse(meta | {"error": {"code": code, "message": message}}, status_code=status, headers=headers)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(_request, exc):
        return error(exc.status_code, exc.detail, exc.headers)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(_request, _exc):
        return error(422, "查询字段无效，时间须含时区，分页须在规定范围内")

    @app.get("/", response_class=HTMLResponse, include_in_schema=False)
    def index():
        name = "Mock MES" if service == "mes" else "Mock Equipment Gateway"
        return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>DEMO · {name}</title>
        <style>body{{font:16px system-ui;max-width:42rem;margin:6rem auto;padding:1.5rem;color:#172d25}}
        strong{{display:inline-block;background:#fff0bf;padding:.5rem .75rem;color:#4e3700}}
        a{{color:#175742}}li{{margin:.7rem 0}}</style><main>
        <strong>DEMO · 合成数据</strong><h1>{name}</h1><p>{COMPANY} · PCBA / SMT / EMS</p>
        <ul><li><a href="/docs">API 文档与授权控制台</a></li><li><a href="/openapi.json">OpenAPI 合同</a></li>
        <li><a href="/health">服务状态与数据版本</a></li></ul></main></html>"""

    @app.get("/health")
    def status():
        return meta | {"service": service, "status": "ok", "company": COMPANY}

    def page(resource, filters):
        if filters.since and filters.until and filters.since > filters.until:
            raise HTTPException(422, "开始时间晚于结束时间")
        keys = filters.model_dump(exclude_none=True, exclude={"page", "page_size", "since", "until", "as_of"})
        rows = []
        for row in tables[resource]:
            if ((filters.since and row.event_time < filters.since) or
                    (filters.until and row.event_time > filters.until) or
                    (filters.as_of and row.source_time > filters.as_of)):
                continue
            fields = row.fields | {"record_id": row.source_record_id, "code": row.fields.get("measurement_code", row.fields.get("code"))}
            if all(fields.get(key) == value for key, value in keys.items()):
                rows.append(row)
        rows.sort(key=lambda row: (row.event_time, row.source_record_id))
        offset = (filters.page - 1) * filters.page_size
        return meta | {"records": rows[offset:offset + filters.page_size], "total": len(rows),
                       "page": filters.page, "page_size": filters.page_size}

    def collection(resource):
        def list_records(filters: Annotated[Filters, Query()], _role=Depends(authorized)):
            return page(resource, filters)
        return list_records

    for resource in resources:
        app.add_api_route(f"/api/v1/{resource}", collection(resource), methods=["GET"], response_model=Page,
                          name=f"list_{resource.replace('/', '_').replace('-', '_')}")

    @app.get("/api/v1/changes", response_model=Feed)
    def changes(cursor: Annotated[int, Query(ge=0)] = 0, limit: Annotated[int, Query(ge=1, le=100)] = 50,
                as_of: EventTime | None = None, role=Depends(authorized)):
        if as_of and role != "replay":
            raise HTTPException(403, "控制回放时间需要 replay 权限")
        if cursor > len(feed):
            raise HTTPException(422, "游标超出当前数据集")
        available = [row for row in feed[cursor:cursor + limit + 1] if not as_of or row.source_time <= as_of]
        rows = available[:limit]
        return meta | {"records": rows, "next_cursor": rows[-1].cursor if rows else cursor, "has_more": len(available) > limit}

    if service == "mes":
        @app.get("/api/v1/products/{sn}", response_model=WireRecord)
        def product(sn: Identity, _role=Depends(authorized)):
            matches = page("products", Filters(sn=sn))["records"]
            if not matches:
                raise HTTPException(404, "产品 SN 不存在")
            return matches[0]

        @app.get("/api/v1/traceability/{sn}")
        def traceability(sn: Identity, filters: Annotated[Filters, Query()], _role=Depends(authorized)):
            item = product(sn)
            if filters.sn and filters.sn != sn:
                raise HTTPException(422, "产品 SN 查询条件冲突")
            selected = filters.model_copy(update={"sn": sn})
            related = [resource for resource in resources if resource.startswith("inspections/") or
                       resource in {"production-events", "quality-cases", "repair-records", "retest-records"}]
            p = item.fields
            joins = {
                "work-orders": page("work-orders", Filters(work_order=p["work_order"])),
                "process-routes": page("process-routes", Filters(route_id=p["route_id"])),
                "models": page("models", Filters(model_id=p["model_id"])),
                "bom": page("bom", Filters(model_id=p["model_id"])),
                "material-lots": [row for lot in p["material_lots"]
                                  for row in page("material-lots", Filters(material_lot=lot))["records"]],
            }
            return meta | {"product": item, "related": {resource: page(resource, selected) for resource in related}, **joins}

        @app.get("/api/v1/artifacts/{ident}", responses={200: {"content": {"image/png": {}}}})
        def artifact(ident: Identity, _role=Depends(authorized)):
            saved = raw["images"].get(ident)
            if not saved:
                raise HTTPException(404, "检测原件不存在")
            return Response(base64.b64decode(saved, validate=True), media_type="image/png",
                            headers={"X-Data-Origin": "synthetic", "X-Environment": "demo", "X-Is-Production": "false"})
    else:
        app.add_api_route("/api/v1/measurements/history", collection("measurements"), methods=["GET"], response_model=Page,
                          name="measurement_history")

        @app.get("/api/v1/equipment/{ident}/history", response_model=Page)
        def equipment_history(ident: Identity, filters: Annotated[Filters, Query()], _role=Depends(authorized)):
            if filters.equipment_id and ident != filters.equipment_id:
                raise HTTPException(422, "设备查询条件冲突")
            if not any(row.source_record_id == ident for row in tables["equipment"]):
                raise HTTPException(404, "设备不存在")
            return page("measurements", filters.model_copy(update={"equipment_id": ident}))

    return app
