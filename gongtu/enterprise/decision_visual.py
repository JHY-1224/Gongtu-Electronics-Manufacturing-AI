"""Read-only same-board optical and X-ray evidence with explicit comparison scope."""

from collections import defaultdict
from datetime import datetime
from typing import Literal
from urllib.parse import quote

from fastapi import HTTPException
from pydantic import model_validator

from ..contracts import Identity
from ..mock.fixtures import DEMO
from .decision_math import DECISION_VERSION, source_ref
from .decision_process import TimeRange, board_link
from .source_adapters import utc
from .traceability import exact, fields


class VisualQuery(TimeRange):
    work_order: Identity
    sn: Identity
    board_id: Identity
    control_sn: Identity | None = None
    stage: Literal["SPI", "AOI", "AXI"] | None = None

    @model_validator(mode="after")
    def distinct(self):
        if self.control_sn == self.sn:
            raise ValueError("对照板须具有独立 SN")
        return self


class VisualAnalysis:
    def __init__(self, process, images, knowledge):
        self.process, self.traces, self.store = process, process.traces, process.store
        self.images, self.knowledge = images, knowledge

    def trace(self, since, until, order, sn, board_id=None, snapshot=None):
        data = self.traces.products(since, until, sn=sn, board_id=board_id, work_order=order,
                                   snapshot=snapshot, page_size=1)
        if data["total"] != 1:
            raise HTTPException(409 if data["total"] else 404, "没有唯一的同板证据")
        return data["traces"][0], data["snapshot"]

    def evidence(self, trace, stage=None):
        results = []
        stages = {stage} if stage else {"SPI", "AOI", "AXI"}
        events = {fields(row)["process_event_id"]: row for row in trace["events"]}
        for row in trace["inspections"]:
            item = fields(row)
            if item["stage"] not in stages:
                continue
            image = item.get("image")
            source = source_ref(row)
            result = {
                "stage": item["stage"], "side": item["side"], "location": item["location"],
                "equipment_id": item["equipment_id"], "machine_result": item["machine_result"],
                "human_review": item.get("review"), "defect": item.get("defect"),
                "source": source, "passage": source_ref(events[item["process_event_id"]]),
                "modality": "xray" if item["stage"] == "AXI" else "optical",
                "defect_scope": "source_xray_field" if item["stage"] == "AXI" else "visible_surface",
            }
            if image:
                url = f"/api/platform/source-image/{item['stage'].lower()}/{quote(row['source_record_id'],safe='')}"
                result.update(original_url=url, preview_url=url+"?preview=true", sha256=image["sha256"],
                              regions=image.get("boxes", []), region_frame="original_pixels",
                              region_authority="source_annotations")
            results.append(result)
        return results

    def equipment_context(self, trace, records, until, snapshot):
        events = {row["source_record_id"]: row for row in trace["events"]}
        result = []
        for reference in dict.fromkeys(row["passage"]["id"] for row in records):
            passage = events[reference]
            target = fields(passage)
            start = datetime.fromisoformat(passage["event_time"])
            stop = min((datetime.fromisoformat(row["event_time"]) for row in events.values()
                        if row["event_time"] > passage["event_time"]), default=until)
            item = {"passage": source_ref(passage), "equipment_id": target["equipment_id"],
                    "scope": "same_verified_device_from_passage_to_next_board_event",
                    "since": utc(start), "until_exclusive": utc(stop), "state": "missing", "readings": []}
            if stop > start:
                data = self.traces.equipment(target["equipment_id"], start, stop, snapshot=snapshot)
                if data["asset"] and exact(fields(data["asset"]), target, ("equipment_id", "station_id", "line_id")):
                    readings = [fields(row) | {"reference": source_ref(row)} for row in data["measurements"]
                                if datetime.fromisoformat(row["event_time"]) < stop
                                and fields(row).get("measurement_code") != "BOARD_TEMP"
                                and exact(fields(row), target, ("equipment_id", "line_id"))]
                    item.update(state="observed" if readings else "missing", readings=readings[:100],
                                observed_count=len(readings), truncated=len(readings) > 100)
                else:
                    item["state"] = "identity_unverified"
            result.append(item)
        return result

    def workspace_evidence(self, actor, identity, since, until, stage):
        with self.store.connect() as db:
            rows = db.execute(
                "SELECT id FROM inspections WHERE json_extract(body,'$.work_order')=? "
                "AND json_extract(body,'$.product_sn')=? AND json_extract(body,'$.board_id')=? "
                "ORDER BY created_at DESC LIMIT 101",
                (identity["work_order"], identity["sn"], identity["board_id"]),
            ).fetchall()
        records = []
        for entry in rows[:100]:
            item = self.store.get(entry["id"])
            if item["stage"] not in ({stage} if stage else {"AOI", "SPI", "AXI"}):
                continue
            if item.get("inspected_at"):
                if not since <= datetime.fromisoformat(item["inspected_at"]) <= until:
                    continue
            if not item.get("image_url") and not item.get("axi"):
                continue
            result = {name: item.get(name) for name in ("id","event_id","stage","side","location","equipment_id",
                                                       "review","review_history","machine_result","inspected_at")}
            result["time_status"] = "recorded" if item.get("inspected_at") else "unknown"
            result.update(preview_url=item.get("image_url"), sha256=item.get("evidence_sha256"), authority="workspace_ledger")
            if item.get("axi"):
                raw = item["axi"]
                result.update(original_url=f"/api/inspections/{item['id']}/axi/original",
                              regions=raw["candidates"], region_frame="original_pixels")
            records.append(result)
        catalog = self.images.catalog(actor, {"work_order_id":identity["work_order"],"product_sn":identity["sn"],
            "board_id":identity["board_id"],"since":since,"until":until, "image_type": stage}, limit=101)
        archive = [{"id": row["id"], "metadata": row["metadata"], "review": row["review"], "state": row["state"],
                    "original_url": f"/api/platform/knowledge-center/images/{row['id']}/original"} for row in catalog[:100]]
        return {"ledger": records, "image_archive": archive, "ledger_truncated":len(rows)>100,
                "archive_truncated":len(catalog)>100}

    def run(self, query, actor, *, snapshot=None):
        trace, snapshot = self.trace(query.since, query.until, query.work_order, query.sn, query.board_id, snapshot)
        identity = board_link(trace)
        records = self.evidence(trace, query.stage)
        point_groups = defaultdict(list)
        for record in records:
            point_groups[(record["side"], record["location"])].append({
                "stage": record["stage"], "record": record["source"]["id"], "modality": record["modality"],
            })
        labels = sorted({r["defect"] for r in records if r.get("defect") and r["human_review"]=="confirmed_defect"})
        search = " ".join(labels) if labels else "AOI SPI AXI 缺陷 复判"
        cases = self.knowledge.search(search, space="vision", limit=5, actor=actor)
        if query.control_sn:
            other, _ = self.trace(query.since, query.until, query.work_order, query.control_sn, snapshot=snapshot)
            if not exact(fields(other["product"]), fields(trace["product"]), ("batch","line_id","model_id")):
                raise HTTPException(422, "对照板须属于同线同批同型号")
            comparison = self.evidence(other, query.stage)
            target_devices = {(row["stage"], row["equipment_id"]) for row in records}
            comparison = [row for row in comparison if (row["stage"], row["equipment_id"]) in target_devices]
            control = {"board":board_link(other),"records":comparison,
                       "labels":"independent_machine_and_human_observations"}
        else:
            control = None
        return dict(DEMO, calculation_version=DECISION_VERSION, scope=query.model_dump(mode="json"), snapshot=snapshot,
                    board=identity, records=records, control=control, cases=cases,
                    point_groups=[{"side":key[0],"location":key[1],"observations":rows,
                                   "association":"physical_location_no_image_registration"} for key, rows in point_groups.items()],
                    workspace=self.workspace_evidence(actor, identity, query.since, query.until, query.stage) if actor else {},
                    equipment_context=self.equipment_context(trace, records, query.until, snapshot),
                    verified_board_temperature=self.process.reflow(trace, snapshot, actor))
