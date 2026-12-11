"""Mapped inspection exports and explicit board/point trace queries."""

import hashlib
import json
from typing import Literal

from pydantic import Field, ValidationError

from ..contracts import Contract, Identity, Inspection, Measurement
from ..workflow import Conflict
from .files import FileIssue
from .security import audit, utcnow

MEASURE = {"feature", "unit", "value", "lower", "upper"}


class QualityMap(Contract):
    stage: Literal["SPI", "AOI"]
    source: Identity
    fields: dict[Identity, Identity] = Field(default_factory=dict, max_length=40)


def normalize_rows(rows, config):
    events = {}
    allowed = set(Inspection.model_fields) | MEASURE
    if unknown := set(config.fields) - allowed:
        raise FileIssue("映射目标字段未知：" + "、".join(sorted(unknown)))
    for index, raw in enumerate(rows, 1):
        try:
            if config.fields:
                missing = set(config.fields.values()) - raw.keys()
                if missing:
                    raise FileIssue("缺映射原字段：" + "、".join(sorted(missing)))
                current = {key: raw[source] for key, source in config.fields.items()}
            else:
                current = raw.copy()
            current = {key: value for key, value in current.items() if value != "" and value is not None}
            current.update(source=config.source, stage=config.stage)
            single = {key: current.pop(key) for key in MEASURE if key in current}
            if single:
                if "measurement" in current or "measurements" in current:
                    raise FileIssue("每行只能使用一种量测表示")
                current["measurements"] = [single]
            entry = Inspection.model_validate(current)
            if not entry.location:
                raise FileIssue("批量检测须定位到确切位号或焊盘")
            measures = entry.measurement_checks()
            identity = entry.model_copy(update={"measurement": None, "measurements": []})
            previous, stored = events.setdefault(entry.event_id, (identity, {}))
            if previous != identity:
                raise FileIssue("同一来源事件的板件、点位或生产标识冲突")
            for measure in measures:
                item = Measurement.model_validate({k: measure[k] for k in MEASURE})
                if item.feature in stored and stored[item.feature] != item:
                    raise FileIssue("同名量测含不同值或限值")
                stored[item.feature] = item
            if len(stored) > 12:
                raise FileIssue("单事件至多 12 个量测项")
            if config.stage == "SPI" and (
                not all((entry.lot, entry.recipe_revision, entry.inspected_at)) or not stored
            ):
                raise FileIssue("SPI 需要批次、配方、实际时间及量测")
        except (ValidationError, FileIssue) as error:
            details = "、".join(e["msg"] for e in error.errors()) if isinstance(error, ValidationError) else str(error)
            raise FileIssue(f"第 {index} 条记录：{details}") from error
    return [event.model_copy(update={"measurements": [values[key] for key in sorted(values)]})
            for event, values in events.values()]


def ingest(store, actor, cfg, raw, filename, entries):
    digest = hashlib.sha256(raw).hexdigest()
    config = cfg.model_dump_json()
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        found = db.execute("SELECT mapping,receipt FROM quality_imports WHERE sha256=?", (digest,)).fetchone()
        if found:
            if QualityMap.model_validate_json(found["mapping"]) != cfg:
                raise Conflict("同一文件已使用其他来源或字段映射")
            receipt = json.loads(found["receipt"])
            return receipt | {"created": 0, "existing": len(receipt["inspection_ids"]), "replayed": True}
        ids, created = [], 0
        for entry in entries:
            ident, new = store._register(db, entry)
            ids.append(ident)
            created += new
        if cfg.stage == "SPI":
            saved = db.execute("SELECT 1 FROM spi_imports WHERE sha256=?", (digest,)).fetchone()
            if saved:
                old_ids = {row["inspection_id"] for row in db.execute(
                    "SELECT inspection_id FROM spi_import_entries WHERE sha256=?", (digest,)
                )}
                if set(ids) != old_ids:
                    raise Conflict("该原文件已有其他 SPI 映射")
            else:
                db.execute("INSERT INTO spi_imports VALUES(?,?,?,?)", (digest, filename, raw, utcnow()))
                db.executemany("INSERT INTO spi_import_entries VALUES(?,?,?)",
                               ((digest, ident, i) for i, ident in enumerate(ids)))
        receipt = {"sha256": digest, "stage": cfg.stage, "inspection_ids": ids,
                   "created": created, "existing": len(ids) - created, "replayed": False}
        db.execute("INSERT INTO quality_imports VALUES(?,?,?,?,?,?,?,?)",
                   (digest, cfg.stage, cfg.source, filename, raw, config, json.dumps(receipt), utcnow()))
        audit(db, actor["username"], "quality.imported", digest, receipt)
        return receipt


def trend(store, days):
    with store.connect() as db:
        return [dict(row) for row in db.execute(
            "SELECT date(created_at) AS day,json_extract(body,'$.stage') AS stage,count(*) AS events,"
            "sum(json_extract(body,'$.machine_result')='fail') AS machine_fail "
            "FROM inspections WHERE date(created_at)>=date('now',?) GROUP BY day,stage ORDER BY day,stage",
            (f"-{days - 1} days",),
        )]


def defect_trend(store, days):
    with store.connect() as db:
        return [dict(row) for row in db.execute(
            "SELECT date(l.created_at) AS day,json_extract(l.body,'$.category') AS category,"
            "COUNT(*) AS candidates,COUNT(DISTINCT l.inspection_id) AS image_events,"
            "SUM(CASE WHEN json_extract(r.body,'$.decision')='confirmed_defect' THEN 1 ELSE 0 END) AS confirmed,"
            "SUM(CASE WHEN json_extract(r.body,'$.decision')='false_call' THEN 1 ELSE 0 END) AS excluded "
            "FROM axi_locations l LEFT JOIN axi_reviews r ON r.location_id=l.id AND r.revision="
            "(SELECT max(revision) FROM axi_reviews WHERE location_id=l.id) "
            "WHERE date(l.created_at)>=date('now',?) GROUP BY day,category ORDER BY day,category",
            (f"-{days - 1} days",),
        )]
