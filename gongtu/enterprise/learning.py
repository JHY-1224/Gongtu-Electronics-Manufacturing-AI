"""Candidate experience extraction from closed, explicitly evidenced records."""

import json
from typing import Literal
from uuid import uuid4

from fastapi import Request
from pydantic import Field

from ..contracts import Contract, Identity, Remark
from ..workflow import Conflict
from .knowledge import KnowledgeInput
from .security import REVIEW, WRITE, audit, utcnow
from .sources import Sources
from .traceability import fields


class CloseCase(Contract):
    inspection_id: Identity
    evidence_ref: Identity
    conclusion: Remark


class Candidate(Contract):
    source_kind: Literal["closed_quality_case", "confirmed_maintenance", "demo_quality_case", "demo_maintenance",
                         "retested_fault", "reviewed_process_anomaly"]
    source_id: Identity
    equipment_id: Identity | None = None
    title: Identity
    supporting: list[Remark] = Field(min_length=1, max_length=8)
    contrary: list[Remark] = Field(default_factory=list, max_length=8)
    unknown: list[Remark] = Field(min_length=1, max_length=8)
    process_ref: Identity | None = None
    confirmed_cause: Remark | None = None
    measures: list[Remark] = Field(default_factory=list, max_length=8)
    visibility: Literal["shared", "restricted"] = "shared"


class SearchCase(Contract):
    query: Remark
    expected_document_id: Identity


class Regression(Contract):
    cases: list[SearchCase] = Field(min_length=1, max_length=40)


def retest_evidence(db, traces, ident):
    found = db.execute("SELECT body FROM source_records WHERE source='mes' AND resource='retest-records' AND record_id=?",
                       (ident,)).fetchone()
    if not found:
        raise Conflict("找不到可转经验的复测原始记录")
    row = json.loads(found["body"])
    f = fields(row)
    criteria = {key: f[key] for key in ("sn", "board_id", "work_order")}
    products = Sources.rows(db, "mes", "products", **criteria)
    if len(products) != 1:
        raise Conflict("复测没有唯一的同板归属")
    data = traces._trace(db, products[0], None, None, traces.snapshot(db))
    retest = next((item for item in data["retests"] if item["source_record_id"] == ident), None)
    if not retest or f.get("result") not in {"pass", "fail"}:
        raise Conflict("须引用完成的同板同点复测")
    repair = next(item for item in data["repairs"] if item["source_record_id"] == f["repair_id"])
    case = next(item for item in data["quality_cases"] if item["source_record_id"] == fields(repair)["quality_case_id"])
    if fields(case).get("review") != "accepted":
        raise Conflict("复测对应的质量案例还未审核通过")
    inspection = next(item for item in data["inspections"] if item["source_record_id"] == fields(case)["inspection_id"])
    return {"retest": retest, "repair": repair, "case": case, "inspection": inspection}


def process_evidence(db, actor, ident):
    row = db.execute(
        "SELECT b.owner,i.body,i.result,r.revision,r.actor,r.decision,r.note,r.created_at "
        "FROM work_batches b JOIN work_items i ON i.batch_id=b.id JOIN diagnostic_reviews r ON r.batch_id=b.id "
        "WHERE b.id=? AND b.kind='diagnostic' AND i.state='succeeded' ORDER BY r.revision DESC LIMIT 1", (ident,),
    ).fetchone()
    if not row or (row["owner"] != actor["username"] and actor["role"] not in REVIEW):
        raise Conflict("找不到可访问且已经审阅的工艺异常")
    result = json.loads(row["result"])
    if row["decision"] != "accepted" or result.get("route") not in {"process", "quality", "joint"}:
        raise Conflict("须使用最新审核意见为已接受的工艺异常")
    return {"run_id": ident, "scope": json.loads(row["body"]), "sources": result["sources"],
            "facts": result["known_facts"], "observations": result["observations"],
            "human_review": {key: row[key] for key in ("revision", "actor", "note", "created_at")}}


def attach_learning(api, store, access, knowledge, traces):
    @api.post("/quality/cases/close", status_code=201)
    def close_case(request: Request, body: CloseCase):
        actor = access.require(request, REVIEW)
        with store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT body,evidence_hash FROM inspections WHERE id=?", (body.inspection_id,)).fetchone()
            if not row:
                raise KeyError(body.inspection_id)
            history = store._workflow_state(db, body.inspection_id)
            already = db.execute("SELECT id FROM quality_cases WHERE inspection_id=?", (body.inspection_id,)).fetchone()
            if already:
                raise Conflict("该检测事件已登记质量结案")
            if not history or history["state"] not in {"verified", "dismissed"}:
                raise Conflict("先在台账完成同点复测或人工排除")
            ident = uuid4().hex
            evidence = body.model_dump(mode="json") | {
                "inspection": json.loads(row["body"]), "original_sha256": row["evidence_hash"], "workflow": history,
            }
            db.execute("INSERT INTO quality_cases VALUES(?,?,?,?,?)",
                       (ident, body.inspection_id, json.dumps(evidence, ensure_ascii=False), actor["username"], utcnow()))
            audit(db, actor["username"], "quality.case_closed", ident, {"inspection_id": body.inspection_id})
            return {"case_id": ident, "evidence": evidence}

    @api.post("/learning", status_code=201)
    def propose(request: Request, body: Candidate):
        actor = access.require(request, WRITE)
        with store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if body.source_kind == "closed_quality_case":
                source = db.execute("SELECT * FROM quality_cases WHERE id=?", (body.source_id,)).fetchone()
                space = "quality"
                evidence = (json.loads(source["evidence"]) | {"closed_by": source["closed_by"],
                            "closed_at": source["closed_at"], "case_id": source["id"]}) if source else None
                if not evidence:
                    raise Conflict("质量结案不存在")
                evidence["steps"] = [dict(step) | {"body": json.loads(step["body"])} for step in db.execute(
                    "SELECT revision,step,body,created_at FROM inspection_workflow WHERE inspection_id=? ORDER BY revision",
                    (source["inspection_id"],),
                )]
            elif body.source_kind == "retested_fault":
                space = "faults"
                evidence = retest_evidence(db, traces, body.source_id)
                if body.equipment_id and body.equipment_id != fields(evidence["inspection"])["equipment_id"]:
                    raise Conflict("指定设备与复测前序检测的设备不一致")
            elif body.source_kind == "reviewed_process_anomaly":
                space = "quality"
                evidence = process_evidence(db, actor, body.source_id)
            elif body.source_kind in {"demo_quality_case", "demo_maintenance"}:
                quality = body.source_kind == "demo_quality_case"
                origin, resource = ("mes", "quality-cases") if quality else ("equipment", "maintenance")
                source = db.execute("SELECT body FROM source_records WHERE source=? AND resource=? AND record_id=?",
                                    (origin, resource, body.source_id)).fetchone()
                if not source:
                    raise Conflict("未找到已同步的演示来源")
                evidence = json.loads(source["body"])
                facts = evidence["fields"]
                if quality and (facts.get("state") != "closed" or facts.get("review") != "accepted"):
                    raise Conflict("演示质量案例须已结案且审核通过")
                if not quality and (facts.get("confirmed") is not True or facts.get("equipment_id") != body.equipment_id):
                    raise Conflict("演示维修回执须已确认且属于所选设备")
                space = "quality" if quality else "faults"
            else:
                source = db.execute("SELECT body,recorded_by,created_at FROM equipment_maintenance WHERE equipment_id=? AND work_order=?",
                                    (body.equipment_id, body.source_id)).fetchone()
                asset = db.execute("SELECT body FROM equipment WHERE id=?", (body.equipment_id,)).fetchone()
                if not source or not json.loads(source[0])["confirmed"]:
                    raise Conflict("需使用专业人员确认的维修回执")
                evidence = {"maintenance": json.loads(source["body"]), "equipment": json.loads(asset[0]),
                            "recorded_by": source["recorded_by"], "recorded_at": source["created_at"]}
                space = "faults"
            source_ref = f"{body.source_kind}/{body.source_id}"
            record = body.model_dump(mode="json") | {"source_evidence": evidence}
            content = json.dumps(record, ensure_ascii=False, indent=2)
            title = ("DEMO · " + body.title)[:100] if body.source_kind.startswith("demo_") else body.title
            raw_inspection = evidence.get("inspection") or {}
            inspection = raw_inspection.get("fields", raw_inspection)
            meta = KnowledgeInput(space=space, title=title, source_ref=source_ref, kind="experience",
                                  device_ref=body.equipment_id or inspection.get("equipment_id"),
                                  process_ref=body.process_ref or inspection.get("stage"), source_system=body.source_kind,
                                  equipment_model=evidence.get("equipment", {}).get("model"),
                                  factory_id=inspection.get("factory_id"), line_id=inspection.get("line_id"),
                                  product_sn=inspection.get("sn") or inspection.get("product_sn"),
                                  inspection_id=evidence.get("inspection_id"), visibility=body.visibility)
            parts = [("人工核对的证据", "\n".join(body.supporting)),
                     ("待确认与反证", "\n".join(body.unknown + body.contrary))]
            if body.confirmed_cause:
                parts.append(("拟发布的人工核对原因", body.confirmed_cause))
            if body.measures:
                parts.append(("拟发布的人工核对措施", "\n".join(body.measures)))
            if body.source_kind == "retested_fault":
                parts.append(("同板同点复测结果", fields(evidence["retest"])["result"]))
            ident, version, created = knowledge.upload(
                actor, meta, "candidate.json", content.encode(), parts,
                {"status": "ready", "method": "closed_evidence_snapshot"}, connection=db,
            )
            if not created:
                raise Conflict("相同的候选经验已登记")
            learning_id = uuid4().hex
            db.execute("INSERT INTO learning_records VALUES(?,?,?,?,?,?,?,?)", (
                learning_id, body.source_kind, body.source_id, ident, version, actor["username"], content, utcnow(),
            ))
            audit(db, actor["username"], "learning.proposed", learning_id, {"document_id": ident})
        return {"id": learning_id, "document": knowledge.details(actor, ident, version)}

    @api.post("/knowledge/evaluate", status_code=201)
    def regression(request: Request, body: Regression):
        actor = access.require(request, REVIEW)
        results = []
        for case in body.cases:
            ranked = knowledge.search(case.query, limit=5, actor=actor)
            positions = [i for i, hit in enumerate(ranked, 1) if hit["id"] == case.expected_document_id]
            results.append({"query": case.query, "expected_document_id": case.expected_document_id,
                            "rank": positions[0] if positions else None,
                            "released_versions": [{"id": item["id"], "version": item["version"]} for item in ranked]})
        report = {"id": uuid4().hex, "hit_at_5": sum(row["rank"] is not None for row in results),
                  "cases": results, "total": len(results)}
        with store.connect() as db:
            db.execute("INSERT INTO knowledge_regressions VALUES(?,?,?,?)",
                       (report["id"], actor["username"], json.dumps(report, ensure_ascii=False), utcnow()))
            audit(db, actor["username"], "knowledge.regression", report["id"], {"cases": len(results)})
        return report
