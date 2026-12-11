"""Live HTTP contracts with isolated SQLite, plus a 120-frame queue simulation."""

import json
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from gongtu.app import create_app
from gongtu.axi import AXIImageIdentity, AXIImport
from gongtu.contracts import Inspection
from gongtu.enterprise.queue import Queue, Worker
from gongtu.enterprise.security import Access
from gongtu.media import prepare_image
from gongtu.store import Store
from test_axi_workflow import AXIRuntime, image_bytes
from test_enterprise_knowledge import PASSWORD


class EnterpriseOperations(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.store = Store(Path(tmp) / "operations.sqlite3")
        self.runtime = AXIRuntime()
        self.app = create_app(self.runtime, self.store)
        self.client = self.enterContext(TestClient(self.app, base_url="http://127.0.0.1"))
        Access(self.store).create_user("qa-demo", "质检演练", "reviewer", PASSWORD)
        self.client.post("/api/platform/session", json={"username": "qa-demo", "password": PASSWORD}).raise_for_status()

    def post(self, path, data, status=201):
        response = self.client.post("/api/platform" + path, json=data)
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def export(self, path, form, data, status=201, name="demo.json"):
        response = self.client.post("/api/platform" + path, data=form, files={"file": (name, data)})
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def test_mapped_aoi_and_spi_link_by_precise_trace(self):
        mapping = {
            "stage": "AOI", "source": "demo-aoi",
            "fields": {"event_id": "machineEvent", "board_id": "sn", "side": "face", "location": "pad",
                       "work_order": "job", "equipment_id": "station", "machine_result": "result"},
        }
        csv = b"machineEvent,sn,face,pad,job,station,result\nAOI1,PCB001,top,U1-1,WO001,AOI-A,fail\n"
        form = {"mapping": json.dumps(mapping)}
        imported = self.export("/quality/imports", form, csv, name="mapped.csv")
        self.export("/quality/imports", form, csv, status=200, name="mapped.csv")
        invalid = form | {"mapping": json.dumps(mapping | {"source": "another"})}
        self.export("/quality/imports", invalid, csv, status=409, name="mapped.csv")
        row = self.client.get("/api/inspections/" + imported["inspection_ids"][0]).json()
        self.assertEqual((row["stage"], row["work_order"], row["equipment_id"]), ("AOI", "WO001", "AOI-A"))
        spi = [{
            "event_id": "SPI1", "board_id": "PCB001", "side": "top", "location": "U1-1", "lot": "LOT001",
            "recipe_revision": "REV01", "inspected_at": "2026-12-10T08:21:00+08:00", "machine_result": "fail",
            "feature": "volume", "unit": "%", "value": 57, "lower": 70,
        }]
        spi_receipt = self.export("/quality/imports", {"mapping": json.dumps({"source": "demo-spi", "stage": "SPI"})},
                                  json.dumps(spi).encode())
        seeded = self.client.get("/api/inspections/" + spi_receipt["inspection_ids"][0]).json()
        self.assertEqual((seeded["workflow"]["state"], seeded["measurement_checks"][0]["result"]),
                         ("awaiting_aoi", "below_lower"))

    def test_120_image_queue_failure_recovery_and_pinned_per_item_results(self):
        frames = []
        for i in range(120):
            point = {"board_id": "PAD-DEMO", "location": f"U{i}", "side": "top"}
            parent, _ = self.store.register(Inspection(source="demo", event_id=f"AOI{i}", stage="AOI", **point), None, None)
            capture = AXIImport(source="demo", event_id=f"AXI{i}", image_id=f"XR{i}", view="top_down",
                                image_scope="local_field", provenance="device_export", **point)
            raw = image_bytes(i)
            preview, meta = prepare_image(raw, raw_orientation=True)
            frame, _ = self.store.register_axi(parent, capture, raw, preview, meta | {"filename": "image.png"})
            identity = AXIImageIdentity(**point, image_sha256=self.store.get(frame)["evidence_sha256"])
            frames.append({"inspection_id": frame, "identity": identity.model_dump()})
        request = {"title": "120 张独立样例", "request_key": "q120", "items": frames}
        batch = self.post("/visual-batches", request, 202)
        self.assertEqual(len(batch["items"]), 120)
        self.assertEqual(self.post("/visual-batches", request, 200)["id"], batch["id"])
        self.post("/visual-batches", request | {"items": frames[:1]}, 409)
        queue = Queue(self.store)
        interrupted = queue.claim(time.time() - 260)
        resumed = queue.claim()
        self.assertEqual((resumed["id"], resumed["attempts"]), (interrupted["id"], 2))
        self.assertFalse(queue.complete(interrupted, lambda _db: {}))
        queue.fail(resumed, "模拟模型失败")
        with self.store.connect() as db:
            db.execute("UPDATE work_items SET ready_at=0 WHERE id=?", (resumed["id"],))
        worker = Worker(Queue(self.store), self.runtime)
        self.runtime.finish_reason = "length"
        self.assertTrue(worker.run_one())
        first_failed = self.client.get("/api/platform/tasks/" + batch["id"]).json()["items"][0]
        self.assertEqual(first_failed["state"], "failed")
        self.assertEqual(first_failed["attempts"], 3)
        self.assertEqual(self.post("/tasks/" + batch["id"] + "/retry", {}, 202)["requeued"], 1)
        self.runtime.finish_reason = "stop"
        while worker.run_one():
            pass
        done = self.client.get("/api/platform/tasks/" + batch["id"]).json()["items"]
        self.assertEqual(len([item for item in done if item["state"] == "succeeded"]), 120)
        self.assertEqual({item["result"]["model_revision"] for item in done}, {"test-pin"})
        self.assertEqual(len({item["result"]["image_sha256"] for item in done}), 120)
        self.assertEqual(done[0]["result"]["human_reviews"][0]["decision"], None)

    def test_playback_threshold_alarm_inbox_and_manual_handling(self):
        equipment = {"equipment_id": "R01", "equipment_type": "reflow_oven", "name": "演练炉",
                     "manufacturer": "DEMO", "model": "D1", "factory": "F1", "line": "L1", "components": ["炉腔"]}
        self.post("/equipment", equipment)
        self.post("/equipment/R01/points", {"point_id": "T01", "metric": "temperature", "unit": "degC",
                                          "component": "炉腔", "thermal_scope": "board", "variation_limit": 50})
        self.post("/alarms/rules", {"equipment_id": "R01", "point_id": "T01", "rule_id": "temp_high",
                                   "expected_version": 0, "upper": "220", "severity": "major"})
        start = datetime.now(timezone.utc) - timedelta(minutes=5)
        rows = [{
            "event_id": f"MEAS{i}", "equipment_id": "R01", "point_id": "T01", "unit": "degC", "value": value,
            "board_id": "PCB-1", "work_order": "WO1", "occurred_at": (start + timedelta(seconds=i*10)).isoformat(),
        } for i, value in enumerate([190, 230, 230, 190])]
        raw = json.dumps(rows).encode()
        results = self.export("/operations/imports/telemetry", {"source": "demo-profiler"}, raw)
        self.assertEqual((results["created"], len(results["alarm_ids"])), (4, 2))
        replay = self.export("/operations/imports/telemetry", {"source": "demo-profiler"}, raw, status=200)
        self.assertEqual(replay["existing"], 4)
        alarm = self.client.get("/api/platform/alarms").json()
        self.assertEqual(len(alarm["inbox"]), 2)
        self.assertEqual(len(alarm["groups"]), 1)
        point = self.client.get("/api/platform/equipment/R01/points/T01/history").json()
        self.assertEqual([row["value"] for row in point["samples"]], ["190", "230", "230", "190"])
        curve = self.client.get("/api/platform/process/reflow", params={
            "equipment_id": "R01", "point_id": "T01", "board_id": "PCB-1", "work_order": "WO1",
            "liquidus_c": "210", "since": rows[0]["occurred_at"], "until": rows[-1]["occurred_at"],
        })
        self.assertEqual(curve.status_code, 200, curve.text)
        self.assertEqual(curve.json()["time_above_liquidus_s"], "20.000")
        path = "/alarms/" + results["alarm_ids"][0] + "/actions"
        self.post(path, {"action": "assign", "expected_revision": 0, "note": "拦截越序"}, 409)
        self.post(path, {"action": "acknowledge", "expected_revision": 0, "note": "人工确认"})
        self.post(path, {"action": "assign", "expected_revision": 1, "note": "人工跟进"})
        final = self.post(path, {"action": "resolve", "expected_revision": 2, "note": "模拟处理结束"})
        self.assertEqual((final["handling_status"], final["origin"], final["revision"]), ("resolved", "rule", 3))
