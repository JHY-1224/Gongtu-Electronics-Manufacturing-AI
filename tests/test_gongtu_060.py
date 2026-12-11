"""Evidence, authorization, recovery and lookup tests for the 0.6.0 knowledge center."""

import hashlib
import json
import tempfile
import time
import unittest
from io import BytesIO
from pathlib import Path
from threading import Event, Thread
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image

from gongtu.app import create_app
from gongtu.enterprise.industrial_images import IndustrialImages
from gongtu.enterprise.knowledge import Knowledge
from gongtu.enterprise.knowledge_ingest import DocumentIngest
from gongtu.enterprise.queue import LEASE_SECONDS, Queue, Worker
from gongtu.enterprise.security import Access
from gongtu.mock.fixtures import make_image
from gongtu.runtime import LocalRuntime, RuntimeFailure
from gongtu.store import Store
from test_enterprise_knowledge import PASSWORD
from test_workbench import StubRuntime
import test_demo_integration as demo

API = "/api/platform"
CENTER = API + "/knowledge-center"
IMAGE_PATH = CENTER + "/images"
BATCH_PATH = CENTER + "/visual-batches"
RAW_IMAGE = make_image("AOI", "VISUAL-060")


def image_meta(number=1, raw=RAW_IMAGE):
    key = f"PIC-{number}"
    return {"image_id": key, "factory_id": "F-060", "line_id": "LINE-060", "equipment_id": "AOI-060",
            "equipment_model": "V-100", "product_sn": key, "board_id": "BOARD-" + key, "work_order_id": "ORDER-060",
            "process_code": "AOI", "source_system": "DEMO-MES", "source_record_id": key,
            "capture_time": "2026-12-11T10:00:00+08:00", "image_type": "AOI",
            "original_sha256": hashlib.sha256(raw).hexdigest()}


def document_meta(**changes):
    return {"space": "pcba", "title": "回流与锡膏检查", "source_ref": "SOP-060", "source_version": "R3",
            "published_date": "2026-12-10", "acquired_date": "2026-12-11", "license": "合成测试资料",
            "factory_id": "F-060", "line_id": "LINE-060", "equipment_model": "T-100",
            "process_ref": "SPI", "source_system": "QA-DOCS"} | changes


class KnowledgeRuntime(StubRuntime):
    vision_response = {"description": "", "facts": ["可见合成图包含一条横向浅色连线"],
                       "candidates": [{"label": "待核连线", "box": [100, 150, 300, 350]}],
                       "uncertainties": ["缺少同点实测"]}

    def ask(self, system, prompt, frame, **kwargs):
        if "字段固定" in prompt:
            return {"answer": json.dumps(self.vision_response, ensure_ascii=False), "model": "test-vision",
                    "revision": "vision-test", "elapsed_ms": 1, "finish_reason": "stop"}
        if "逐字转写" in system:
            return {"answer": "SCAN 060 SPI 原件文字", "model": "test-ocr",
                    "revision": "ocr-test", "elapsed_ms": 1, "finish_reason": "stop"}
        return super().ask(system, prompt, frame)


class KnowledgeCenterTests(unittest.TestCase):
    def setUp(self):
        scratch = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Store(scratch / "isolated.sqlite3")
        self.runtime = KnowledgeRuntime()
        app = create_app(self.runtime, self.store)
        self.queue = Queue(self.store)
        knowledge = Knowledge(self.store)
        self.documents = DocumentIngest(knowledge, self.queue, self.runtime)
        self.images = IndustrialImages(knowledge, self.queue, self.runtime)
        self.worker = Worker(self.queue, self.runtime, {
            "knowledge_document": self.documents.run, "knowledge_image": self.images.run,
        })
        acl = Access(self.store)
        for username, role in (("op", "operator"), ("qa", "reviewer"), ("reader", "viewer"), ("second", "operator")):
            user = username + "-demo"
            acl.create_user(user, username, role, PASSWORD)
            client = self.enterContext(TestClient(app, base_url="http://localhost"))
            client.post(API + "/session", json={"username": user, "password": PASSWORD}).raise_for_status()
            setattr(self, username, client)

    def ok(self, response, expected=200):
        self.assertEqual(response.status_code, expected, response.text)
        return response.json()

    def upload_doc(self, metadata=None, data=b"SPI AOI zinc paste SOP 060.", name="sheet.txt"):
        return self.op.post(CENTER + "/documents", data={"metadata": json.dumps(metadata or document_meta())},
                            files={"file": (name, data)})

    def publish(self, ident, version=1, prior=None):
        route = f"{API}/knowledge/{ident}/versions/{version}/decision"
        for decision in ("approve", "publish"):
            self.ok(self.qa.post(route, json={"action": decision, "expected_active": prior, "reason": "核对原始证据"}))
        return route

    def make_batch(self, entries=None, key="daily"):
        spec = {"request_key": key, "title": "日图像归档", "capture_day": "2026-12-11",
                "images": entries or [image_meta()]}
        return self.ok(self.op.post(BATCH_PATH, json=spec), 201)["id"], spec

    def image_upload(self, batch, number=1, raw=RAW_IMAGE, expected=202):
        return self.ok(self.op.post(f"{BATCH_PATH}/{batch}/items/{number}", files={"file": ("board.png", raw)}), expected)

    def test_document_async_provenance_all_search_modes_and_private_version(self):
        metadata = document_meta(visibility="restricted")
        doc = self.ok(self.upload_doc(metadata), 202)
        ident = doc["id"]
        route = f"{API}/knowledge/{ident}/versions/1"
        state = doc["versions"][0]["processing"]
        self.assertEqual(state["job"]["state"], "queued")
        self.assertEqual(self.qa.post(route + "/decision", json={"action": "approve", "expected_active": None,
                                                               "reason": "尚无提取内容"}).status_code, 409)
        self.assertTrue(self.worker.run_one())
        ready = self.ok(self.op.get(route))
        self.assertEqual(ready["versions"][0]["processing"]["job"]["state"], "succeeded")
        self.assertEqual(ready["versions"][0]["metadata"]["license"], metadata["license"])
        self.assertEqual(self.ok(self.upload_doc(metadata))["id"], ident)
        self.publish(ident)
        for mode in ("hybrid", "full_text", "vector", "keyword"):
            query = {"q": "SPI paste", "mode": mode, "process_ref": "SPI", "source_system": "QA-DOCS",
                     "equipment_model": "T-100", "version": "1", "factory_id": "F-060"}
            match = self.ok(self.op.get(API + "/knowledge/search", params=query))["results"][0]
            self.assertEqual(match["id"], ident)
            self.assertEqual(match["original_url"], route + "/original")
            self.assertFalse(self.ok(self.reader.get(API + "/knowledge/search", params=query))["results"])
        self.assertEqual(self.reader.get(route + "/original").status_code, 404)
        self.assertEqual(self.op.get(route + "/original").content, b"SPI AOI zinc paste SOP 060.")

    def test_scan_pipeline_and_invalid_document_retains_original(self):
        temp = BytesIO()
        Image.new("RGB", (160, 75), "white").save(temp, "PDF")
        scanned = self.ok(self.upload_doc(data=temp.getvalue(), name="scan.pdf"), 202)
        self.assertTrue(self.worker.run_one())
        read = self.ok(self.op.get(f"{API}/knowledge/{scanned['id']}/versions/1"))
        self.assertEqual(read["versions"][0]["processing"]["method"], "pdf_text_and_ocr")
        self.assertIn("原件文字", read["chunks"][0]["text"])
        invalid = self.ok(self.upload_doc(document_meta(title="坏 JSON"), data=b"{ bad", name="bad.json"), 202)
        self.assertTrue(self.worker.run_one())
        row = self.ok(self.op.get(f"{API}/knowledge/{invalid['id']}/versions/1"))
        self.assertEqual(row["versions"][0]["processing"]["job"]["state"], "failed")
        self.assertEqual(self.op.get(f"{API}/knowledge/{invalid['id']}/versions/1/original").content, b"{ bad")
        self.assertEqual(self.ok(self.qa.get(CENTER + "/summary"))["document_failures"], 1)

    def test_image_batch_immutability_review_release_and_retraction(self):
        batch, spec = self.make_batch([image_meta(1), image_meta(2)])
        first = self.image_upload(batch)
        ident = first["id"]
        self.assertEqual(self.ok(self.op.post(BATCH_PATH, json=spec))["uploaded"], 1)
        self.assertEqual(self.ok(self.qa.get(CENTER + "/summary"))["unreceived"], 1)
        self.assertEqual(self.op.post(f"{BATCH_PATH}/{batch}/items/2", files={"file": ("wrong.png", b"wrong")}).status_code, 409)
        self.assertEqual(self.image_upload(batch, expected=200)["id"], ident)
        self.image_upload(batch, 2)
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM industrial_image_originals").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT count(*) FROM industrial_images").fetchone()[0], 2)
        self.assertEqual(self.second.get(f"{IMAGE_PATH}/{ident}/original").status_code, 404)
        self.assertTrue(self.worker.run_one())
        self.assertTrue(self.worker.run_one())
        row = self.ok(self.op.get(f"{IMAGE_PATH}/{ident}"))
        self.assertEqual(row["processing"]["result"]["description_origin"], "first_observation")
        self.assertEqual(row["processing"]["result"]["candidates"][0]["pixels_xyxy"], [32, 30, 96, 70])
        self.assertEqual(self.ok(self.qa.get(IMAGE_PATH, params={"review_state": "awaiting_review"}))["images"][0]["state"], "succeeded")
        promote = f"{IMAGE_PATH}/{ident}/cases"
        proposal = {"title": "已确认连线样例", "expected_review": 1}
        self.assertEqual(self.op.post(promote, json=proposal).status_code, 409)
        review = f"{IMAGE_PATH}/{ident}/reviews"
        confirmed = {"expected_revision": 0, "decision": "confirmed", "note": "复核原件",
                     "confirmed_facts": ["已核实浅色连线候选需要工程复查"]}
        self.assertEqual(self.op.post(review, json=confirmed).status_code, 403)
        self.ok(self.qa.post(review, json=confirmed), 201)
        self.ok(self.qa.post(review, json=confirmed))
        result = self.ok(self.op.post(promote, json=proposal), 201)
        doc = result["document_id"]
        self.publish(doc)
        self.assertEqual(self.reader.get(row["original_url"]).content, RAW_IMAGE)
        self.assertIsNone(self.ok(self.reader.get(f"{IMAGE_PATH}/{ident}"))["processing"]["result"])
        endpoint = IMAGE_PATH + "/appearance"
        results = self.ok(self.reader.post(endpoint, params={"factory_id": "F-060"}, files={"file": ("query.png", RAW_IMAGE)}))
        self.assertEqual([(image["id"], image["version"]) for image in results["results"]], [(ident, 1)])
        self.ok(self.qa.post(review, json={"expected_revision": 1, "decision": "needs_evidence", "note": "需要补拍"}), 201)
        self.assertEqual(self.reader.get(row["original_url"]).status_code, 404)
        self.assertFalse(self.ok(self.reader.post(endpoint, files={"file": ("query.png", RAW_IMAGE)}))["results"])
        self.assertFalse(self.ok(self.reader.get(API + "/knowledge/search", params={"q": "连线"}))["results"])

    def test_lease_recovery_and_retry_history(self):
        batch, _ = self.make_batch()
        ident = self.image_upload(batch)["id"]
        first = self.queue.claim()
        clock = time.time() + LEASE_SECONDS + 1
        recovered = self.queue.claim(clock=clock)
        self.assertEqual(recovered["id"], first["id"])
        self.assertFalse(self.queue.complete(first, lambda _db: {"broken": True}))
        self.queue.fail(recovered, "模拟识读超时", terminal=True)
        current = self.ok(self.op.get(f"{IMAGE_PATH}/{ident}"))
        self.assertEqual([row["message"] for row in current["processing"]["failures"]], ["工作进程租约到期", "模拟识读超时"])
        self.ok(self.op.post(f"{API}/tasks/{current['job_id']}/retry", json={}), 202)
        self.assertTrue(self.worker.run_one())
        current = self.ok(self.op.get(f"{IMAGE_PATH}/{ident}"))
        self.assertEqual(current["processing"]["state"], "succeeded")
        self.assertEqual(len(current["processing"]["failures"]), 2)

    def test_alarm_card_requires_real_manual_locator_and_existing_release(self):
        manual = self.ok(self.upload_doc(data=b"Alarm FAN-I evidence and check"), 202)["id"]
        self.assertTrue(self.worker.run_one())
        self.publish(manual)
        locator = self.ok(self.op.get(f"{API}/knowledge/{manual}/versions/1"))["chunks"][0]["locator"]
        payload = {"title": "风机电流报警", "equipment_model": "T-100", "alarm_code": "FAN-I",
                   "description": "电流异常", "trigger": "按已发布手册核对", "possible_causes": ["待核负载"],
                   "checks": ["依照手册记录测点和运行状态"], "manual_document_id": manual, "manual_version": 1,
                   "manual_locator": locator, "applicable_version": "R3"}
        route = CENTER + "/alarm-cards"
        self.assertEqual(self.op.post(route, json=payload | {"manual_locator": "不存在"}).status_code, 422)
        result = self.ok(self.op.post(route, json=payload), 201)
        self.publish(result["id"])
        hits = self.ok(self.reader.get(API + "/knowledge/search",
                                      params={"q": "电流异常", "kind": "alarm_card", "equipment_model": "T-100"}))
        self.assertEqual(hits["results"][0]["id"], result["id"])
        self.assertEqual(result["versions"][0]["processing"]["manual"]["locator"], locator)

    def test_background_inference_yields_to_one_waiting_interactive_request(self):
        with patch("gongtu.runtime.RUNTIME", Path(self.store.path).parent):
            runtime = LocalRuntime()
        runtime._enter_model(background=True, interactive=False)
        acquired, finished = Event(), Event()

        def incoming():
            try:
                runtime._enter_model(background=False, interactive=True)
                acquired.set()
                runtime.slot.release()
            finally:
                finished.set()

        thread = Thread(target=incoming, daemon=True)
        thread.start()
        deadline = time.monotonic() + 2
        try:
            while not runtime._foreground_waiter.locked() and time.monotonic() < deadline:
                time.sleep(.01)
            self.assertTrue(runtime._foreground_waiter.locked())
            with self.assertRaises(RuntimeFailure) as blocked:
                runtime._enter_model(background=True, interactive=False)
            self.assertEqual(blocked.exception.status, 429)
        finally:
            with runtime._admission:
                runtime._background_running = False
                runtime.slot.release()
        self.assertTrue(finished.wait(2) and acquired.is_set())


class DynamicSourceTests(unittest.TestCase):
    setUp = demo.WorkbenchDemoTests.setUp
    configure = demo.WorkbenchDemoTests.configure
    all_sources = demo.WorkbenchDemoTests.all_sources
    sync = demo.WorkbenchDemoTests.sync
    ok = demo.WorkbenchDemoTests.ok
    run_scenario = demo.WorkbenchDemoTests.run_scenario

    def test_receive_authoritative_mes_images_without_retyping_identity(self):
        self.sync("mes", as_of="2026-12-10T01:25:59Z")
        route = BATCH_PATH + "/mes"
        body = {"request_key": "mes-day", "capture_day": "2026-12-10", "line_id": "SMT-L01"}
        batch = self.ok(self.op.post(route, json=body), 201)
        self.assertEqual(batch["expected"], 1)
        self.assertEqual(self.ok(self.op.post(route, json=body))["id"], batch["id"])
        row = next(item for item in batch["items"] if item["metadata"]["image_id"] == "AOI-001")
        self.assertEqual(row["metadata"]["equipment_id"], "AOI-01")
        target = f"{BATCH_PATH}/{batch['id']}/items/{row['position']}/from-mes"
        result = self.ok(self.op.post(target, json={}), 202)
        self.assertEqual(result, self.ok(self.op.post(target, json={})))
        returned = self.op.get(f"{IMAGE_PATH}/{result['id']}/original")
        self.assertEqual(hashlib.sha256(returned.content).hexdigest(), row["metadata"]["original_sha256"])
        self.sync("mes")
        extended = self.ok(self.op.post(route, json=body), 201)
        self.assertEqual(extended["expected"], 4)
        self.assertNotEqual(extended["id"], batch["id"])
        same = next(item for item in extended["items"] if item["metadata"]["image_id"] == "AOI-001")
        reused = self.ok(self.op.post(f"{BATCH_PATH}/{extended['id']}/items/{same['position']}/from-mes", json={}), 202)
        self.assertEqual(reused["id"], result["id"])
        meta = row["metadata"] | {"product_sn": "WRONG", "capture_time": "2026-12-10T09:30:00+08:00"}
        forged = self.ok(self.op.post(BATCH_PATH, json={"title": "错板", "request_key": "forged",
                                                       "capture_day": "2026-12-10", "images": [meta]}), 201)
        bad = f"{BATCH_PATH}/{forged['id']}/items/1/from-mes"
        self.assertEqual(self.op.post(bad, json={}).status_code, 409)

    def test_structured_model_filter_and_reviewed_experience_provenance(self):
        self.all_sources()
        query = {"kind": "alarm", "since": demo.START, "until": demo.STOP, "equipment_model": "DEMO-reflow_oven"}
        events = self.ok(self.op.get(CENTER + "/equipment-events", params=query))
        self.assertEqual(events["mode"], "structured")
        self.assertEqual(events["records"][0]["fields"]["code"], "DEMO-FAN-HIGH")
        telemetry = self.ok(self.op.get(CENTER + "/equipment-events", params=query | {"kind": "telemetry", "code": "FAN_I"}))
        self.assertTrue(all(r["fields"]["measurement_code"] == "FAN_I" for r in telemetry["records"]))
        self.assertTrue(telemetry["records"])
        status = self.ok(self.op.get(CENTER + "/equipment-events", params=query | {"kind": "status", "code": "warning"}))
        self.assertEqual(status["records"][0]["fields"]["state"], "warning")
        generic = {"title": "设备和工艺异常核对", "supporting": ["同板实际证据"], "unknown": ["现场原因待确认"]}
        fault = self.ok(self.op.post(API + "/learning", json=generic | {
            "source_kind": "retested_fault", "source_id": "RT-1", "equipment_id": "AOI-01"
        }), 201)
        record = fault["document"]
        chunks = " ".join(entry["text"] for entry in record["chunks"])
        self.assertIn("pass", chunks)
        run, _ = self.run_scenario("joint", sn="SN-DEMO-001")
        case = generic | {"source_kind": "reviewed_process_anomaly", "source_id": run}
        self.assertEqual(self.op.post(API + "/learning", json=case).status_code, 409)
        self.ok(self.qa.post(f"{API}/diagnostics/{run}/reviews", json={
            "decision": "accepted", "expected_revision": 0, "note": "审核证据完整"
        }), 201)
        saved = self.ok(self.op.post(API + "/learning", json=case), 201)["document"]
        archive = self.op.get(f"{API}/knowledge/{saved['id']}/versions/1/original").raise_for_status().json()
        self.assertEqual(archive["source_evidence"]["human_review"]["actor"], "reviewer")
        self.assertNotIn("possible_causes", archive["source_evidence"])
