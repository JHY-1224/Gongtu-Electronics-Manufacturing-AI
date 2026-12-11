"""Workbench HTTP endpoints for source connections, evidence and scenarios."""

from typing import Annotated, Literal

from fastapi import Header, HTTPException, Query, Request, Response
from pydantic import Field
from starlette.concurrency import run_in_threadpool

from ..contracts import Contract, EventTime, Identity
from ..mock.api import VERSION
from ..mock.fixtures import DEMO
from .board_workflow import attach_board_workflow
from .scenarios import ScenarioInput
from .security import REVIEW, WRITE
from .source_adapters import FIELDS, POINT_UNITS, QUALITY, RESOURCES, Source


class SyncInput(Contract):
    as_of: EventTime | None = None


class MappingInput(Contract):
    expected_version: int = Field(ge=0, strict=True)
    aliases: dict[Identity, dict[Identity, Identity]] = Field(max_length=25)


class Delivery(Contract):
    delivery_id: Identity
    event: Literal["data_available"]
    emitted_at: EventTime


def check_window(since, until):
    if since and until and since > until:
        raise HTTPException(422, "开始时间晚于结束时间")


def attach_sources(api, access, sources, queue, scenarios):
    traces = scenarios.traces
    attach_board_workflow(api, access, traces, queue)

    @api.get("/connections")
    def connections(request: Request):
        access.require(request)
        return dict(DEMO, connections=sources.status())

    @api.get("/connections/mappings")
    def mappings(request: Request):
        access.require(request)
        return dict(DEMO, api_version=VERSION, resources=RESOURCES, measurement_units=POINT_UNITS,
                    quality_codes=QUALITY, active=sources.mappings(), identity_fields=["source_record_id", "event_time", "source_time"],
                    conversions={"mA → A": "divide by 1000", "°C → degC": "same numeric value"})

    @api.post("/connections/{source}/mappings")
    def set_mapping(request: Request, source: Source, body: MappingInput):
        actor = access.require(request, ("admin",))
        for resource, aliases in body.aliases.items():
            allowed = set(FIELDS.get(resource, ()))
            if resource.startswith("inspections/"):
                allowed.update(("sn", "board_id", "work_order", "line_id", "equipment_id", "stage", "side", "location",
                                "process_event_id", "station_id", "route_id", "batch", "machine_result", "measurement", "image"))
            if resource == "measurements":
                allowed.add("value")
            if (resource not in RESOURCES[source] or set(aliases) - allowed or len(set(aliases.values())) != len(aliases) or
                    any(raw != standard and raw in allowed for standard, raw in aliases.items())):
                raise HTTPException(422, "映射资源、标准字段或上游别名无效")
        return sources.configure_mapping(actor["username"], source, body.expected_version, body.aliases)

    @api.post("/connections/{source}/probe")
    def probe(request: Request, source: Source):
        access.require(request, WRITE)
        upstream = sources.adapter(source).feed(0, None)
        return dict(DEMO, source=source, state="online", dataset_revision=upstream["dataset_revision"])

    @api.get("/connections/sync-runs")
    def sync_runs(request: Request):
        access.require(request)
        return dict(DEMO, records=sources.runs())

    @api.get("/connections/logs")
    def logs(request: Request):
        access.require(request, REVIEW)
        return dict(DEMO, calls=sources.logs(), rejected=sources.rejects())

    @api.post("/connections/{source}/sync")
    def sync(request: Request, source: Source, body: SyncInput):
        actor = access.require(request, WRITE)
        return sources.sync(actor["username"], source, body.as_of)

    @api.post("/connections/{source}/webhooks", status_code=202)
    async def webhook(request: Request, source: Source, timestamp: Annotated[str, Header(alias="X-Gongtu-Timestamp")],
                      signature: Annotated[str, Header(alias="X-Gongtu-Signature")]):
        if int(request.headers["content-length"]) > 4096:
            raise HTTPException(413, "签名通知超过大小限制")
        return await run_in_threadpool(sources.webhook, source, timestamp, signature, await request.body(), Delivery)

    @api.get("/source-original/{source}/{record_id}")
    def original(request: Request, source: Source, record_id: Identity, resource: Identity):
        access.require(request)
        if resource not in RESOURCES[source]:
            raise HTTPException(422, "来源资源无效")
        return sources.raw(source, resource, record_id)

    @api.get("/source-image/{stage}/{record_id}")
    def image(request: Request, stage: Literal["aoi", "axi"], record_id: Identity, preview: bool = False):
        access.require(request)
        content, preview_bytes, fmt = sources.image(stage, record_id)
        if preview:
            content, fmt = preview_bytes, "PNG"
        mime = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp"}[fmt]
        return Response(content, media_type=mime, headers={"X-Data-Origin": "synthetic", "X-Environment": "demo",
                                                            "X-Is-Production": "false"})

    @api.get("/production/traceability")
    def trace(request: Request, sn: Identity | None = None, board_id: Identity | None = None,
              work_order: Identity | None = None, equipment_id: Identity | None = None,
              since: EventTime | None = None, until: EventTime | None = None,
              page: Annotated[int, Query(ge=1, le=1_000_000)] = 1,
              page_size: Annotated[int, Query(ge=1, le=25)] = 25,
              snapshot: Annotated[int | None, Query(ge=0, le=2**63-1)] = None):
        access.require(request)
        check_window(since, until)
        return traces.products(since, until, sn=sn, board_id=board_id, work_order=work_order, equipment_id=equipment_id,
                               page=page, page_size=page_size, snapshot=snapshot)

    @api.get("/gateway/equipment/{equipment_id}/history")
    def history(request: Request, equipment_id: Identity, since: EventTime | None = None,
                until: EventTime | None = None, code: Identity | None = None):
        access.require(request)
        check_window(since, until)
        report = traces.equipment(equipment_id, since, until, code)
        signals, risk = scenarios.assess(report["measurements"], report["alarms"], equipment_id)
        return report | {"risk": risk, "rule_version": scenarios.rules["version"],
                         "rule_observations": signals["observations"], "rule_missing": signals["missing"]}

    @api.post("/diagnostic-scenarios", status_code=202)
    def scenario(request: Request, response: Response, body: ScenarioInput):
        actor = access.require(request, WRITE)
        ident, created = queue.enqueue(actor, "diagnostic", body.question[:100], body.request_key,
                                       [body.model_dump(mode="json")])
        if not created:
            response.status_code = 200
        return queue.get(actor, ident)
