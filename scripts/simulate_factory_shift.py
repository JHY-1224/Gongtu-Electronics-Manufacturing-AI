"""Replay a reproducible eight-hour PCBA shift against isolated HTTP policy."""

import argparse
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient
from pydantic import BaseModel

from gongtu.mock.fixtures import make_image
from .factory_shift import check_shift
from .gongtu_readiness.model_files import digest

START = datetime(2026, 12, 11, 8, tzinfo=timezone(timedelta(hours=8)))
FACTORY = "SIM-PCBA-01"
LINES = ("SMT-A", "SMT-B")
ROLES = {"inspection": "operator", "review": "reviewer", "hold": "quality", "repair": "operator",
         "retest": "operator", "release": "release"}


class Operation(BaseModel):
    kind: str
    minute: int
    ref: str | None = None
    retest_ref: str | None = None
    result: str | None = None


def iso(minute):
    return (START + timedelta(minutes=minute)).isoformat()


def write_json(path, value):
    with path.open("x", encoding="utf-8") as target:
        json.dump(value, target, ensure_ascii=False, indent=2)
        target.write("\n")


def run(output):
    output.mkdir()
    media = output / "originals"
    media.mkdir()
    events, boards, people, states = {}, {}, {}, {}
    for line in LINES:
        suffix = line[-1].lower()
        for name, roles in (("op", ["operator"]), ("qa", ["reviewer", "quality"]), ("lead", ["release"])):
            ident = f"{name}-{suffix}"
            people[ident] = {"id": ident, "lines": [line], "roles": roles}
    people["dept-supervisor"] = {"id": "dept-supervisor", "lines": list(LINES), "roles": ["reviewer", "quality"]}

    def add(board, kind, actor, minute, **fields):
        ident = f"SHIFT-{len(events) + 1:04}"
        item = {key: value for key, value in board.items() if key != "required_stages"}
        events[ident] = item | {"id": ident, "kind": kind, "actor": actor, "time": iso(minute)} | fields
        return events[ident]

    for line in LINES:
        suffix = line[-1]
        for index in range(1, 61):
            sn = f"{suffix}-SN-{index:03}"
            stages = ["SPI", "AOI"] + (["AXI"] if index % 10 == 0 else []) + ["ICT", "FCT"]
            board = {"factory_id": FACTORY, "line_id": line, "work_order_id": "WO-20261211-" + suffix,
                     "product_sn": sn, "board_id": f"{suffix}-BOARD-{index:03}", "required_stages": stages}
            boards[sn] = board
            states[sn] = {}
            for step, stage in enumerate(stages):
                fields = {"stage": stage, "machine_result": "fail" if stage == "AOI" and index in {17, 57} else "pass",
                          "recipe_revision": f"DEMO-{stage}-v1"}
                if stage in {"AOI", "AXI"}:
                    path = media / f"{sn}-{stage}.png"
                    path.write_bytes(make_image(stage, f"{sn}-{stage}"))
                    fields["original"] = {"path": path.relative_to(output).as_posix(), "sha256": digest(path)}
                event = add(board, "inspection", f"op-{suffix.lower()}", index * 6 + step, **fields)
                if stage == "AOI":
                    states[sn]["inspection"] = event["id"]

    app = FastAPI(title="工途智答班次模拟", version="1")

    def resolve(sn, actor):
        board, person = boards.get(sn), people.get(actor)
        if not person:
            raise HTTPException(401, "模拟班次账号不存在")
        if not board or board["line_id"] not in person["lines"]:
            raise HTTPException(403, "当前账号超出产线范围")
        return board, person, states[sn]

    @app.get("/boards/{sn}")
    def trace(sn: str, x_actor: str = Header()):
        board, _, state = resolve(sn, x_actor)
        return {"board": board, "disposition": state.get("state", "normal")}

    @app.post("/boards/{sn}/actions")
    def submit(sn: str, body: Operation, x_actor: str = Header()):
        board, person, state = resolve(sn, x_actor)
        kind = body.kind
        if ROLES.get(kind) not in person["roles"]:
            raise HTTPException(403, "当前职责无权提交该动作")
        if not 0 <= body.minute < 480:
            raise HTTPException(422, "模拟事件超出班次")
        now = iso(body.minute)
        if kind == "review":
            prior = events.get(body.ref)
            valid = body.ref == state["inspection"] and prior["actor"] != x_actor and prior["time"] < now
        elif kind == "hold":
            prior = events.get(state.get("review"))
            valid = bool(prior and prior["time"] < now and state.get("state") is None)
        elif kind == "repair":
            prior = events.get(state.get("hold"))
            valid = bool(state.get("state") == "held" and prior["time"] < now)
        elif kind == "retest":
            prior = events.get(state.get("repair"))
            valid = bool(prior and body.ref == prior["id"] and prior["time"] < now and
                         state.get("state") == "held" and body.result in {"pass", "fail"})
        elif kind == "release":
            prior, retest = events.get(state.get("hold")), events.get(state.get("retest"))
            valid = bool(state.get("state") == "held" and body.ref == state["hold"] and
                         body.retest_ref == state.get("retest") and retest and retest["result"] == "pass" and
                         prior["actor"] != x_actor and prior["time"] < retest["time"] < now)
        else:
            raise HTTPException(422, "该动作由模拟检测设备生成")
        if not valid:
            raise HTTPException(409, "同板证据、处置状态或时序不匹配")
        fields = body.model_dump(include={"ref", "retest_ref", "result"}, exclude_none=True)
        result = add(board, kind, x_actor, body.minute, **fields)
        state[kind] = result["id"]
        if kind in {"hold", "release"}:
            state["state"] = "held" if kind == "hold" else "released"
        return result

    checks = []
    with TestClient(app) as client:
        def action(actor, sn, kind, minute, code=200, **fields):
            response = client.post(f"/boards/{sn}/actions", headers={"X-Actor": actor},
                                   json={"kind": kind, "minute": minute, **fields})
            if response.status_code != code:
                raise ValueError(f"unexpected response for {kind}: {response.status_code}")
            return response.json()

        denied = client.get("/boards/B-SN-017", headers={"X-Actor": "op-a"})
        if denied.status_code != 403:
            raise ValueError("cross-line access unexpectedly granted")
        add(boards["B-SN-017"], "access_denied", "op-a", 130, http_status=denied.status_code)
        checks.append("cross_line_trace_denied")
        prior_board_retest = None
        for line in LINES:
            suffix = line[-1]
            code = suffix.lower()
            for index, start in ((17, 117), (57, 360)):
                sn = f"{suffix}-SN-{index:03}"
                action(f"qa-{code}", sn, "review", start, ref=states[sn]["inspection"])
                hold = action(f"qa-{code}", sn, "hold", start + 1)
                repair = action(f"op-{code}", sn, "repair", start + 10)
                failed = action(f"op-{code}", sn, "retest", start + 14, ref=repair["id"], result="fail")
                action(f"lead-{code}", sn, "release", start + 15, code=409, ref=hold["id"], retest_ref=failed["id"])
                repair = action(f"op-{code}", sn, "repair", start + 19)
                retest = action(f"op-{code}", sn, "retest", start + 22, ref=repair["id"], result="pass")
                action(f"op-{code}", sn, "release", start + 23, code=403, ref=hold["id"], retest_ref=retest["id"])
                if prior_board_retest:
                    action(f"lead-{code}", sn, "release", start + 23, code=409, ref=hold["id"], retest_ref=prior_board_retest)
                action(f"lead-{code}", sn, "release", start + 24, ref=hold["id"], retest_ref=retest["id"])
                action(f"lead-{code}", sn, "release", start + 25, code=409, ref=hold["id"], retest_ref=retest["id"])
                prior_board_retest = retest["id"]
        checks.extend(["failed_retest_denied", "unapproved_role_denied", "cross_board_retest_denied",
                       "independent_release", "duplicate_release_denied"])

    manifest = {"data_origin": "synthetic", "authorization_ref": "FIXED-SYNTHETIC-SHIFT", "factory_id": FACTORY,
                "since": iso(0), "until": iso(480), "authorized_lines": list(LINES), "people": list(people.values()),
                "boards": list(boards.values()), "events": list(events.values())}
    write_json(output / "shift.json", manifest)
    receipt = check_shift(output) | {"simulated_policy_http_checks": checks, "authorized_release_count": 4,
                                     "passed": True, "scope_hours": 8, "line_count": 2}
    if not receipt["declared_export_complete"] or receipt["event_counts"]["release"] != receipt["authorized_release_count"]:
        raise ValueError("模拟班次覆盖或结果不符")
    write_json(output / "receipt.json", receipt)
    return receipt


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    print(json.dumps(run(args.output.resolve()), ensure_ascii=False, indent=2))
