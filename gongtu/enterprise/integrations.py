"""Schema-bound simulated adapters and individually approved mock commands."""

import hashlib
import json
from typing import Literal
from uuid import uuid4

from fastapi import HTTPException, Request, Response
from pydantic import Field

from ..contracts import Contract, Identity, Remark
from ..workflow import Conflict
from .queue import encoded
from .security import REVIEW, WRITE, audit, utcnow

Provider = Literal["mes", "qms", "erp", "cmms", "feishu", "wecom"]
PROVIDERS = {
    "mes": ("MES", {"boardSn": "board_id", "workOrder": "work_order"}, "record_note"),
    "qms": ("QMS", {"qualityEvent": "event_id", "boardSn": "board_id"}, "analysis_note"),
    "erp": ("ERP", {"materialCode": "material_id", "lotCode": "lot"}, "material_note"),
    "cmms": ("EAM / CMMS", {"assetTag": "equipment_id", "maintenanceNo": "work_order"}, "maintenance_request"),
    "feishu": ("飞书", {"destinationRef": "destination"}, "notify"),
    "wecom": ("企业微信", {"destinationRef": "destination"}, "notify"),
}


class AdapterRecord(Contract):
    record: dict[Identity, Identity] = Field(min_length=1, max_length=8)


class MockCommand(AdapterRecord):
    request_key: Identity
    provider: Provider
    reason: Remark


class CommandReview(Contract):
    expected_revision: int = Field(ge=1, strict=True)
    note: Remark


class MockAdapter:
    def __init__(self, provider):
        self.provider = provider
        self.label, self.mapping, self.operation = PROVIDERS[provider]

    def map_record(self, record):
        if set(record) != self.mapping.keys():
            raise HTTPException(422, "适配器字段须匹配所选模拟接口")
        return {target: record[key] for key, target in self.mapping.items()}

    def receipt(self, ident, fingerprint):
        return {"mode": "simulated", "provider": self.provider, "command_id": ident,
                "receipt_id": f"mock-{self.provider}-{ident}", "accepted_fingerprint": fingerprint}


def attach_integrations(api, store, access):
    def get_command(db, actor, ident):
        row = db.execute("SELECT * FROM integration_commands WHERE id=?", (ident,)).fetchone()
        if not row or (row["owner"] != actor["username"] and actor["role"] not in REVIEW):
            raise KeyError(ident)
        value = dict(row)
        value["body"] = json.loads(row["body"])
        value["receipt"] = json.loads(row["receipt"]) if row["receipt"] else None
        value["mode"] = "simulated"
        return value

    @api.get("/integrations")
    def adapters(request: Request):
        actor = access.require(request)
        with store.connect() as db:
            commands = [dict(row) for row in db.execute(
                "SELECT id,provider,operation,state,revision,owner,created_at FROM integration_commands "
                "WHERE owner=? OR ? ORDER BY created_at DESC LIMIT 100", (actor["username"], actor["role"] in REVIEW)
            )]
        return {"mode": "simulated", "adapters": [
            {"id": key, "name": value[0], "mapping": value[1], "operation": value[2]} for key, value in PROVIDERS.items()
        ], "commands": commands}

    @api.post("/integrations/{provider}/map")
    def preview(request: Request, provider: Provider, body: AdapterRecord):
        access.require(request)
        return {"mode": "simulated", "normalized": MockAdapter(provider).map_record(body.record)}

    @api.post("/integrations/commands", status_code=201)
    def create(request: Request, response: Response, body: MockCommand):
        actor = access.require(request, WRITE)
        adapter = MockAdapter(body.provider)
        payload = encoded({"record": adapter.map_record(body.record), "reason": body.reason})
        digest = hashlib.sha256(payload.encode()).hexdigest()
        with store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            prior = db.execute("SELECT id,fingerprint,provider FROM integration_commands WHERE owner=? AND request_key=?",
                               (actor["username"], body.request_key)).fetchone()
            if prior:
                if (prior["fingerprint"], prior["provider"]) != (digest, body.provider):
                    raise Conflict("同一请求号的适配器或业务内容已有差异")
                response.status_code = 200
                return get_command(db, actor, prior["id"])
            ident = uuid4().hex
            db.execute("INSERT INTO integration_commands VALUES(?,?,?,?,?,?,?,'pending',1,NULL,NULL,?)", (
                ident, actor["username"], body.request_key, body.provider, adapter.operation, payload, digest, utcnow(),
            ))
            audit(db, actor["username"], "integration.requested", ident, {"mode": "simulated"})
            return get_command(db, actor, ident)

    @api.get("/integrations/commands/{ident}")
    def details(request: Request, ident: str):
        actor = access.require(request)
        with store.connect() as db:
            return get_command(db, actor, ident)

    @api.post("/integrations/commands/{ident}/approve")
    def approve(request: Request, ident: str, body: CommandReview):
        actor = access.require(request, REVIEW)
        with store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            value = get_command(db, actor, ident)
            if value["owner"] == actor["username"]:
                raise HTTPException(403, "申请人不能批准自己的业务命令")
            if value["state"] != "pending" or value["revision"] != body.expected_revision:
                raise Conflict("业务命令状态或版本已变化")
            db.execute("UPDATE integration_commands SET approved_by=?,state='approved',revision=revision+1 WHERE id=?",
                       (actor["username"], ident))
            audit(db, actor["username"], "integration.approved", ident, {"note": body.note})
            return get_command(db, actor, ident)

    @api.post("/integrations/commands/{ident}/dispatch")
    def dispatch(request: Request, ident: str, body: CommandReview):
        actor = access.require(request, ("admin",))
        with store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            value = get_command(db, actor, ident)
            if actor["username"] in {value["owner"], value["approved_by"]}:
                raise HTTPException(403, "模拟执行需独立于申请和审批人员")
            if value["state"] == "verified" and value["revision"] == body.expected_revision + 1:
                return value
            if value["state"] != "approved" or value["revision"] != body.expected_revision:
                raise Conflict("业务命令尚未获得有效审批或状态已变化")
            if hashlib.sha256(encoded(value["body"]).encode()).hexdigest() != value["fingerprint"]:
                raise Conflict("审批内容校验失败")
            receipt = MockAdapter(value["provider"]).receipt(ident, value["fingerprint"])
            if receipt["command_id"] != ident or receipt["accepted_fingerprint"] != value["fingerprint"]:
                raise Conflict("模拟回执与批准的命令不匹配")
            db.execute("UPDATE integration_commands SET receipt=?,state='verified',revision=revision+1 WHERE id=?",
                       (encoded(receipt), ident))
            audit(db, actor["username"], "integration.simulated_verified", ident, {"note": body.note})
            return get_command(db, actor, ident)
