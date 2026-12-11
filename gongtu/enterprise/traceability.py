"""Structured product and equipment evidence from synchronized APIs."""

import json
import sqlite3

from fastapi import HTTPException

from ..runtime import RuntimeFailure
from .source_adapters import utc

from ..mock.fixtures import DEMO
from .sources import Sources

INSPECTIONS = ("inspections/spi", "inspections/aoi", "inspections/axi", "inspections/electrical")
STAGES = {"SPI", "AOI", "AXI", "ICT", "FCT"}


def fields(row):
    return row["fields"]


def exact(left, right, names):
    return all(left.get(key) is not None and left[key] == right.get(key) for key in names)


class Traceability:
    def __init__(self, sources):
        self.sources = sources

    @staticmethod
    def snapshot(db):
        return db.execute("SELECT coalesce(max(rowid),0) FROM source_records").fetchone()[0]

    def products(self, since, until, *, sn=None, board_id=None, work_order=None, equipment_id=None, batch=None,
                 page=1, page_size=25, snapshot=None, comparison=None, control=None):
        criteria = {"sn": sn, "board_id": board_id, "work_order": work_order, "batch": batch}
        if not any(criteria.values()) and not equipment_id:
            raise HTTPException(422, "请至少输入产品 SN、板号、工单、批次或设备编号")
        with self.sources.store.connect() as db:
            db.execute("BEGIN")
            latest = self.snapshot(db)
            snapshot = latest if snapshot is None else min(latest, snapshot)
            where = ["p.source='mes'", "p.resource='products'", "p.rowid<=?"]
            args = [snapshot]
            for key, value in criteria.items():
                if value:
                    where.append("json_extract(p.body,?)=?")
                    args.extend((f"$.fields.{key}", value))
            if comparison:
                product, defect = comparison
                for key in ("batch", "line_id", "model_id"):
                    where.append("json_extract(p.body,?)=?")
                    args.extend((f"$.fields.{key}", product[key]))
                where.append("json_extract(p.body,'$.fields.sn')<>?")
                args.append(product["sn"])
                bounds = [utc(value) for value in (since, until) if value is not None]
                confirmed = ("json_extract(d.body,'$.fields.review')='confirmed_defect' "
                             "AND json_extract(d.body,'$.fields.defect')=?")
                defect_filter = self._related_filter("inspections/aoi", since, until, confirmed)
                if control is None:
                    where.append(defect_filter)
                    args.extend((snapshot, *bounds, defect))
                else:
                    where.extend((
                        "NOT " + defect_filter,
                        self._related_filter("inspections/aoi", since, until, "json_extract(d.body,'$.fields.machine_result')='pass'"),
                        self._related_filter("production-events", since, until,
                                             "json_extract(d.body,'$.fields.step')='REFLOW' AND "
                                             "json_extract(d.body,'$.fields.equipment_id')=? AND "
                                             "json_extract(d.body,'$.fields.station_id')=?"),
                    ))
                    args.extend((snapshot, *bounds, defect, snapshot, *bounds, snapshot, *bounds,
                                 control["equipment_id"], control["station_id"]))
            if equipment_id:
                where.append(self._related_filter("production-events", since, until,
                                                  "json_extract(d.body,'$.fields.equipment_id')=?"))
                args.extend((snapshot, *(utc(v) for v in (since, until) if v is not None), equipment_id))
            query = " FROM source_records p WHERE " + " AND ".join(where)
            total = db.execute("SELECT count(*)" + query, args).fetchone()[0]
            records = db.execute("SELECT p.body" + query + " ORDER BY p.rowid LIMIT ? OFFSET ?",
                                 (*args, page_size, (page - 1) * page_size)).fetchall()
            traces = [self._trace(db, json.loads(row["body"]), since, until, snapshot) for row in records]
        missing = [] if total else ["未找到符合全部输入条件的已同步产品"]
        return dict(DEMO, traces=traces, missing_information=missing, total=total, page=page,
                    page_size=page_size, snapshot=snapshot, has_more=page * page_size < total)

    @staticmethod
    def _related_filter(resource, since, until, condition):
        filters = ["d.source='mes'", f"d.resource='{resource}'", "d.rowid<=?"]
        for field in ("sn", "board_id", "work_order"):
            filters.append(f"json_extract(d.body,'$.fields.{field}')=json_extract(p.body,'$.fields.{field}')")
        if since is not None:
            filters.append("d.event_time>=?")
        if until is not None:
            filters.append("d.event_time<=?")
        filters.append(condition)
        return "EXISTS (SELECT 1 FROM source_records d WHERE " + " AND ".join(filters) + ")"

    @staticmethod
    def _bom(db, model_id, snapshot):
        try:
            rows = Sources.rows(db, "mes", "bom", model_id=model_id, snapshot=snapshot)
        except (sqlite3.Error, RuntimeFailure, HTTPException):
            return None, "error", "BOM 查询失败"
        if not rows:
            return None, "not_found", "BOM 未配置"
        if len(rows) != 1:
            return None, "error", "BOM 对应多个版本，需确认生效版本"
        bom = rows[0]
        items = fields(bom).get("items")
        if items is None or items == []:
            return bom, "empty", "暂无 BOM 明细"
        if not isinstance(items, list) or not all(
                isinstance(item, dict) and isinstance(item.get("part_id"), str) and item["part_id"].strip()
                for item in items):
            return bom, "error", "BOM 明细格式无效"
        return bom, "available", None

    def _trace(self, db, product, since, until, snapshot):
        p = fields(product)
        query = {"sn": p["sn"], "board_id": p["board_id"], "work_order": p["work_order"]}
        missing = []

        def match_one(resource, label, **criteria):
            rows = Sources.rows(db, "mes", resource, snapshot=snapshot, **criteria)
            if len(rows) == 1:
                return rows[0]
            missing.append(label + ("缺失" if not rows else "存在多个匹配"))
            return None

        order = match_one("work-orders", "同产线同批次生产工单", work_order=p["work_order"],
                          model_id=p["model_id"], line_id=p["line_id"], batch=p["batch"])
        route = match_one("process-routes", "工艺路线", route_id=p["route_id"])
        model = match_one("models", "产品型号", model_id=p["model_id"])
        bom, bom_status, bom_error = self._bom(db, p["model_id"], snapshot)
        if bom_error:
            missing.append(bom_error)
        line = match_one("lines", "生产线", line_id=p["line_id"])
        workshop = match_one("workshops", "车间", workshop_id=fields(line)["workshop_id"],
                             factory_id=fields(line)["factory_id"]) if line else None
        factory = match_one("factories", "工厂", factory_id=fields(line)["factory_id"]) if line else None
        materials = [match_one("material-lots", f"物料批次 {lot}", material_lot=lot, batch=p["batch"])
                     for lot in p["material_lots"]]
        materials = [row for row in materials if row]
        if not materials:
            missing.append("缺少可对账的物料批次")
        if bom_status == "available":
            parts = {item["part_id"] for item in fields(bom)["items"]}
            if any(fields(row)["part_id"] not in parts for row in materials):
                missing.append("存在无法与产品 BOM 对账的物料批次")
                materials = [row for row in materials if fields(row)["part_id"] in parts]
        events, stations, equipment = {}, {}, {}
        ambiguous = set()
        for row in Sources.rows(db, "mes", "production-events", **query, since=since, until=until, snapshot=snapshot):
            f = fields(row)
            if not (route and f["step"] in fields(route)["steps"] and exact(p, f, ("route_id", "line_id", "batch"))):
                missing.append(f"过站 {row['source_record_id']} 的路线或批次归属待核")
                continue
            station_id, device = f["station_id"], f["equipment_id"]
            if station_id not in stations:
                stations[station_id] = match_one("stations", f"工位 {station_id}", station_id=station_id, line_id=p["line_id"])
            key = (device, station_id)
            if key not in equipment:
                equipment[key] = match_one("equipment", f"工位设备 {device}", equipment_id=device,
                                           station_id=station_id, line_id=p["line_id"])
            if not (equipment[key] and stations[station_id]):
                continue
            event_id = f["process_event_id"]
            if event_id in events or event_id in ambiguous:
                if event_id not in ambiguous:
                    missing.append(f"过站标识 {event_id} 对应多条事实，需人工核对")
                    del events[event_id]
                    ambiguous.add(event_id)
                continue
            events[event_id] = row
        if not events:
            missing.append("指定窗口内缺少可对账的过站记录")
        inspections = []
        for resource in INSPECTIONS:
            for row in Sources.rows(db, "mes", resource, **query, since=since, until=until, snapshot=snapshot):
                f = fields(row)
                parent = events.get(f["process_event_id"])
                if parent and exact(fields(parent), f, ("equipment_id", "station_id", "line_id", "route_id", "batch")) and (
                        fields(parent)["step"] == f["stage"] and row["event_time"] >= parent["event_time"]):
                    inspections.append(row)
                else:
                    missing.append(f"检测 {row['source_record_id']} 找不到同设备同板的过站记录")
        have = {fields(row)["stage"] for row in inspections}
        for stage in sorted(STAGES - have):
            missing.append(f"窗口内缺少已关联的 {stage} 记录")
        by_id = {row["source_record_id"]: row for row in inspections}
        related = []
        parents = by_id
        for resource, identifier in (("quality-cases", "inspection_id"), ("repair-records", "quality_case_id"),
                                     ("retest-records", "repair_id")):
            valid = {}
            for row in Sources.rows(db, "mes", resource, **query, since=since, until=until, snapshot=snapshot):
                f = fields(row)
                parent = parents.get(f[identifier])
                if parent and exact(fields(parent), f, ("location", "sn", "board_id", "work_order")) and row["event_time"] >= parent["event_time"]:
                    valid[row["source_record_id"]] = row
                else:
                    missing.append(f"记录 {row['source_record_id']} 缺少有效的同点前序证据")
            related.append(list(valid.values()))
            parents = valid
        if any(fields(row)["machine_result"] == "fail" for row in inspections):
            for label, rows in zip(("质量案例", "返修单", "复测记录"), related, strict=True):
                if not rows:
                    missing.append("窗口内缺少可追溯的" + label)
        return dict(DEMO, product=product, order=order, model=model, route=route, bom=bom, bom_status=bom_status, materials=materials,
                    factory=factory, workshop=workshop, line=line, stations=[row for row in stations.values() if row],
                    equipment=[row for row in equipment.values() if row], events=list(events.values()),
                    inspections=inspections, quality_cases=related[0], repairs=related[1], retests=related[2],
                    missing_information=list(dict.fromkeys(missing)))

    def equipment(self, equipment_id, since, until, code=None, *, snapshot=None):
        with self.sources.store.connect() as db:
            db.execute("BEGIN")
            assets = Sources.rows(db, "equipment", "equipment", equipment_id=equipment_id, snapshot=snapshot)
            asset = assets[0] if len(assets) == 1 else None
            def read(resource, *, bounded=True, **criteria):
                return Sources.rows(db, "equipment", resource, equipment_id=equipment_id,
                                    since=since if bounded else None, until=until, snapshot=snapshot, **criteria)
            data = {
                "asset": asset, "measurements": read("measurements", **({"measurement_code": code} if code else {})),
                "alarms": read("alarms"), "statuses": read("equipment/status"),
                "maintenance": [row for row in read("maintenance", bounded=False)
                                if fields(row).get("confirmed") is True],
            }
        data["missing_information"] = [label for key, label in (
            ("asset", "设备档案"), ("measurements", "运行测量"), ("statuses", "设备状态"), ("maintenance", "已确认维修案例")
        ) if not data[key]]
        return dict(DEMO, **data)

