"""Knowledge intake, supervisor workload, and structured equipment records."""

import hashlib
import json
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from fastapi import File, Form, HTTPException, Query, Request, Response, UploadFile
from pydantic import Field, model_validator

from ..contracts import Contract, EventTime, Identity, Remark
from .equipment import Operations
from .files import FORMATS
from .industrial_images import DailyBatch, ImageInput, ImageReview, ImageType, MAX_INDUSTRIAL_IMAGE, PromoteImage
from .knowledge import KnowledgeInput, Space
from .queue import encoded
from .security import REVIEW, WRITE, audit
from .source_adapters import utc
from .sources import Sources


class TimeWindow(Contract):
    since: EventTime | None = None
    until: EventTime | None = None

    @model_validator(mode="after")
    def ordered(self):
        if self.since and self.until and self.since > self.until:
            raise ValueError("开始时间不能晚于结束时间")
        return self


class MediaFilters(TimeWindow):
    factory_id: Identity | None = None
    line_id: Identity | None = None
    equipment_id: Identity | None = None
    equipment_model: Identity | None = None
    product_sn: Identity | None = None
    process_code: Identity | None = None
    source_system: Identity | None = None
    board_id: Identity | None = None
    work_order_id: Identity | None = None
    image_type: ImageType | None = None
    review_state: Literal["awaiting_review", "confirmed", "rejected", "needs_evidence"] | None = None


class SearchFilters(TimeWindow):
    q: Annotated[str, Field(min_length=1, max_length=600)]
    space: Space | None = None
    mode: Literal["hybrid", "full_text", "keyword", "vector"] = "hybrid"
    device_ref: Identity | None = None
    equipment_model: Identity | None = None
    manufacturer: Identity | None = None
    process_ref: Identity | None = None
    factory_id: Identity | None = None
    line_id: Identity | None = None
    product_sn: Identity | None = None
    source_ref: Remark | None = None
    source_system: Identity | None = None
    source_version: Identity | None = None
    version: int | None = Field(default=None, ge=1)
    alarm_code: Identity | None = None
    kind: Literal["document", "inspection_report", "maintenance_order", "experience", "visual_case", "alarm_card"] | None = None
    limit: int = Field(default=6, ge=1, le=30)


class EquipmentQuery(Contract):
    kind: Literal["alarm", "telemetry", "status"]
    since: EventTime
    until: EventTime
    equipment_id: Identity | None = None
    equipment_model: Identity | None = None
    factory_id: Identity | None = None
    line_id: Identity | None = None
    code: Identity | None = None
    source: Literal["all", "ledger", "gateway"] = "all"

    @model_validator(mode="after")
    def ordered(self):
        if self.until < self.since or self.until - self.since > timedelta(days=31):
            raise ValueError("查询时间窗须有序且最多 31 天")
        if not any((self.equipment_id, self.equipment_model, self.factory_id, self.line_id)):
            raise ValueError("请选择至少一个设备、型号、工厂或产线范围")
        return self


class AlarmCard(Contract):
    title: Identity
    equipment_model: Identity
    manufacturer: Identity | None = None
    alarm_code: Identity
    description: Remark
    trigger: Remark
    possible_causes: list[Remark] = Field(min_length=1, max_length=10)
    checks: list[Remark] = Field(min_length=1, max_length=15)
    manual_document_id: Identity
    manual_version: int = Field(ge=1, strict=True)
    manual_locator: Identity
    applicable_version: Identity
    document_id: Identity | None = None
    visibility: Literal["shared", "restricted"] = "shared"


class MESBatchRequest(Contract):
    request_key: Identity
    capture_day: date
    factory_id: Identity | None = None
    line_id: Identity | None = None


def mes_image(row):
    item = row["fields"]
    asset = item.get("image")
    if not asset:
        return None
    return ImageInput(
        image_id=asset["original_ref"], factory_id=item["factory_id"], line_id=item["line_id"],
        equipment_id=item["equipment_id"], product_sn=item["sn"], board_id=item["board_id"],
        work_order_id=item["work_order"], process_code=item["stage"], source_system="mes",
        source_record_id=row["source_record_id"], capture_time=row["event_time"],
        image_type=item["stage"], original_sha256=asset["sha256"],
    )


def structured_events(store, filters):
    ts = (utc(filters.since), utc(filters.until))
    ledger, inbound = [], []
    with store.connect() as db:
        db.execute("BEGIN")
        if filters.source in ("all", "ledger") and filters.kind != "status":
            table = "alarm_events" if filters.kind == "alarm" else "equipment_samples"
            args = list(ts)
            sql = f"SELECT e.* FROM {table} e JOIN equipment a ON a.id=e.equipment_id WHERE e.occurred_at BETWEEN ? AND ?"
            for key, value in (("model", filters.equipment_model), ("factory", filters.factory_id), ("line", filters.line_id)):
                if value:
                    sql += " AND json_extract(a.body,?)=?"
                    args.extend((f"$.{key}", value))
            if filters.equipment_id:
                sql += " AND e.equipment_id=?"
                args.append(filters.equipment_id)
            if filters.code:
                sql += " AND json_extract(e.body,'$.alarm_code')=?" if filters.kind == "alarm" else " AND e.point_id=?"
                args.append(filters.code)
            rows = db.execute(sql + " ORDER BY e.occurred_at DESC LIMIT 201", args).fetchall()
            ledger = [(Operations._alarm(db, row["id"]) if filters.kind == "alarm" else
                       json.loads(row["body"]) | {"source": row["source"], "occurred_at": row["occurred_at"]}) |
                      {"registry": "ledger"} for row in rows]
        if filters.source in ("all", "gateway"):
            resource = {"alarm": "alarms", "telemetry": "measurements", "status": "equipment/status"}[filters.kind]
            code_field = {"alarm": "code", "telemetry": "measurement_code", "status": "state"}[filters.kind]
            args = [resource, *ts]
            sql = ("SELECT e.body,a.body AS asset FROM source_records e JOIN source_records a ON a.source='equipment' "
                   "AND a.resource='equipment' AND json_extract(a.body,'$.fields.equipment_id')="
                   "json_extract(e.body,'$.fields.equipment_id') "
                   "WHERE e.source='equipment' AND e.resource=? AND e.event_time BETWEEN ? AND ?")
            for alias, key, value in (("a", "model", filters.equipment_model), ("a", "factory_id", filters.factory_id),
                                      ("a", "line_id", filters.line_id), ("e", "equipment_id", filters.equipment_id),
                                      ("e", code_field, filters.code)):
                if value:
                    sql += f" AND json_extract({alias}.body,?)=?"
                    args.extend((f"$.fields.{key}", value))
            rows = db.execute(sql + " ORDER BY e.event_time DESC LIMIT 201", args).fetchall()
            inbound = [json.loads(row["body"]) | {"registry": "gateway"} for row in rows]
    records = sorted(ledger + inbound, key=lambda row: row.get("occurred_at") or row["event_time"], reverse=True)
    return {"records": records[:200], "truncated": len(records) > 200, "mode": "structured"}


def workload(knowledge, images, actor):
    batches = images.batches(actor)
    with knowledge.store.connect() as db:
        db.execute("BEGIN")
        matches = db.execute(
            "SELECT v.document_id,v.version,d.title,v.state,v.processing,w.state AS job_state,w.error,w.batch_id "
            "FROM knowledge_versions v JOIN knowledge_documents d ON d.id=v.document_id "
            "LEFT JOIN knowledge_parse_jobs p ON p.document_id=v.document_id AND p.version=v.version "
            "LEFT JOIN work_items w ON w.batch_id=p.batch_id "
            "WHERE (d.owner=? OR ?) AND v.state IN ('draft','approved') ORDER BY v.created_at DESC",
            (actor["username"], actor["role"] in REVIEW),
        )
        documents = [dict(row) | {"processing": json.loads(row["processing"])["status"]} for row in matches]
        image_counts = {row["state"]: row["count"] for row in db.execute(
            "SELECT w.state,count(*) AS count FROM industrial_images g JOIN work_items w ON w.batch_id=g.job_id "
            "WHERE (g.owner=? OR ?) GROUP BY w.state", (actor["username"], actor["role"] in REVIEW),
        )}
        awaiting_images = db.execute(
            "SELECT count(*) FROM industrial_images g JOIN work_items w ON w.batch_id=g.job_id "
            "WHERE (g.owner=? OR ?) AND w.state='succeeded' AND NOT EXISTS "
            "(SELECT 1 FROM industrial_image_reviews r WHERE r.image_id=g.id)", (actor["username"], actor["role"] in REVIEW),
        ).fetchone()[0]
    attention = [row for row in documents if row["job_state"] == "failed" or row["processing"] == "failed"]
    return {
        "batches": batches, "unreceived": sum(row["expected"] - row["uploaded"] for row in batches),
        "image_counts": image_counts, "images_awaiting_review": awaiting_images,
        "documents_awaiting_review": sum(row["processing"] == "ready" and row["state"] == "draft" for row in documents),
        "documents_awaiting_publication": sum(row["state"] == "approved" for row in documents),
        "document_failures": len(attention), "attention_documents": attention[:20],
        "pending_documents": [row for row in documents if row["processing"] == "ready"][:30],
    }


def attach_center(api, access, knowledge, queue, documents, images, sources, read_upload, parse_contract, filename_of):
    store = queue.store

    @api.get("/knowledge/search")
    def search(request: Request, body: Annotated[SearchFilters, Query()]):
        actor = access.require(request)
        filters = body.model_dump(exclude={"q", "space", "mode", "limit"}, exclude_none=True)
        return {"results": knowledge.search(body.q, body.space, body.limit, actor=actor, mode=body.mode, filters=filters)}

    @api.get("/knowledge-center/summary")
    def summary(request: Request):
        return workload(knowledge, images, access.require(request))

    @api.post("/knowledge-center/documents", status_code=202)
    def submit_document(request: Request, response: Response, metadata: Annotated[str, Form(max_length=9000)],
                        file: Annotated[UploadFile, File()]):
        actor = access.require(request, WRITE)
        body = parse_contract(KnowledgeInput, metadata)
        filename = filename_of(file)
        if Path(filename).suffix.lower() not in FORMATS:
            raise HTTPException(422, "不支持该文档格式")
        result, created = documents.submit(actor, body, filename, read_upload(file, 8 * 1024**2))
        if not created:
            response.status_code = 200
        return result

    @api.get("/knowledge-center/visual-batches")
    def batch_list(request: Request, day: date | None = None):
        return {"batches": images.batches(access.require(request), day.isoformat() if day else None)}

    @api.post("/knowledge-center/visual-batches", status_code=201)
    def batch_start(request: Request, response: Response, body: DailyBatch):
        batch, created = images.start_batch(access.require(request, WRITE), body)
        if not created:
            response.status_code = 200
        return batch

    @api.post("/knowledge-center/visual-batches/mes", status_code=201)
    def mes_batch(request: Request, response: Response, body: MESBatchRequest):
        actor = access.require(request, WRITE)
        zone = ZoneInfo("Asia/Shanghai")
        since = datetime.combine(body.capture_day, time.min, tzinfo=zone)
        until = since + timedelta(days=1, microseconds=-1)
        criteria = {key: value for key, value in body.model_dump(include={"factory_id", "line_id"}).items() if value}
        with store.connect() as db:
            db.execute("BEGIN")
            rows = [item for resource in ("inspections/aoi", "inspections/axi") for row in
                    Sources.rows(db, "mes", resource, since=since, until=until, **criteria)
                    if (item := mes_image(row))]
        if not rows:
            raise HTTPException(404, "选定日期及范围暂无已同步的 AOI/AXI 原件引用")
        if len(rows) > 250:
            raise HTTPException(422, "选定范围超过 250 张，请按工厂或产线缩小范围")
        rows = [item.model_copy(update={"capture_time": item.capture_time.astimezone(zone)}) for item in rows]
        key = hashlib.sha256(encoded([body.model_dump(mode="json"), [row.manifest() for row in rows]]).encode()).hexdigest()
        batch, created = images.start_batch(actor, DailyBatch(
            request_key="mes-" + key, title=f"MES 采集 {body.capture_day}", capture_day=body.capture_day, images=rows,
        ))
        if not created:
            response.status_code = 200
        return batch

    @api.get("/knowledge-center/visual-batches/{ident}")
    def batch(request: Request, ident: Identity):
        return images.batch(access.require(request), ident)

    @api.post("/knowledge-center/visual-batches/{ident}/items/{position}", status_code=202)
    def upload_image(request: Request, response: Response, ident: Identity, position: int, file: Annotated[UploadFile, File()]):
        actor = access.require(request, WRITE)
        receipt, created = images.upload(actor, ident, position, read_upload(file, MAX_INDUSTRIAL_IMAGE))
        if not created:
            response.status_code = 200
        return receipt

    @api.post("/knowledge-center/visual-batches/{ident}/items/{position}/from-mes", status_code=202)
    def pull_image(request: Request, response: Response, ident: Identity, position: int):
        actor = access.require(request, WRITE)
        with store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            batch = images.batch_row(db, actor, ident)
            manifest = json.loads(batch["manifest"])
            if not 1 <= position <= len(manifest):
                raise HTTPException(404, "该位置不在批次清单")
            item = manifest[position - 1]
            archived = db.execute("SELECT image_id FROM industrial_image_batch_entries WHERE batch_id=? AND position=?",
                                  (ident, position)).fetchone()
            if archived:
                response.status_code = 200
                return {"id": archived["image_id"], "original_sha256": item["original_sha256"], "position": position}
            if item["source_system"] != "mes" or item["image_type"] not in {"AOI", "AXI"}:
                raise HTTPException(422, "此位置须通过本地原件上传")
            stage = item["image_type"].lower()
            source = db.execute("SELECT body FROM source_records WHERE source='mes' AND resource=? AND record_id=?",
                                ("inspections/" + stage, item["source_record_id"])).fetchone()
            exact = mes_image(json.loads(source["body"])) if source else None
            if not exact or exact.manifest() != item:
                raise HTTPException(409, "清单和已同步来源的产品及原件身份不一致")
            prior = db.execute(
                "SELECT id,owner,metadata FROM industrial_images WHERE source_system=? AND source_record_id=? AND image_id=?",
                exact.source_key,
            ).fetchone()
            if prior:
                if prior["owner"] != batch["owner"] or json.loads(prior["metadata"]) != item:
                    raise HTTPException(409, "该原件身份已归档，请核对既有档案")
                db.execute("INSERT INTO industrial_image_batch_entries VALUES(?,?,?)", (ident, position, prior["id"]))
                audit(db, actor["username"], "knowledge.image_received", prior["id"],
                      {"batch_id": ident, "position": position, "sha256": item["original_sha256"], "reused": True})
                return {"id": prior["id"], "original_sha256": item["original_sha256"], "position": position}
        raw, _, _ = sources.image(stage, item["source_record_id"])
        receipt, created = images.upload(actor, ident, position, raw)
        if not created:
            response.status_code = 200
        return receipt

    @api.get("/knowledge-center/images")
    def catalog(request: Request, filters: Annotated[MediaFilters, Query()]):
        return {"images": images.catalog(access.require(request), filters.model_dump(exclude_none=True))}

    @api.post("/knowledge-center/images/appearance")
    def appearance(request: Request, filters: Annotated[MediaFilters, Query()], file: Annotated[UploadFile, File()]):
        actor = access.require(request)
        raw = read_upload(file, MAX_INDUSTRIAL_IMAGE)
        return {"results": images.catalog(actor, filters.model_dump(exclude_none=True), raw, limit=10)}

    @api.get("/knowledge-center/images/{ident}")
    def image(request: Request, ident: Identity):
        return images.details(access.require(request), ident)

    @api.get("/knowledge-center/images/{ident}/original")
    def original(request: Request, ident: Identity, preview: bool = False):
        data, mime, digest = images.original(access.require(request), ident, preview)
        headers = {"X-Original-SHA256": digest}
        if not preview:
            headers["Content-Disposition"] = f'attachment; filename="{digest}.{mime.split("/")[1]}"'
        return Response(data, media_type=mime, headers=headers)

    @api.post("/knowledge-center/images/{ident}/reviews", status_code=201)
    def review_image(request: Request, response: Response, ident: Identity, body: ImageReview):
        revision, created = images.review(access.require(request, REVIEW), ident, body)
        if not created:
            response.status_code = 200
        return {"revision": revision}

    @api.post("/knowledge-center/images/{ident}/cases", status_code=201)
    def case_from_image(request: Request, response: Response, ident: Identity, body: PromoteImage):
        result, created = images.promote(access.require(request, WRITE), ident, body)
        if not created:
            response.status_code = 200
        return result

    @api.post("/knowledge-center/alarm-cards", status_code=201)
    def create_alarm_card(request: Request, response: Response, body: AlarmCard):
        actor = access.require(request, WRITE)
        with store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            manual = knowledge._document(db, body.manual_document_id)
            row = knowledge._version(db, manual["id"], body.manual_version)
            knowledge._visible_version(actor, manual, row)
            metadata = json.loads(row["metadata"])
            if (row["state"] != "published" or manual["active_version"] != row["version"] or
                    metadata["kind"] not in {"document", "maintenance_order"}):
                raise HTTPException(422, "来源须为当前已发布的手册或维护文档")
            if body.manufacturer and (
                metadata.get("manufacturer"), metadata.get("equipment_model"), metadata.get("source_version")
            ) != (body.manufacturer, body.equipment_model, body.applicable_version):
                raise HTTPException(422, "专属报警卡须绑定原手册登记的厂家、型号及适用版本")
            locator = db.execute("SELECT locator,text FROM knowledge_chunks WHERE document_id=? AND version=? AND locator=?",
                                 (manual["id"], row["version"], body.manual_locator)).fetchone()
            if not locator:
                raise HTTPException(422, "该版本没有对应的原文位置")
            if metadata.get("visibility") == "restricted" and body.visibility != "restricted":
                raise HTTPException(403, "受限手册只能生成受限报警卡")
            citation = {"document_id": manual["id"], "version": row["version"],
                        "locator": body.manual_locator, "sha256": row["sha256"], "source_ref": row["source_ref"],
                        "excerpt": locator["text"]}
            item = KnowledgeInput(
                space="faults", title=body.title, source_ref=manual["title"], document_id=body.document_id,
                equipment_model=body.equipment_model, manufacturer=body.manufacturer, alarm_code=body.alarm_code,
                source_version=body.applicable_version,
                visibility=body.visibility, kind="alarm_card",
            )
            content = encoded(body.model_dump(mode="json", exclude={"document_id"}) | {"manual": citation})
            parts = [
                ("报警说明", f"{body.equipment_model} {body.alarm_code} {body.description}"),
                ("触发条件", body.trigger), ("待核原因", "\n".join(body.possible_causes)),
                ("排查步骤", "\n".join(body.checks)),
                ("来源手册", f"{manual['title']} v{row['version']} {body.manual_locator} · 适用 {body.applicable_version}"),
            ]
            ident, version, created = knowledge.upload(actor, item, "alarm-card.json", content.encode(), parts,
                                                        {"status": "ready", "method": "alarm_card", "manual": citation}, connection=db)
        if not created:
            response.status_code = 200
        return knowledge.details(actor, ident, version)

    @api.get("/knowledge-center/equipment-events")
    def events(request: Request, filters: Annotated[EquipmentQuery, Query()]):
        access.require(request)
        return structured_events(store, filters)

    @api.get("/knowledge-center/activity")
    def activity(request: Request):
        actor = access.require(request)
        with store.connect() as db:
            return {"records": [dict(row) | {"detail": json.loads(row["detail"])} for row in db.execute(
                "SELECT * FROM enterprise_audit WHERE (action LIKE 'knowledge.%' OR action='learning.proposed') "
                "AND (actor=? OR ?) ORDER BY sequence DESC LIMIT 100", (actor["username"], actor["role"] in REVIEW),
            )]}
