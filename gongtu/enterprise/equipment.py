"""Equipment evidence, historical playback and independent alarm rules."""

import hashlib
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import Field, ValidationError, model_validator

from ..contracts import Contract, EventTime, Identity, Remark
from ..workflow import Conflict
from .files import FileIssue
from .queue import encoded
from .security import audit, utcnow

EquipmentType = Literal["placement", "printer", "spi", "aoi", "xray", "reflow_oven", "motor", "fan",
                        "inverter", "cabinet", "ups", "transformer"]
Metric = Literal["voltage", "current", "temperature", "power", "load", "speed",
                 "vibration", "pressure", "flow", "alarm_state"]
Number = Annotated[Decimal, Field(allow_inf_nan=False, max_digits=18, decimal_places=8)]
Severity = Literal["info", "minor", "major", "critical"]


class Equipment(Contract):
    equipment_id: Identity
    equipment_type: EquipmentType
    name: Identity
    manufacturer: Identity
    model: Identity
    firmware_version: Identity | None = None
    factory: Identity
    line: Identity
    components: list[Identity] = Field(default_factory=list, max_length=64)


class Point(Contract):
    point_id: Identity
    component: Identity | None = None
    metric: Metric
    unit: Identity
    thermal_scope: Literal["board", "air", "setpoint"] | None = None
    variation_limit: Number | None = Field(default=None, gt=0)
    value_kind: Literal["continuous", "boolean", "enum", "waveform"] = "continuous"
    enum_values: list[Identity] = Field(default_factory=list, max_length=50)
    expected_interval_s: Number | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def type_parameters(self):
        if self.value_kind == "enum":
            if not self.enum_values or len(set(self.enum_values)) != len(self.enum_values):
                raise ValueError("枚举测点必须登记唯一的允许状态")
        elif self.enum_values:
            raise ValueError("状态列表只适用于枚举测点")
        if self.value_kind != "continuous" and (self.variation_limit or self.thermal_scope):
            raise ValueError("连续量比较或板温范围仅适用于连续量测点")
        return self


class Sample(Contract):
    event_id: Identity
    equipment_id: Identity
    point_id: Identity
    occurred_at: EventTime
    value: Number
    unit: Identity
    quality: Literal["good", "uncertain", "bad"] = "good"
    value_type: Literal["measured", "setpoint"] = "measured"
    work_order: Identity | None = None
    board_id: Identity | None = None


class Limit(Contract):
    rule_id: Identity
    expected_version: int = Field(ge=0, strict=True)
    equipment_id: Identity
    point_id: Identity
    lower: Number | None = None
    upper: Number | None = None
    severity: Severity

    @model_validator(mode="after")
    def ordered_window(self):
        if self.lower is None and self.upper is None:
            raise ValueError("至少提供一个限值")
        if self.lower is not None and self.upper is not None and self.lower > self.upper:
            raise ValueError("下限不得超过上限")
        return self


class Alarm(Contract):
    alarm_id: Identity
    equipment_id: Identity
    alarm_code: Identity
    alarm_description: Remark
    severity: Severity
    occurred_at: EventTime
    category: Literal["equipment", "process", "quality", "maintenance", "other"] = "equipment"
    related_diagnostic_case: Identity | None = None
    inspection_id: Identity | None = None


class AlarmAction(Contract):
    action: Literal["acknowledge", "assign", "resolve"]
    expected_revision: int = Field(ge=0, strict=True)
    note: Remark


class Maintenance(Contract):
    work_order: Identity
    completed_at: EventTime
    outcome: Remark
    evidence_ref: Identity
    confirmed: bool = Field(strict=True)


def utc_event(value):
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds")


def normalize_records(raw_rows, model):
    records = []
    for index, row in enumerate(raw_rows, 1):
        try:
            values = {key: value for key, value in row.items() if value != "" and value is not None}
            records.append(model.model_validate(values))
        except ValidationError as error:
            details = "、".join(f"{'.'.join(map(str, e['loc']))} {e['msg']}" for e in error.errors())
            raise FileIssue(f"第 {index} 条记录：{details}") from error
    return records


class Operations:
    def __init__(self, store):
        self.store = store

    @staticmethod
    def _asset(db, ident):
        row = db.execute("SELECT body FROM equipment WHERE id=?", (ident,)).fetchone()
        if not row:
            raise KeyError(ident)
        return json.loads(row["body"])

    @staticmethod
    def _point(db, ident, point_id):
        row = db.execute("SELECT body FROM equipment_points WHERE equipment_id=? AND point_id=?",
                         (ident, point_id)).fetchone()
        if not row:
            raise KeyError(point_id)
        return json.loads(row["body"])

    def save_asset(self, actor, asset):
        values = asset.model_dump(mode="json")
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            prior = db.execute("SELECT body FROM equipment WHERE id=?", (asset.equipment_id,)).fetchone()
            if prior:
                if Equipment.model_validate_json(prior["body"]) != asset:
                    raise Conflict("设备编号已登记不同身份")
                return False
            db.execute("INSERT INTO equipment VALUES(?,?,?)", (asset.equipment_id, encoded(values), utcnow()))
            audit(db, actor, "equipment.created", asset.equipment_id)
            return True

    def save_point(self, actor, ident, point):
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            asset = self._asset(db, ident)
            if point.component and point.component not in asset["components"]:
                raise Conflict("测点部件不属于当前设备")
            if point.thermal_scope and point.metric != "temperature":
                raise Conflict("温度测点才可声明温度来源")
            if point.thermal_scope == "board" and asset["equipment_type"] != "reflow_oven":
                raise Conflict("板载热电偶需关联回流炉")
            content = encoded(point.model_dump(mode="json"))
            prior = db.execute("SELECT body FROM equipment_points WHERE equipment_id=? AND point_id=?",
                               (ident, point.point_id)).fetchone()
            if prior:
                if Point.model_validate_json(prior["body"]) != point:
                    raise Conflict("同编号测点已存在不同结构")
                return False
            db.execute("INSERT INTO equipment_points VALUES(?,?,?)", (ident, point.point_id, content))
            audit(db, actor, "equipment.point_registered", ident, {"point_id": point.point_id})
            return True

    def assets(self):
        with self.store.connect() as db:
            return [json.loads(row["body"]) for row in db.execute("SELECT body FROM equipment ORDER BY id LIMIT 500")]

    def details(self, ident):
        with self.store.connect() as db:
            result = self._asset(db, ident)
            result["points"] = [json.loads(row["body"]) for row in db.execute(
                "SELECT body FROM equipment_points WHERE equipment_id=? ORDER BY point_id", (ident,)
            )]
            result["maintenance"] = [
                json.loads(row["body"]) | {"recorded_by": row["recorded_by"], "recorded_at": row["created_at"]}
                for row in db.execute("SELECT * FROM equipment_maintenance WHERE equipment_id=? ORDER BY created_at DESC LIMIT 100",
                                      (ident,))
            ]
            return result

    def maintenance(self, actor, ident, value):
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._asset(db, ident)
            old = db.execute("SELECT body FROM equipment_maintenance WHERE equipment_id=? AND work_order=?",
                             (ident, value.work_order)).fetchone()
            if old:
                if Maintenance.model_validate_json(old["body"]) != value:
                    raise Conflict("维修回执工单编号冲突")
                return False
            db.execute("INSERT INTO equipment_maintenance VALUES(?,?,?,?,?)",
                       (ident, value.work_order, value.model_dump_json(), actor, utcnow()))
            audit(db, actor, "equipment.maintenance_registered", ident, {"work_order": value.work_order})
            return True

    def confirm_maintenance(self, actor, ident, work_order, note):
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT body FROM equipment_maintenance WHERE equipment_id=? AND work_order=?",
                             (ident, work_order)).fetchone()
            if not row:
                raise KeyError(work_order)
            original = json.loads(row["body"])
            if original["confirmed"]:
                return False
            db.execute("UPDATE equipment_maintenance SET body=? WHERE equipment_id=? AND work_order=?",
                       (encoded(original | {"confirmed": True}), ident, work_order))
            audit(db, actor, "equipment.maintenance_confirmed", ident, {
                "work_order": work_order, "previous_confirmation": False, "evidence_ref": original["evidence_ref"],
                "note": note,
            })
            return True

    def save_limit(self, actor, limit):
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._point(db, limit.equipment_id, limit.point_id)
            previous = db.execute("SELECT * FROM equipment_limits WHERE id=? ORDER BY version DESC LIMIT 1",
                                  (limit.rule_id,)).fetchone()
            if previous and (previous["equipment_id"], previous["point_id"]) != (limit.equipment_id, limit.point_id):
                raise Conflict("规则须保持同一设备与测点")
            revision = previous["version"] if previous else 0
            if limit.expected_version != revision:
                raise Conflict("报警规则版本已更新")
            db.execute("INSERT INTO equipment_limits VALUES(?,?,?,?,?,?)", (
                limit.rule_id, revision + 1, limit.equipment_id, limit.point_id,
                limit.model_dump_json(exclude={"expected_version"}), utcnow(),
            ))
            audit(db, actor, "alarm.rule_changed", limit.rule_id, {"version": revision + 1})
            return revision + 1

    def _insert_alarm(self, db, source, event, evidence=None):
        equipment = self._asset(db, event.equipment_id)
        if event.inspection_id:
            inspection = db.execute("SELECT json_extract(body,'$.equipment_id') FROM inspections WHERE id=?",
                                    (event.inspection_id,)).fetchone()
            if not inspection or inspection[0] != equipment["equipment_id"]:
                raise Conflict("关联的质量事件须属于同一设备")
        if event.related_diagnostic_case and not db.execute(
            "SELECT 1 FROM work_batches b JOIN work_items i ON i.batch_id=b.id "
            "WHERE b.id=? AND b.kind='diagnostic' AND i.state='succeeded' "
            "AND json_extract(i.body,'$.equipment_id')=?",
            (event.related_diagnostic_case, event.equipment_id),
        ).fetchone():
            raise Conflict("关联诊断须有同一设备的已生成报告")
        details = event.model_dump(mode="json") | {"occurred_at": utc_event(event.occurred_at),
                                                   "origin": "rule" if evidence else "device", "evidence": evidence}
        body = encoded(details)
        prior = db.execute("SELECT id,body FROM alarm_events WHERE source=? AND alarm_id=?",
                           (source, event.alarm_id)).fetchone()
        if prior:
            if prior["body"] != body:
                raise Conflict("相同来源的报警号已有不同证据")
            return prior["id"], False
        ident = uuid4().hex
        db.execute("INSERT INTO alarm_events VALUES(?,?,?,?,?,?,?)",
                   (ident, source, event.alarm_id, event.equipment_id, details["occurred_at"], body, utcnow()))
        return ident, True

    def _rule_alarms(self, db, source, sample):
        if sample.quality != "good" or sample.value_type != "measured":
            return []
        rules = db.execute(
            "SELECT * FROM equipment_limits u WHERE equipment_id=? AND point_id=? AND version="
            "(SELECT max(version) FROM equipment_limits WHERE id=u.id)",
            (sample.equipment_id, sample.point_id),
        )
        ids = []
        for rule in rules:
            saved = json.loads(rule["body"])
            low, high = (Decimal(saved[key]) if saved[key] is not None else None for key in ("lower", "upper"))
            if (low is None or sample.value >= low) and (high is None or sample.value <= high):
                continue
            ref = hashlib.sha256(encoded([source, sample.event_id, rule["id"], rule["version"]]).encode()).hexdigest()
            event = Alarm(
                alarm_id=ref, equipment_id=sample.equipment_id, alarm_code=rule["id"],
                alarm_description=f"{sample.point_id} 实测 {sample.value} {sample.unit} 超出规则限值",
                severity=saved["severity"], occurred_at=sample.occurred_at,
            )
            evidence = {"sample_source": source, "sample_event_id": sample.event_id, "point_id": sample.point_id, "rule_id": rule["id"],
                        "rule_version": rule["version"], "limits": [saved["lower"], saved["upper"]]}
            alarm, _ = self._insert_alarm(db, "rule", event, evidence)
            ids.append(alarm)
        return ids

    def _insert_sample(self, db, source, sample):
        point = self._point(db, sample.equipment_id, sample.point_id)
        if point.get("value_kind", "continuous") != "continuous":
            raise Conflict("非连续量测点须通过类型化证据入口录入")
        if sample.unit != point["unit"]:
            raise Conflict("样本单位与设备测点不一致")
        value = sample.model_copy(update={"occurred_at": sample.occurred_at.astimezone(timezone.utc)})
        existing = db.execute("SELECT body FROM equipment_samples WHERE source=? AND event_id=?",
                              (source, sample.event_id)).fetchone()
        if existing:
            if Sample.model_validate_json(existing["body"]) != value:
                raise Conflict("相同来源和事件号已有不同测量")
            return False, []
        db.execute("INSERT INTO equipment_samples VALUES(?,?,?,?,?,?,?)", (
            source, sample.event_id, sample.equipment_id, sample.point_id,
            utc_event(sample.occurred_at), value.model_dump_json(), utcnow(),
        ))
        return True, self._rule_alarms(db, source, sample)

    def ingest(self, actor, kind, source, filename, raw, records):
        digest = hashlib.sha256(raw).hexdigest()
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("SELECT source,receipt FROM equipment_imports WHERE kind=? AND sha256=?", (kind, digest)).fetchone()
            if old:
                if source != old["source"]:
                    raise Conflict("该原件已经绑定其他来源")
                receipt = json.loads(old["receipt"])
                return receipt | {"replayed": True, "created": 0, "existing": receipt["created"] + receipt["existing"]}
            created, alerts = 0, []
            for record in records:
                if kind == "telemetry":
                    inserted, generated = self._insert_sample(db, source, record)
                    alerts.extend(generated)
                else:
                    ident, inserted = self._insert_alarm(db, "device:" + source, record)
                    alerts.append(ident)
                created += inserted
            receipt = {"sha256": digest, "created": created, "existing": len(records) - created,
                       "alarm_ids": list(dict.fromkeys(alerts)), "replayed": False}
            db.execute("INSERT INTO equipment_imports VALUES(?,?,?,?,?,?,?)",
                       (digest, kind, source, filename, raw, encoded(receipt), utcnow()))
            audit(db, actor, kind + ".imported", digest, receipt)
            return receipt

    def playback(self, equipment_id, point_id, since=None, until=None, limit=1000, *, board=None, order=None):
        with self.store.connect() as db:
            point = self._point(db, equipment_id, point_id)
            rows = db.execute(
                "SELECT source,occurred_at,body FROM equipment_samples WHERE equipment_id=? AND point_id=? "
                "AND (? IS NULL OR occurred_at>=?) AND (? IS NULL OR occurred_at<=?) "
                "AND (? IS NULL OR json_extract(body,'$.board_id')=?) AND (? IS NULL OR json_extract(body,'$.work_order')=?) "
                "ORDER BY occurred_at,source,event_id LIMIT ?",
                (equipment_id, point_id, since, since, until, until, board, board, order, order, limit + 1),
            ).fetchall()
            results, prior = [], None
            variation = Decimal(point["variation_limit"]) if point["variation_limit"] else None
            for row in rows[:limit]:
                item = json.loads(row["body"]) | {"source": row["source"], "occurred_at": row["occurred_at"]}
                measured = item["quality"] == "good" and item["value_type"] == "measured"
                value = Decimal(item["value"])
                item["variation"] = bool(variation and measured and prior is not None and abs(value - prior) > variation)
                prior = value if measured else None
                results.append(item)
            return {"point": point, "samples": results, "truncated": len(rows) > limit}

    @staticmethod
    def _alarm(db, ident):
        row = db.execute("SELECT * FROM alarm_events WHERE id=?", (ident,)).fetchone()
        if not row:
            raise KeyError(ident)
        history = [
            json.loads(action["body"]) | {"revision": action["revision"], "actor": action["actor"], "created_at": action["created_at"]}
            for action in db.execute("SELECT * FROM alarm_actions WHERE alarm_id=? ORDER BY revision", (ident,))
        ]
        latest = history[-1]["action"] if history else None
        return json.loads(row["body"]) | {
            "id": ident, "source": row["source"], "created_at": row["created_at"], "history": history,
            "acknowledgement_status": "acknowledged" if latest else "unacknowledged",
            "handling_status": {"assign": "in_progress", "resolve": "resolved"}.get(latest, "open"),
            "revision": len(history),
        }

    def alarm(self, ident):
        with self.store.connect() as db:
            return self._alarm(db, ident)

    def alarm_list(self, equipment_id=None, days=14):
        start = utc_event(datetime.now(timezone.utc) - timedelta(days=days))
        with self.store.connect() as db:
            ids = db.execute("SELECT id FROM alarm_events WHERE occurred_at>=? AND (? IS NULL OR equipment_id=?) "
                             "ORDER BY occurred_at DESC,id LIMIT 501", (start, equipment_id, equipment_id)).fetchall()
            events = [self._alarm(db, row["id"]) for row in ids[:500]]
            buckets, counts = {}, {}
            for alarm in reversed(events):
                key = (alarm["equipment_id"], alarm["alarm_code"], alarm["severity"], alarm["source"])
                groups = buckets.setdefault(key, [])
                occurred = datetime.fromisoformat(alarm["occurred_at"])
                new_group = not groups or (occurred - datetime.fromisoformat(groups[-1]["last_at"])).total_seconds() > 300
                if new_group:
                    groups.append({"equipment_id": key[0], "alarm_code": key[1], "severity": key[2], "source": key[3],
                                   "first_at": alarm["occurred_at"], "last_at": alarm["occurred_at"], "event_ids": []})
                groups[-1]["last_at"] = alarm["occurred_at"]
                groups[-1]["event_ids"].append(alarm["id"])
                day = occurred.date().isoformat()
                counts[day] = counts.get(day, 0) + 1
            return {
                "events": events, "truncated": len(ids) > 500, "daily": counts,
                "groups": [group for values in buckets.values() for group in values],
                "inbox": [alarm["id"] for alarm in events if alarm["severity"] in {"major", "critical"} and
                          alarm["acknowledgement_status"] == "unacknowledged"],
            }

    def alarm_action(self, actor, ident, decision):
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            event = self._alarm(db, ident)
            if event["revision"] != decision.expected_revision:
                raise Conflict("报警处置版本已变化")
            expected = {"acknowledge": "unacknowledged", "assign": "open", "resolve": "in_progress"}[decision.action]
            current = event["acknowledgement_status"] if decision.action == "acknowledge" else event["handling_status"]
            if current != expected or (decision.action == "assign" and event["acknowledgement_status"] == "unacknowledged"):
                raise Conflict("请按人工确认、开始处置和处置完成的顺序登记")
            body = decision.model_dump_json(exclude={"expected_revision"})
            db.execute("INSERT INTO alarm_actions VALUES(?,?,?,?,?)", (ident, event["revision"] + 1, body, actor, utcnow()))
            audit(db, actor, "alarm." + decision.action, ident)
            return self._alarm(db, ident)
