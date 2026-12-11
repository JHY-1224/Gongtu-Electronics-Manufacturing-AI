"""Equipment, telemetry, alarms and analysis APIs."""

import csv
import json
import zipfile
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Literal

from fastapi import File, Form, HTTPException, Query, Request, Response, UploadFile

from ..contracts import Contract, EventTime, Identity, Remark
from .equipment import Alarm, AlarmAction, Equipment, Limit, Maintenance, Number, Point, Sample, normalize_records, utc_event
from .files import FileIssue, table_rows
from .security import REVIEW, WRITE


class MaintenanceConfirmation(Contract):
    note: Remark


def reflow_summary(playback, liquidus):
    point = playback["point"]
    if point["thermal_scope"] != "board" or point["unit"] not in {"degC", "°C"}:
        raise HTTPException(422, "请提供 Celsius 板载热电偶测点")
    samples = playback["samples"]
    if playback["truncated"] or len(samples) < 2 or any(
        sample["quality"] != "good" or sample["value_type"] != "measured" for sample in samples
    ):
        raise HTTPException(422, "需要完整时窗内至少两个有效板温样本")
    times = [datetime.fromisoformat(row["occurred_at"]) for row in samples]
    values = [Decimal(row["value"]) for row in samples]
    if values[0] >= liquidus or values[-1] >= liquidus:
        raise HTTPException(422, "曲线须覆盖进入液相线前及降回液相线后的实测区间")
    dwell, ramp_up, ramp_down = Decimal(0), [], []
    for i, (left, right) in enumerate(zip(values, values[1:])):
        elapsed = Decimal(str((times[i + 1] - times[i]).total_seconds()))
        if elapsed <= 0:
            raise HTTPException(422, "曲线存在重复时标，需先核对来源")
        slope = (right - left) / elapsed
        ramp_up.append(slope)
        ramp_down.append(-slope)
        if left >= liquidus and right >= liquidus:
            dwell += elapsed
        elif min(left, right) < liquidus <= max(left, right):
            dwell += elapsed * (max(left, right) - liquidus) / abs(right - left)
    return {
        "point_id": point["point_id"], "samples": len(samples), "peak_c": str(max(values)),
        "liquidus_c": str(liquidus), "time_above_liquidus_s": str(round(dwell, 3)),
        "max_heating_c_per_s": str(round(max(Decimal(0), *ramp_up), 4)),
        "max_cooling_c_per_s": str(round(max(Decimal(0), *ramp_down), 4)),
        "from": samples[0]["occurred_at"], "to": samples[-1]["occurred_at"],
        "sample_event_ids": [row["event_id"] for row in samples],
        "calculation": "adjacent_linear_interpolation",
    }


def attach_operations(api, store, access, operations, read_upload):
    @api.get("/equipment")
    def equipment(request: Request):
        access.require(request)
        return {"assets": operations.assets()}

    @api.post("/equipment", status_code=201)
    def create_equipment(request: Request, response: Response, body: Equipment):
        actor = access.require(request, WRITE)
        if not operations.save_asset(actor["username"], body):
            response.status_code = 200
        return operations.details(body.equipment_id)

    @api.get("/equipment/{ident}")
    def inspect_equipment(request: Request, ident: str):
        access.require(request)
        return operations.details(ident)

    @api.post("/equipment/{ident}/points", status_code=201)
    def add_point(request: Request, response: Response, ident: str, body: Point):
        actor = access.require(request, WRITE)
        if not operations.save_point(actor["username"], ident, body):
            response.status_code = 200
        return operations.details(ident)

    @api.post("/equipment/{ident}/maintenance", status_code=201)
    def maintenance(request: Request, response: Response, ident: str, body: Maintenance):
        actor = access.require(request, REVIEW if body.confirmed else WRITE)
        if not operations.maintenance(actor["username"], ident, body):
            response.status_code = 200
        return operations.details(ident)

    @api.post("/equipment/{ident}/maintenance/{work_order}/confirm")
    def confirm_maintenance(request: Request, ident: str, work_order: str, body: MaintenanceConfirmation):
        actor = access.require(request, REVIEW)
        changed = operations.confirm_maintenance(actor["username"], ident, work_order, body.note)
        return {"confirmed": True, "changed": changed, "work_order": work_order}

    @api.post("/operations/imports/{kind}", status_code=201)
    def import_data(
        request: Request, response: Response, kind: Literal["telemetry", "alarm"],
        source: Annotated[Identity, Form()], file: Annotated[UploadFile, File()],
    ):
        actor = access.require(request, WRITE)
        raw = read_upload(file, 2 * 1024**2)
        filename = (file.filename or "").replace(chr(92), "/").rsplit("/", 1)[-1][:200]
        try:
            entries = normalize_records(table_rows(raw, Path(filename).suffix.lower()), Sample if kind == "telemetry" else Alarm)
        except FileIssue as error:
            raise HTTPException(422, str(error)) from error
        except (ValueError, OSError, csv.Error, zipfile.BadZipFile) as error:
            raise HTTPException(422, "表格或 JSON 文件无法解析") from error
        result = operations.ingest(actor["username"], kind, source, filename, raw, entries)
        if result["replayed"]:
            response.status_code = 200
        return result

    @api.get("/operations/imports/{kind}/{digest}")
    def import_original(request: Request, kind: Literal["telemetry", "alarm"], digest: str):
        access.require(request)
        with store.connect() as db:
            entry = db.execute("SELECT original,sha256 FROM equipment_imports WHERE kind=? AND sha256=?",
                               (kind, digest)).fetchone()
            if not entry:
                raise KeyError(digest)
            return Response(entry["original"], media_type="application/octet-stream",
                            headers={"Content-Disposition": f'attachment; filename="operations-{entry["sha256"]}"'})

    @api.get("/equipment/{ident}/points/{point_id}/history")
    def playback(
        request: Request, ident: str, point_id: str, since: EventTime | None = None,
        until: EventTime | None = None, limit: Annotated[int, Query(ge=1, le=1000)] = 500,
    ):
        access.require(request)
        if since and until and until < since:
            raise HTTPException(422, "历史回放结束时间早于起点")
        return operations.playback(ident, point_id, utc_event(since) if since else None,
                                   utc_event(until) if until else None, limit)

    @api.post("/alarms/rules", status_code=201)
    def save_rule(request: Request, body: Limit):
        actor = access.require(request, REVIEW)
        return {"rule_id": body.rule_id, "version": operations.save_limit(actor["username"], body)}

    @api.get("/alarms/rules")
    def list_rules(request: Request):
        access.require(request)
        with store.connect() as db:
            return {"rules": [json.loads(row["body"]) | {"version": row["version"]} for row in db.execute(
                "SELECT * FROM equipment_limits u WHERE version=(SELECT max(version) FROM equipment_limits WHERE id=u.id) "
                "ORDER BY id LIMIT 500"
            )]}

    @api.get("/alarms")
    def alarms(request: Request, equipment_id: Identity | None = None, days: Annotated[int, Query(ge=1, le=90)] = 14):
        access.require(request)
        return operations.alarm_list(equipment_id, days)

    @api.get("/alarms/{ident}")
    def alarm(request: Request, ident: str):
        access.require(request)
        return operations.alarm(ident)

    @api.post("/alarms/{ident}/actions", status_code=201)
    def act_on_alarm(request: Request, ident: str, body: AlarmAction):
        actor = access.require(request, WRITE)
        return operations.alarm_action(actor["username"], ident, body)

    @api.get("/process/reflow")
    def reflow(
        request: Request, equipment_id: Identity, point_id: Identity, board_id: Identity, work_order: Identity,
        liquidus_c: Number, since: EventTime, until: EventTime,
    ):
        access.require(request)
        if since >= until:
            raise HTTPException(422, "曲线起止时间无效")
        series = operations.playback(equipment_id, point_id, utc_event(since), utc_event(until), 1000, board=board_id, order=work_order)
        result = reflow_summary(series, liquidus_c)
        evidence = [row for row in store.list(board=board_id) if row["work_order"] == work_order]
        return result | {
            "equipment_id": equipment_id, "board_id": board_id, "work_order": work_order,
            "related_inspections": [{"id": r["id"], "event_id": r["event_id"], "stage": r["stage"],
                                     "machine_result": r["machine_result"]} for r in evidence],
            "scope": "board_thermal_profile",
        }
