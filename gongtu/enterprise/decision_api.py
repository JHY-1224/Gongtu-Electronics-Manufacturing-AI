"""Decision tools, supervisor rollup and the existing platform API boundary."""

from datetime import datetime, timedelta, timezone
from time import perf_counter
from typing import Annotated

from fastapi import HTTPException, Query, Request, Response
from pydantic import model_validator

from ..contracts import Contract, EventTime, Identity
from ..mock.fixtures import DEMO
from ..runtime import RuntimeFailure
from .decision_equipment import EquipmentAnalysis, EquipmentQuery, Signal
from .decision_math import DECISION_VERSION, rate, source_ref
from .decision_process import ProcessAnalysis, ProcessQuery, ProcessWindow, TimeRange
from .decision_visual import VisualAnalysis, VisualQuery
from .equipment import utc_event
from .knowledge_center import workload
from .security import REVIEW, WRITE
from .sources import Sources
from .traceability import fields


class DashboardQuery(Contract):
    work_order: Identity | None = None
    since: EventTime | None = None
    until: EventTime | None = None

    @model_validator(mode="after")
    def time_selection(self):
        if bool(self.since) != bool(self.until):
            raise ValueError("可使用默认窗口，或同时填写窗口起止时间")
        if self.since:
            TimeRange(since=self.since, until=self.until)
        return self


class DecisionWorkspace:
    def __init__(self, traces, knowledge, images, rules):
        self.traces, self.store, self.knowledge, self.images = traces, traces.sources.store, knowledge, images
        self.process = ProcessAnalysis(traces, knowledge, rules)
        self.equipment = EquipmentAnalysis(traces, rules, images, knowledge)
        self.visual = VisualAnalysis(self.process, images, knowledge)

    @staticmethod
    def tool(name, query, call, sources):
        start = perf_counter()
        inputs = query.model_dump(mode="json", exclude_none=True)
        try:
            payload = call()
        except (HTTPException, RuntimeFailure, KeyError) as error:
            detail = error.detail if isinstance(error, HTTPException) else (
                "已登记来源不足" if isinstance(error, KeyError) else str(error)
            )
            return {"tool": name, "version": DECISION_VERSION, "inputs": inputs, "state": "unavailable",
                    "reason": detail, "sources": [], "output": None, "elapsed_ms": round((perf_counter() - start)*1000,2)}
        return {"tool": name, "version": DECISION_VERSION, "inputs": inputs, "state": "executed",
                "sources": sources(payload), "output": payload, "elapsed_ms": round((perf_counter() - start)*1000,2)}

    def collect(self, task, snapshot, evidence):
        tools = []
        time = {"since": task.since, "until": task.until}
        if task.scenario != "equipment":
            query = ProcessQuery(**time, work_order=task.work_order, sn=task.sn, board_id=task.board_id)
            tools.append(self.tool(
                "工单与工艺质量统计", query, lambda: self.process.run(query, snapshot=snapshot, compact=True),
                lambda result: [row["record"] for row in result["boards"]],
            ))
            declared = next((row["data"] for row in evidence["facts"] if row["type"]=="products"
                             and (task.sn and row["data"]["sn"]==task.sn or task.board_id and row["data"]["board_id"]==task.board_id)), None)
            if declared:
                visual = VisualQuery(**time, work_order=declared["work_order"], sn=declared["sn"], board_id=declared["board_id"])
                tools.append(self.tool(
                    "同板视觉证据", visual, lambda: self.visual.run(visual, None, snapshot=snapshot),
                    lambda result: [row["source"] for row in result["records"]],
                ))
        if task.scenario == "equipment":
            devices = {task.equipment_id}
        else:
            devices = {row["data"]["equipment_id"] for row in evidence["facts"] if row["type"]=="equipment"}
        for device in sorted(devices):
            lookup = EquipmentQuery(**time, equipment_id=device)
            tools.append(self.tool(
                "同设备运行与报警分析", lookup, lambda: self.equipment.run(lookup, snapshot=snapshot, compact=True),
                lambda result: [row["reference"] for row in result["equipment_alarms"]] +
                               [reference for point in result["points"].values() for reference in point["sample_references"]],
            ))
        return tools

    def dashboard(self, actor, query):
        with self.store.connect() as db:
            db.execute("BEGIN")
            snapshot = self.traces.snapshot(db)
            stamp = db.execute("SELECT max(event_time) FROM source_records WHERE rowid<=? AND resource IN "
                               "('production-events','measurements','equipment/status','alarms','retest-records')",
                               (snapshot,)).fetchone()[0]
            orders = Sources.rows(db,"mes","work-orders",snapshot=snapshot)
            if query.work_order and not any(fields(row)["work_order"]==query.work_order for row in orders):
                raise HTTPException(404,"没有对应的同步工单")
            profiles = Sources.rows(db,"equipment","equipment",snapshot=snapshot)
            pending = [dict(row) for row in db.execute(
                "SELECT b.id,b.title,i.updated_at FROM work_batches b JOIN work_items i ON i.batch_id=b.id "
                "WHERE b.kind='diagnostic' AND i.state='succeeded' AND (b.owner=? OR ?) AND "
                "coalesce((SELECT decision FROM diagnostic_reviews WHERE batch_id=b.id ORDER BY revision DESC LIMIT 1),'pending') "
                "IN ('pending','needs_evidence') ORDER BY i.updated_at DESC LIMIT 50",
                (actor["username"], actor["role"] in REVIEW),
            )]
        until=query.until or ((datetime.fromisoformat(stamp)+timedelta(microseconds=1)) if stamp else datetime.now(timezone.utc))
        since=query.since or until-timedelta(hours=24)
        orders=sorted(orders,key=lambda row:row["event_time"],reverse=True)
        work_order=query.work_order or (fields(orders[0])["work_order"] if orders else None)
        manufacture=self.process.run(ProcessQuery(since=since,until=until,work_order=work_order),actor,
                                     snapshot=snapshot,compact=True) if work_order else None
        equipment=[]
        open_alarms=[]
        for asset in profiles:
            info=fields(asset)
            ident=info["equipment_id"]
            settings=EquipmentQuery(equipment_id=ident,since=since,until=until)
            try:
                summary=self.equipment.run(settings,snapshot=snapshot,compact=True)
            except HTTPException as error:
                equipment.append({"equipment_id":ident,"name":info.get("name"),"source":source_ref(asset),
                                  "status":None,"priority":{"status":"collect_evidence"},"issue":error.detail})
                continue
            states=[item for item in summary["state_records"] if "state" in item]
            current=max(states,key=lambda row:row["time"],default=None)
            equipment.append({"equipment_id":ident,"name":info.get("name"),"source":source_ref(asset),
                              "status":current,"priority":summary["priority"]})
            open_alarms.extend(summary["equipment_alarms"])
        with self.store.connect() as db:
            alarm_ids = db.execute(
                "SELECT id FROM alarm_events WHERE occurred_at BETWEEN ? AND ? "
                "ORDER BY occurred_at DESC, id LIMIT 501", (utc_event(since), utc_event(until)),
            ).fetchall()
            local_alarms = [self.equipment.operations._alarm(db, row["id"]) for row in alarm_ids[:500]]
        local_open = [row | {"time": row["occurred_at"], "reference": {"url": f"/api/platform/alarms/{row['id']}"}}
                      for row in local_alarms if row["handling_status"] != "resolved"]
        level={"review_alert":0,"review_alarm":1,"collect_evidence":2,"routine_review":3}
        equipment.sort(key=lambda row:(level[row["priority"]["status"]],-row["priority"].get("alarm_severity_rank",0),row["equipment_id"]))
        reading=workload(self.knowledge,self.images,actor)
        return dict(DEMO, calculation_version=DECISION_VERSION, since=since, until=until, snapshot=snapshot,
                    scope_basis="selected_window" if query.since else "latest_synced_evidence_24h",
                    work_order=work_order, orders=[fields(row)|{"source":source_ref(row)} for row in orders],
                    manufacture=manufacture, equipment=equipment, recent_gateway_alarms=open_alarms,
                    pending_local_alarms=local_open, local_alarms_truncated=len(alarm_ids) > 500, pending_diagnostics=pending, knowledge_workload=reading,
                    production_coverage=rate(manufacture["population"]["any_passage"],manufacture["population"]["boards"],
                                  len(manufacture["population"]["ambiguous_identities"])) if manufacture else None,
                    coverage=rate(manufacture["population"]["any_checked"],manufacture["population"]["boards"],
                                  len(manufacture["population"]["ambiguous_identities"])) if manufacture else None)


def attach_decision(api, access, workspace):
    @api.get("/decision/process")
    def process(request:Request, query:Annotated[ProcessQuery, Query()]):
        return workspace.process.run(query,access.require(request))

    @api.get("/decision/process/windows")
    def windows(request:Request):
        return {"windows":workspace.process.windows(access.require(request))}

    @api.post("/decision/process/windows",status_code=201)
    def approve_window(request:Request, body:ProcessWindow):
        return workspace.process.approve_window(access.require(request,REVIEW),body)

    @api.get("/decision/visual")
    def visual(request:Request, query:Annotated[VisualQuery,Query()]):
        return workspace.visual.run(query,access.require(request))

    @api.get("/decision/equipment")
    def equipment(request:Request, query:Annotated[EquipmentQuery,Query()]):
        return workspace.equipment.run(query,access.require(request))

    @api.post("/decision/equipment/{equipment_id}/signals",status_code=201)
    def receive_signal(request:Request, response:Response, equipment_id:Identity, body:Signal):
        result=workspace.equipment.save_signal(access.require(request,WRITE),equipment_id,body)
        if result["replayed"]:
            response.status_code=200
        return result

    @api.get("/decision/equipment/{equipment_id}/signals/{ident}")
    def signal(request:Request, equipment_id:Identity, ident:Identity):
        access.require(request)
        return workspace.equipment.get_signal(equipment_id,ident)

    @api.get("/decision/equipment/{equipment_id}/signals/{ident}/spectrum")
    def spectrum(request:Request, equipment_id:Identity, ident:Identity):
        access.require(request)
        return workspace.equipment.spectrum(equipment_id,ident)

    @api.get("/decision/dashboard")
    def dashboard(request:Request, query:Annotated[DashboardQuery,Query()]):
        return workspace.dashboard(access.require(request),query)
