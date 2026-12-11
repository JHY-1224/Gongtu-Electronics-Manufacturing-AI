"""Exact board evidence, disposition links and append-only joint report revisions."""

import json
from datetime import datetime, timedelta
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import HTTPException, Query, Request, Response

from ..contracts import Contract, Identity, Remark, Stage
from ..mock.fixtures import DEMO
from ..workflow import Conflict
from .evidence_work import attach_evidence_work, details as coordination_details
from .queue import encoded
from .scenarios import ScenarioInput
from .security import WRITE, audit, utcnow
from .sources import Sources
from .traceability import STAGES, fields


class Board(Contract):
    work_order_id: Identity
    product_sn: Identity
    board_id: Identity

    @property
    def criteria(self):
        return dict(work_order=self.work_order_id, sn=self.product_sn, board_id=self.board_id)

    @property
    def key(self):
        return self.work_order_id, self.product_sn, self.board_id


class BoardContext(Board):
    diagnostic_run_id: Identity | None = None


class EvidenceRequest(BoardContext):
    stage: Stage
    note: Remark


class CaseLink(BoardContext):
    case_source: Literal["mes", "ledger"]
    case_id: Identity


def available(rows):
    return "available" if rows else "not_found"


def evidence_key(row):
    return row["source"], row["resource"], row["source_record_id"]


def reference(row):
    source, resource, ident = evidence_key(row)
    return dict(source=source, resource=resource, id=ident, stage=fields(row).get("stage"),
                event_time=row["event_time"], updated_at=row["source_time"])


def trace_records(trace):
    for name in ("product", "order", "route", "bom"):
        if trace[name]:
            yield trace[name]
    for name in ("materials", "events", "inspections", "quality_cases", "repairs", "retests"):
        yield from trace[name]


class BoardWorkflow:
    def __init__(self, traces, queue):
        self.traces, self.queue, self.store = traces, queue, queue.store

    @staticmethod
    def product(db, board, snapshot):
        rows = Sources.rows(db, "mes", "products", snapshot=snapshot, **board.criteria)
        if not rows:
            raise HTTPException(404, "未找到与工单、SN 和板号完全一致的产品")
        if len(rows) > 1:
            raise Conflict("相同工单、SN 和板号对应多条产品事实，需先核对来源")
        return rows[0]

    def run(self, db, actor, board, run_id):
        try:
            batch = self.queue._batch(db, actor, run_id)
        except KeyError as error:
            raise HTTPException(404, "未找到可访问的诊断任务") from error
        row = db.execute(
            "SELECT i.body,i.result,i.updated_at,q.snapshot FROM work_items i "
            "LEFT JOIN diagnostic_query_runs q ON q.item_id=i.id "
            "WHERE i.batch_id=? AND i.position=1 AND i.state='succeeded'", (run_id,),
        ).fetchone()
        if batch["kind"] != "diagnostic" or not row or row["snapshot"] is None:
            raise Conflict("当前任务没有可追溯的联合诊断报告")
        result = json.loads(row["result"])
        if result.get("route") != "joint":
            raise Conflict("当前任务没有可追溯的联合诊断报告")
        # 0.5.1 reports may omit the work order in coverage or omit coverage for a single SN.
        if not any(fact["type"] == "products" and all(fact["data"].get(k) == v for k, v in board.criteria.items())
                   for fact in result["known_facts"]):
            raise HTTPException(404, "该工单、SN 和板号组合未包含在此报告中")
        return batch, ScenarioInput.model_validate_json(row["body"]), row["snapshot"], row["updated_at"]

    def changes(self, db, board, before, snapshot, task):
        prior = self.product(db, board, before)
        trace = self.traces._trace(db, prior, task.since, task.until, before)
        recorded = {evidence_key(row) for row in trace_records(trace)}
        # Retests may occur after the original report window. Keep the scenario's 31-day bound.
        proposed_limit = max(task.until, task.since + timedelta(days=31))
        current = self.traces._trace(db, self.product(db, board, snapshot), task.since, None, snapshot)
        additions = [reference(row) for row in trace_records(current) if evidence_key(row) not in recorded]
        additions.sort(key=lambda row: (row["updated_at"], row["resource"], row["id"]))
        eligible = [row for row in additions if datetime.fromisoformat(row["event_time"]) <= proposed_limit]
        until = max([task.until, *(datetime.fromisoformat(row["event_time"]) for row in eligible)])
        return additions, eligible, until

    def local(self, db, board):
        rows = db.execute(
            "SELECT id,body,created_at,evidence_hash FROM inspections WHERE json_extract(body,'$.work_order')=? "
            "AND json_extract(body,'$.product_sn')=? AND json_extract(body,'$.board_id')=? ORDER BY created_at,id", board.key,
        ).fetchall()
        records, steps, cases = [], [], []
        for row in rows:
            item = self.store._record(db, row)
            records.append(item)
            steps.extend(
                {"inspection_id": row["id"], "step": step["step"], "revision": step["revision"],
                 "created_at": step["created_at"], "fields": json.loads(step["body"])}
                for step in db.execute(
                    "SELECT step,revision,body,created_at FROM inspection_workflow WHERE inspection_id=? ORDER BY revision",
                    (row["id"],),
                )
            )
            case = db.execute("SELECT * FROM quality_cases WHERE inspection_id=?", (row["id"],)).fetchone()
            if case:
                cases.append(dict(case) | {"evidence": json.loads(case["evidence"])})
        return records, steps, cases

    @staticmethod
    def cases(trace, local):
        return [
            {"source": "mes", "id": row["source_record_id"], "state": fields(row)["state"],
             "review": fields(row).get("review"), "time": row["event_time"], "evidence": row}
            for row in trace["quality_cases"]
        ] + [
            {"source": "ledger", "id": row["id"], "state": "closed", "review": "accepted",
             "time": row["closed_at"], "evidence": row} for row in local
        ]

    @staticmethod
    def arrived_evidence(db, inspections, stage, snapshot):
        evidence = []
        for row in inspections:
            if fields(row)["stage"] != stage:
                continue
            receipt = db.execute(
                "SELECT ingested_at FROM source_records WHERE source=? AND resource=? AND record_id=? AND rowid>?",
                (*evidence_key(row), snapshot),
            ).fetchone()
            if receipt:
                evidence.append(reference(row) | {"received_at": receipt["ingested_at"]})
        return evidence

    def round_evidence(self, db, task_id, before):
        item = db.execute("SELECT * FROM board_evidence_tasks WHERE id=?", (task_id,)).fetchone()
        board = Board(work_order_id=item["work_order_id"], product_sn=item["product_sn"], board_id=item["board_id"])
        snapshot = self.traces.snapshot(db)
        trace = self.traces._trace(db, self.product(db, board, snapshot), None, None, snapshot)
        return self.arrived_evidence(db, trace["inspections"], item["stage"], before)

    def tasks(self, db, board, inspections, actor):
        tasks = [dict(row) for row in db.execute(
            "SELECT id,stage,note,actor,created_at,snapshot FROM board_evidence_tasks "
            "WHERE work_order_id=? AND product_sn=? AND board_id=? ORDER BY created_at,id", board.key,
        )]
        for task in tasks:
            task["evidence"] = self.arrived_evidence(db, inspections, task["stage"], task["snapshot"])
            task["status"] = "evidence_available" if task["evidence"] else "awaiting_evidence"
            task["coordination"] = coordination_details(db, task["id"], actor)
            del task["snapshot"]
        return tasks

    def details(self, actor, board):
        with self.store.connect() as db:
            db.execute("BEGIN")
            snapshot = self.traces.snapshot(db)
            context = None
            if board.diagnostic_run_id:
                run_id = board.diagnostic_run_id
                batch, task, before, reported_at = self.run(db, actor, board, run_id)
                additions, eligible, until = self.changes(db, board, before, snapshot, task)
                context = self.queue.report_revision(db, run_id) | {
                    "title": batch["title"], "reported_at": reported_at,
                    "new_evidence": additions, "revision_evidence": eligible, "proposed_until": until,
                }
                context["needs_revision"] = bool(eligible) and not context["next_run_id"]
            product = self.product(db, board, snapshot)
            trace = self.traces._trace(db, product, None, None, snapshot)
            local, steps, closed = self.local(db, board)
            cases = self.cases(trace, closed)
            links = [dict(row) for row in db.execute(
                "SELECT case_source,case_id,actor,created_at FROM board_case_links "
                "WHERE work_order_id=? AND product_sn=? AND board_id=? ORDER BY created_at,case_source,case_id", board.key,
            )]
            tasks = self.tasks(db, board, trace["inspections"], actor)
        inspections = {}
        for stage in sorted(STAGES):
            source = [row for row in trace["inspections"] if fields(row)["stage"] == stage]
            ledger = [item for item in local if item["stage"] == stage]
            inspections[stage] = {"status": available(source or ledger), "mes": source, "ledger": ledger}
        reviews = [
            {"source": "mes", "id": row["source_record_id"], "decision": fields(row)["review"], "time": row["event_time"]}
            for row in trace["inspections"] if fields(row).get("review")
        ] + [
            {"source": "ledger", "id": row["id"], "decision": row["review"]["decision"], "time": row["review"]["created_at"]}
            for row in local if row["review"]
        ] + [
            {"source": case["source"], "id": case["id"], "decision": case["review"], "time": case["time"]}
            for case in cases if case["review"]
        ]
        repairs = [item for item in steps if item["step"] == "rework"]
        retests = [item for item in steps if item["step"] == "retest"]
        reviews += [
            {"source": "ledger", "id": step["inspection_id"], "decision": step["fields"]["decision"],
             "time": step["created_at"]} for step in steps if step["fields"].get("decision")
        ]
        images = [reference(row) for row in trace["inspections"] if fields(row).get("image")]
        local_images = [item for item in local if item["image_url"]]
        raw = [reference(row) for row in trace_records(trace)]
        states = {item["workflow"]["state"] for item in local if item["workflow"]}
        timeline = [
            {"kind": kind, "id": row["source_record_id"], "time": row["event_time"], "source": "mes",
             "status": fields(row).get("result") or fields(row).get("state") or fields(row).get("machine_result")}
            for kind in ("inspections", "quality_cases", "repairs", "retests") for row in trace[kind]
        ] + [
            {"kind": item["step"], "id": item["inspection_id"], "time": item["created_at"], "source": "ledger",
             "status": item["fields"].get("decision")} for item in steps
        ] + [
            {"kind": "quality_cases", "id": row["id"], "time": row["closed_at"], "source": "ledger",
             "status": "closed"} for row in closed
        ] + [
            {"kind": "evidence_requested", "id": row["id"], "time": row["created_at"],
             "source": row["actor"], "status": row["stage"]} for row in tasks
        ] + [
            {"kind": "evidence_available", "id": evidence["id"], "time": evidence["received_at"] or evidence["updated_at"],
             "source": evidence["source"], "status": task["stage"], "task_id": task["id"]}
            for task in tasks for evidence in task["evidence"]
        ] + [
            {"kind": "case_linked", "id": row["case_id"], "time": row["created_at"], "source": row["actor"],
             "status": row["case_source"]} for row in links
        ]
        return dict(DEMO, identity=board.model_dump(include=set(Board.model_fields)), trace=trace, diagnosis=context,
                    evidence_tasks=tasks, case_links=links,
                    sections={
                        "product": {"status": "available", "data": product},
                        "order": {"status": available(trace["order"]), "data": trace["order"]},
                        "process": {"status": available(trace["events"]), "route": trace["route"], "records": trace["events"]},
                        "inspections": inspections,
                        "materials": {"status": available(trace["materials"]), "records": trace["materials"]},
                        "bom": {"status": trace["bom_status"], "data": trace["bom"]},
                        "quality_cases": {"status": available(cases), "records": cases},
                        "repairs": {"status": "pending" if "awaiting_rework" in states else available(repairs or trace["repairs"]),
                                    "mes": trace["repairs"], "ledger": repairs},
                        "retests": {"status": "pending" if "awaiting_retest" in states else available(retests or trace["retests"]),
                                    "mes": trace["retests"], "ledger": retests},
                        "reviews": {"status": available(reviews), "records": reviews},
                        "evidence": {"status": available(raw), "images": images, "ledger_images": local_images, "records": raw},
                    }, timeline=sorted(timeline, key=lambda item: datetime.fromisoformat(item["time"])))

    def request_evidence(self, actor, body):
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if body.diagnostic_run_id:
                self.run(db, actor, body, body.diagnostic_run_id)
            snapshot = self.traces.snapshot(db)
            self.product(db, body, snapshot)
            ident = uuid4().hex
            created = db.execute(
                "INSERT INTO board_evidence_tasks VALUES(?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(work_order_id,product_sn,board_id,stage) DO NOTHING",
                (ident, *body.key, body.stage, body.note, snapshot, actor["username"], utcnow()),
            ).rowcount
            row = db.execute(
                "SELECT id,stage,note,actor,created_at FROM board_evidence_tasks "
                "WHERE work_order_id=? AND product_sn=? AND board_id=? AND stage=?", (*body.key, body.stage),
            ).fetchone()
            if created:
                db.execute("INSERT INTO board_evidence_rounds(task_id,round,revision,snapshot,state) "
                           "VALUES(?,1,0,?,'unassigned')", (ident, snapshot))
                audit(db, actor["username"], "board.evidence_requested", ident, body.model_dump(mode="json"))
            return dict(row), created

    def link_case(self, actor, body):
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if body.diagnostic_run_id:
                self.run(db, actor, body, body.diagnostic_run_id)
            snapshot = self.traces.snapshot(db)
            product = self.product(db, body, snapshot)
            trace = self.traces._trace(db, product, None, None, snapshot)
            _, _, local = self.local(db, body)
            if not any((row["source"], row["id"]) == (body.case_source, body.case_id) for row in self.cases(trace, local)):
                raise HTTPException(404, "该案件不属于当前工单、SN 和板号")
            created = db.execute(
                "INSERT INTO board_case_links VALUES(?,?,?,?,?,?,?) ON CONFLICT DO NOTHING",
                (*body.key, body.case_source, body.case_id, actor["username"], utcnow()),
            ).rowcount
            if created:
                audit(db, actor["username"], "board.case_linked", body.case_id, body.model_dump(mode="json"))
            return {"case_source": body.case_source, "case_id": body.case_id}, created

    def revise(self, actor, board, run_id):
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            batch, task, before, _ = self.run(db, actor, board, run_id)
            lineage = self.queue.report_revision(db, run_id)
            if lineage["next_run_id"]:
                return lineage["next_run_id"], False
            snapshot = self.traces.snapshot(db)
            _, evidence, until = self.changes(db, board, before, snapshot, task)
            if not evidence:
                raise Conflict("当前报告范围内没有可用于修订的新增同板证据")
            key = uuid4().hex
            version = lineage["version"] + 1
            revised = task.model_copy(update={"request_key": key, "until": until})
            ident, _ = self.queue.enqueue_in(db, batch["owner"], "diagnostic", task.question[:100], key,
                                              [revised.model_dump(mode="json")])
            item = db.execute("SELECT id FROM work_items WHERE batch_id=?", (ident,)).fetchone()
            db.execute("INSERT INTO diagnostic_query_runs VALUES(?,?)", (item["id"], snapshot))
            db.execute("INSERT INTO diagnostic_report_revisions VALUES(?,?,?,?,?,?,?)",
                       (ident, lineage["root_run_id"], run_id, version, actor["username"],
                        encoded([record | board.model_dump() for record in evidence]), utcnow()))
            audit(db, actor["username"], "diagnostic.report_revised", ident,
                  {"parent_run_id": run_id, "version": version, **board.model_dump()})
            return ident, True


def attach_board_workflow(api, access, traces, queue):
    workflow = BoardWorkflow(traces, queue)
    attach_evidence_work(api, access, workflow)

    @api.get("/production/traceability/workflow")
    def detail(request: Request, board: Annotated[BoardContext, Query()]):
        return workflow.details(access.require(request), board)

    @api.post("/production/traceability/evidence-tasks", status_code=201)
    def request_evidence(request: Request, response: Response, body: EvidenceRequest):
        task, created = workflow.request_evidence(access.require(request, WRITE), body)
        if not created:
            response.status_code = 200
        return task

    @api.post("/production/traceability/case-links", status_code=201)
    def link_case(request: Request, response: Response, body: CaseLink):
        link, created = workflow.link_case(access.require(request, WRITE), body)
        if not created:
            response.status_code = 200
        return link

    @api.post("/diagnostic-scenarios/{run_id}/revisions", status_code=202)
    def revise(request: Request, response: Response, run_id: Identity, body: Board):
        actor = access.require(request, WRITE)
        ident, created = workflow.revise(actor, body, run_id)
        if not created:
            response.status_code = 200
        return queue.get(actor, ident)
