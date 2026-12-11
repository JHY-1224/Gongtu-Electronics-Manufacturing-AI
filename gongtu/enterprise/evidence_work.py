"""Coordinate board evidence through assignment, handoff and independent review."""

import json
from typing import Annotated, Literal

from fastapi import HTTPException, Query, Request
from pydantic import Field, model_validator

from ..contracts import Contract, EventTime, Identity, Remark
from ..workflow import Conflict
from .queue import encoded
from .security import REVIEW, WRITE, Username, audit, utcnow
from .source_adapters import utc


class EvidenceAction(Contract):
    action: Literal["assign", "claim", "handoff", "remind", "submit", "accept", "reject", "reopen"]
    request_key: Identity
    expected_revision: int = Field(ge=0, strict=True)
    note: Remark
    assignee: Username | None = None
    reviewer: Username | None = None
    due_at: EventTime | None = None

    @model_validator(mode="after")
    def action_fields(self):
        if self.action in {"assign", "handoff"} and not self.assignee:
            raise ValueError("指派或交接须指定接手人")
        if self.action not in {"assign", "handoff"} and (self.assignee or self.reviewer):
            raise ValueError("仅指派或交接可更改责任人及验收人")
        if self.action not in {"assign", "handoff", "claim", "reject", "reopen"} and self.due_at:
            raise ValueError("当前动作不能更改截止时间")
        return self


def current_round(db, task_id):
    row = db.execute(
        "SELECT * FROM board_evidence_rounds WHERE task_id=? ORDER BY round DESC LIMIT 1", (task_id,),
    ).fetchone()
    if not row:
        raise HTTPException(404, "未找到补证任务")
    return dict(row)


def available_actions(actor, task, now):
    name = actor["username"]
    manager = actor["role"] in REVIEW
    if actor["role"] not in WRITE:
        return []
    state = task["state"]
    if state == "accepted":
        return ["reopen"] if manager else []
    if state == "submitted":
        return (["accept", "reject"] if manager and task["assignee"] != name and
                (not task["reviewer"] or task["reviewer"] == name) else [])
    actions = ["assign"] if manager else []
    if state == "unassigned" or (state == "assigned" and name == task["assignee"]):
        actions.append("claim")
    if task["assignee"] and (manager or name == task["assignee"]):
        actions.append("handoff")
    if state == "in_progress" and name == task["assignee"]:
        actions.append("submit")
    if manager and task["due_at"] and task["due_at"] < now:
        actions.append("remind")
    return actions


def summary(row, actor, now):
    return {key: value for key, value in row.items() if key not in {"snapshot", "evidence"}} | {
        "overdue": bool(row["due_at"] and row["due_at"] < now and row["state"] != "accepted"),
        "available_actions": available_actions(actor, row, now),
        "submitted_evidence": json.loads(row["evidence"]),
    }


def details(db, task_id, actor):
    info = summary(current_round(db, task_id), actor, utcnow())
    info["history"] = [{"round": row["round"], "revision": row["revision"], "actor": row["actor"],
                        "at": row["created_at"], **json.loads(row["body"])["display"]} for row in db.execute(
        "SELECT round,revision,actor,body,created_at FROM board_evidence_actions "
        "WHERE task_id=? ORDER BY revision DESC LIMIT 50", (task_id,),
    )]
    info["prior_submissions"] = [{"round": row["round"], "evidence": json.loads(row["evidence"])}
                                  for row in db.execute("SELECT round,evidence FROM board_evidence_rounds "
                                                        "WHERE task_id=? AND round<? AND evidence!='[]' ORDER BY round DESC",
                                                        (task_id, info["round"]))]
    return info


class EvidenceWork:
    def __init__(self, workflow):
        self.workflow = workflow
        self.store = workflow.store

    def tasks(self, actor, mode, limit, offset):
        now = utcnow()
        manager = actor["role"] in REVIEW
        with self.store.connect() as db:
            rows = db.execute(
                "SELECT t.work_order_id,t.product_sn,t.board_id,t.stage,t.note,r.* "
                "FROM board_evidence_tasks t JOIN board_evidence_rounds r ON r.task_id=t.id "
                "WHERE r.round=(SELECT max(round) FROM board_evidence_rounds WHERE task_id=t.id) "
                "AND (? OR r.assignee=? OR r.reviewer=? OR r.state='unassigned') "
                "AND (?!='mine' OR r.assignee=? OR r.reviewer=?) "
                "AND (?!='overdue' OR (r.due_at<? AND r.state!='accepted')) "
                "ORDER BY r.state='accepted',r.due_at IS NULL,r.due_at,t.created_at,t.id LIMIT ? OFFSET ?",
                (manager, actor["username"], actor["username"], mode, actor["username"], actor["username"],
                 mode, now, limit + 1, offset),
            ).fetchall()
        return {"tasks": [summary(dict(row), actor, now) for row in rows[:limit]], "truncated": len(rows) > limit}

    def people(self):
        with self.store.connect() as db:
            return [dict(row) for row in db.execute(
                "SELECT username,display_name,role FROM staff WHERE role IN (?,?,?) ORDER BY display_name,username", WRITE,
            )]

    def apply(self, actor, task_id, body):
        name, action = actor["username"], body.action
        request_body = body.model_dump(mode="json", exclude_none=True)
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            task = current_round(db, task_id)
            previous = db.execute(
                "SELECT body,receipt FROM board_evidence_actions WHERE task_id=? AND actor=? AND request_key=?",
                (task_id, name, body.request_key),
            ).fetchone()
            if previous:
                recorded = json.loads(previous["body"])
                if recorded["request"] != request_body:
                    raise Conflict("同一补证请求号的内容不同")
                return json.loads(previous["receipt"])
            if task["revision"] != body.expected_revision:
                raise Conflict("补证任务已变更，请刷新后处理")
            now = utcnow()
            if action not in available_actions(actor, task, now):
                raise HTTPException(403, "当前状态或账号无权执行此动作")
            if actor["role"] not in REVIEW and (body.reviewer or
                    (body.due_at and (action == "handoff" or task["due_at"]))):
                raise HTTPException(403, "仅主管可以修改验收人或已登记的截止时间")
            revision = task["revision"] + 1
            deadline = utc(body.due_at) if body.due_at else task["due_at"]
            if body.due_at and deadline <= now:
                raise Conflict("新设置的截止时间须晚于当前时间")
            owner, reviewer, state = task["assignee"], task["reviewer"], task["state"]
            evidence = task["evidence"]
            if action in {"assign", "handoff", "claim"}:
                owner = name if action == "claim" else body.assignee
                reviewer = body.reviewer or reviewer
                for user, roles in ((owner, WRITE), (reviewer, REVIEW)):
                    if user and not db.execute(
                        "SELECT 1 FROM staff WHERE username=? AND role IN (%s)" % ",".join("?" for _ in roles),
                        (user, *roles),
                    ).fetchone():
                        raise HTTPException(422, "人员不存在或没有相应角色")
                if owner == reviewer or (action == "handoff" and owner == task["assignee"]):
                    raise Conflict("执行人与验收人须独立，交接须变更责任人")
                if action != "handoff" and not deadline:
                    raise HTTPException(422, "请设置补证截止时间")
                state = "in_progress" if action == "claim" else "assigned"
            elif action == "submit":
                items = self.workflow.round_evidence(db, task_id, task["snapshot"])
                if not items:
                    raise Conflict("本轮尚无新增的同板同工序证据")
                state, evidence = "submitted", encoded(items)
            elif action == "accept":
                state, reviewer = "accepted", name
            if action in {"reject", "reopen"}:
                db.execute(
                    "INSERT INTO board_evidence_rounds(task_id,round,revision,snapshot,state,assignee,reviewer,due_at) "
                    "VALUES(?,?,?,?,?,?,?,?)",
                    (task_id, task["round"] + 1, revision, self.workflow.traces.snapshot(db),
                     "assigned" if owner else "unassigned", owner, reviewer, utc(body.due_at) if body.due_at else None),
                )
            else:
                db.execute("UPDATE board_evidence_rounds SET revision=?,state=?,assignee=?,reviewer=?,due_at=?,evidence=? "
                           "WHERE task_id=? AND round=?", (revision, state, owner, reviewer, deadline, evidence,
                                                           task_id, task["round"]))
            receipt = summary(current_round(db, task_id), actor, now)
            event = {"request": request_body, "display": {"action": action, "note": body.note,
                     "previous_assignee": task["assignee"], "resulting_round": receipt["round"],
                     "resulting_assignee": receipt["assignee"], "resulting_reviewer": receipt["reviewer"]}}
            db.execute("INSERT INTO board_evidence_actions VALUES(?,?,?,?,?,?,?,?)",
                       (task_id, task["round"], revision, name, body.request_key, encoded(event), encoded(receipt), now))
            audit(db, name, "board.evidence_" + action, task_id, {"round": task["round"], "revision": revision})
            return receipt


def attach_evidence_work(api, access, workflow):
    work = EvidenceWork(workflow)

    @api.get("/production/evidence-work")
    def tasks(request: Request, mode: Literal["all", "mine", "overdue"] = "all",
              limit: Annotated[int, Query(ge=1, le=100)] = 50, offset: Annotated[int, Query(ge=0)] = 0):
        return work.tasks(access.require(request, WRITE), mode, limit, offset)

    @api.get("/production/evidence-work/staff")
    def people(request: Request):
        access.require(request, WRITE)
        return {"staff": work.people()}

    @api.post("/production/evidence-work/{task_id}/actions")
    def change(request: Request, task_id: Identity, body: EvidenceAction):
        return work.apply(access.require(request, WRITE), task_id, body)
