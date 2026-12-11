"""Regression coverage for the three MES defects and durable pagination."""

import hashlib
import json
from pathlib import Path
import sqlite3
import time
import unittest
from unittest.mock import patch

from fastapi import HTTPException
from fastapi.testclient import TestClient

from gongtu.enterprise.diagnostics import Diagnostics
from gongtu.enterprise.knowledge import Knowledge
from gongtu.enterprise.queue import LEASE_SECONDS, Queue, Worker
from gongtu.enterprise.scenarios import ScenarioAnalysis
from gongtu.enterprise.sources import Sources
from gongtu.enterprise.traceability import Traceability
from gongtu.mock.fixtures import generate
from gongtu.runtime import RuntimeFailure
from test_demo_integration import START, STOP, Transport
import test_demo_integration as baseline


def work_order_fixture(size, *, missing_aoi=False):
    data = generate()
    source = data["records"]
    for name, rows in source.items():
        if size < 3:
            rows[:] = [row for row in rows if not row["fields"].get("sn") or
                       int(row["fields"]["sn"][-3:]) <= size]
        templates = [row for row in rows if row["fields"].get("sn") == "SN-DEMO-003"]
        for index in range(4, size + 1):
            for row in templates:
                if missing_aoi and index == size and name == "inspections/aoi":
                    continue
                attributes = dict(row["fields"], sn=f"SN-DEMO-{index:03}", board_id=f"BOARD-{index:03}")
                if "process_event_id" in attributes:
                    attributes["process_event_id"] = attributes["process_event_id"].replace("-003", f"-{index:03}")
                original_id = row["source_record_id"]
                if name == "measurements":
                    ident = original_id.replace("BOARD-TEMP-3-", f"BOARD-TEMP-{index}-")
                else:
                    ident = original_id.replace("-003", f"-{index:03}")
                rows.append(row | {"source_record_id": ident, "fields": attributes})
    return data


def alternative_aoi(data):
    records = data["records"]
    device = next(row for row in records["equipment"] if row["source_record_id"] == "AOI-01")
    records["equipment"].append(device | {"source_record_id": "AOI-02", "fields": device["fields"] | {
        "equipment_id": "AOI-02", "name": "AOI-02"}})
    for resource in ("production-events", "inspections/aoi"):
        row = next(row for row in records[resource] if row["source_record_id"] == "AOI-002")
        row["fields"]["equipment_id"] = "AOI-02"
    return data


def mapped_fixture(data):
    for resource in ("inspections/aoi", "inspections/axi"):
        for row in data["records"][resource]:
            if "image" in row["fields"]:
                row["fields"]["VendorImage"] = row["fields"].pop("image")
    return data


class Issue051(unittest.TestCase):
    setUp = baseline.WorkbenchDemoTests.setUp
    configure = baseline.WorkbenchDemoTests.configure
    all_sources = baseline.WorkbenchDemoTests.all_sources
    sync = baseline.WorkbenchDemoTests.sync
    ok = baseline.WorkbenchDemoTests.ok
    run_scenario = baseline.WorkbenchDemoTests.run_scenario

    def upstream(self, data):
        self.transport = Transport(data)
        self.sources.client_factory = self.transport.factory

    def runner(self):
        knowledge = Knowledge(self.store)
        rules = json.loads(Path("platform/demo-equipment-rules.json").read_text())
        traces = Traceability(self.sources)
        scenarios = ScenarioAnalysis(traces, knowledge, self.runtime, rules)
        worker = Diagnostics(self.store, knowledge, self.runtime, scenarios=scenarios)
        queue = Queue(self.store)
        return traces, queue, Worker(queue, self.runtime, {"diagnostic": worker.run}), worker

    def queue_order(self, request_key="whole-order", **fields):
        body = {"request_key": request_key, "scenario": "joint", "question": "核对工单和缺测板", "since": START,
                "until": STOP, "work_order": "WO-DEMO-01"} | fields
        path = "/api/platform/diagnostic-scenarios"
        result = self.ok(self.op.post(path, json=body), 202)
        replay = self.ok(self.op.post(path, json=body))
        self.assertEqual(result["id"], replay["id"])
        return result["id"]

    def task(self, ident):
        return self.ok(self.op.get("/api/platform/tasks/" + ident))

    def test_mapped_images_with_distinct_assets_and_stage_scopes(self):
        data = mapped_fixture(alternative_aoi(generate()))
        # The same source record ID can exist in both stage resources. The asset
        # reference and SHA are retrieved in the scope of the requested stage.
        axi = data["records"]["inspections/axi"][0]
        axi["source_record_id"] = "AOI-001"
        self.upstream(data)
        configure = {"expected_version": 0, "aliases": {
            "inspections/aoi": {"image": "VendorImage"}, "inspections/axi": {"image": "VendorImage"}}}
        self.ok(self.admin.post("/api/platform/connections/mes/mappings", json=configure))
        self.sync("mes")
        hashes = []
        for stage, ident in (("aoi", "AOI-001"), ("aoi", "AOI-002"), ("axi", "AOI-001"), ("axi", "AXI-002")):
            row = next(row for row in data["records"]["inspections/" + stage] if row["source_record_id"] == ident)
            expected = row["fields"]["VendorImage"]["sha256"]
            link = f"/api/platform/source-image/{stage}/{ident}"
            response = self.viewer.get(link).raise_for_status()
            self.assertEqual(hashlib.sha256(response.content).hexdigest(), expected)
            self.assertEqual(self.viewer.get(link, params={"preview": True}).headers["content-type"], "image/png")
            hashes.append(expected)
        self.assertEqual(len(set(hashes)), 4)
        trace = self.ok(self.viewer.get("/api/platform/production/traceability", params={"sn": "SN-DEMO-002"}))
        self.assertEqual(next(row["fields"]["equipment_id"] for row in trace["traces"][0]["inspections"]
                              if row["fields"]["stage"] == "AOI"), "AOI-02")
        self.assertEqual(self.viewer.get("/api/platform/source-original/mes/AOI-001",
                                         params={"resource": "inspections/aoi"}).status_code, 200)
        with TestClient(self.app, base_url="http://localhost") as anonymous:
            self.assertEqual(anonymous.get("/api/platform/source-image/aoi/AOI-001").status_code, 401)

    def test_image_download_distinguishes_record_reference_and_missing_object(self):
        data = generate()
        del data["images"]["AOI-001"]
        self.upstream(data)
        self.sync("mes")
        for ident, explanation in (("BAD-ID", "检测记录"), ("AOI-003", "未关联"), ("AOI-001", "上游未找到")):
            response = self.viewer.get("/api/platform/source-image/aoi/" + ident)
            self.assertEqual(response.status_code, 404)
            self.assertIn(explanation, response.json()["detail"])

    def test_workorder_1_25_26_50_100_batched_and_all_products_in_report(self):
        for count in (1, 25, 26, 50, 100):
            with self.subTest(products=count):
                # Each scale uses a separate database with independent checkpoints.
                isolated = Issue051("runTest")
                isolated.setUp()
                try:
                    isolated.upstream(work_order_fixture(count, missing_aoi=count == 100))
                    isolated.all_sources()
                    traces, _, worker, _ = isolated.runner()
                    ident = isolated.queue_order()
                    started = time.perf_counter()
                    self.assertTrue(worker.run_one())
                    elapsed = (time.perf_counter() - started) * 1000
                    detail = isolated.task(ident)
                    self.assertEqual(detail["items"][0]["state"], "succeeded", detail["items"][0]["error"])
                    report = detail["items"][0]["result"]
                    self.assertEqual(report["product_count"], count)
                    self.assertEqual(len({row["sn"] for row in report["product_results"]}), count)
                    pages = detail["query_batches"]
                    self.assertEqual(len(pages), (count + 24) // 25)
                    self.assertEqual(sum(len(page["coverage"]) for page in pages), count)
                    self.assertTrue(all(page["state"] == "succeeded" for page in pages))
                    print(json.dumps({"products": count, "pages": len(pages), "worker_ms": round(elapsed, 2)}), flush=True)
                    if count == 100:
                        missing = report["product_results"][-1]
                        self.assertEqual(missing["sn"], "SN-DEMO-100")
                        self.assertTrue(any("AOI" in reason for reason in missing["missing_information"]))
                        self.assertEqual(missing["inspection_count"], 4)
                        self.assertEqual(missing["missing_inspection_stages"], ["AOI"])
                finally:
                    isolated.doCleanups()

    def test_trace_pagination_snapshot_and_accurate_sn(self):
        self.upstream(work_order_fixture(50))
        self.sync("mes")
        route = "/api/platform/production/traceability"
        first = self.ok(self.viewer.get(route, params={"work_order": "WO-DEMO-01"}))
        second = self.ok(self.viewer.get(route, params={"work_order": "WO-DEMO-01", "page": 2, "snapshot": first["snapshot"]}))
        self.assertEqual(len(first["traces"]) + len(second["traces"]), 50)
        self.assertEqual(first["total"], 50)
        self.assertFalse(second["has_more"])
        self.assertFalse({r["product"]["source_record_id"] for r in first["traces"]} &
                         {r["product"]["source_record_id"] for r in second["traces"]})
        exact = self.ok(self.viewer.get(route, params={"sn": "SN-DEMO-026", "work_order": "WO-DEMO-01"}))
        self.assertEqual(exact["total"], 1)
        self.assertEqual(exact["traces"][0]["product"]["fields"]["board_id"], "BOARD-026")

    def test_targeted_sn_queries_only_target_and_aoi_comparison_pages(self):
        self.upstream(work_order_fixture(50))
        self.all_sources()
        service, _, worker, _ = self.runner()
        ident = self.queue_order(sn="SN-DEMO-001")
        with patch.object(service, "products", wraps=service.products) as query:
            worker.run_one()
        result = self.task(ident)["items"][0]["result"]
        self.assertTrue(result["cohort"])
        args = [call.kwargs for call in query.call_args_list]
        self.assertEqual(args[0]["sn"], "SN-DEMO-001")
        self.assertTrue(all("comparison" in item for item in args[1:]))
        missing = self.queue_order("missing-sn", sn="SN-DEMO-999")
        worker.run_one()
        result = self.task(missing)["items"][0]["result"]
        self.assertFalse(result["known_facts"])
        self.assertTrue(result["missing_information"])

    def test_timed_out_page_resumes_without_recomputing_and_finishes(self):
        self.upstream(work_order_fixture(50))
        self.all_sources()
        traces, queue, worker, diagnostics = self.runner()
        ident = self.queue_order()
        load = traces.products
        called = []

        def timeout_once(*args, **kwargs):
            called.append(kwargs["page"])
            if called == [1, 2]:
                raise RuntimeFailure(504, "模拟第二批查询超时")
            return load(*args, **kwargs)

        with patch.object(traces, "products", side_effect=timeout_once):
            self.assertTrue(worker.run_one())
            progress = self.task(ident)
            self.assertEqual([row["state"] for row in progress["query_batches"]], ["succeeded", "failed"])
            self.assertEqual(progress["items"][0]["state"], "queued")
            # Simulate time after the retry backoff in the isolated worker.
            job = queue.claim(clock=time.time() + 3)
            self.assertTrue(queue.complete(job, diagnostics.run(job)))
        self.assertEqual(called, [1, 2, 2])
        done = self.task(ident)
        self.assertEqual(done["items"][0]["result"]["product_count"], 50)
        self.assertEqual([row["attempts"] for row in done["query_batches"]], [1, 2])

    def test_abrupt_worker_loss_recovers_lease_without_reloading_page_1(self):
        self.upstream(work_order_fixture(26))
        self.all_sources()
        traces, queue, _, diagnostics = self.runner()
        ident = self.queue_order()
        load = traces.products
        claimed = queue.claim()

        def interrupted(*args, **kwargs):
            if kwargs["page"] == 2:
                raise KeyboardInterrupt("模拟工作进程停止")
            return load(*args, **kwargs)

        with patch.object(traces, "products", side_effect=interrupted), self.assertRaises(KeyboardInterrupt):
            diagnostics.run(claimed)
        before = self.task(ident)
        self.assertEqual([row["state"] for row in before["query_batches"]], ["succeeded", "running"])
        resumed = queue.claim(clock=time.time() + LEASE_SECONDS + 1)
        with patch.object(traces, "products", wraps=traces.products) as queries:
            self.assertTrue(queue.complete(resumed, diagnostics.run(resumed)))
            self.assertEqual([call.kwargs["page"] for call in queries.call_args_list], [2])
        result = self.task(ident)["items"][0]["result"]
        self.assertEqual(result["product_count"], 26)
        self.assertFalse(queue.complete(claimed, lambda db: {}))

    def test_deterministic_query_error_does_not_retry(self):
        self.all_sources()
        traces, _, worker, _ = self.runner()
        ident = self.queue_order()
        with patch.object(traces, "products", side_effect=HTTPException(422, "确定性查询参数不合法")):
            self.assertTrue(worker.run_one())
            self.assertFalse(worker.run_one())
        item = self.task(ident)["items"][0]
        self.assertEqual((item["state"], item["attempts"]), ("failed", 1))
        self.assertIn("确定性查询参数", item["error"])

    def test_bom_and_material_availability_independent_of_inspections(self):
        cases = [("available", None), ("empty", lambda rows: rows[0]["fields"].update(items=[])),
                 ("empty", lambda rows: rows[0]["fields"].update(items=None)),
                 ("not_found", lambda rows: rows.clear()),
                 ("error", lambda rows: rows[0]["fields"].update(items={"invalid": True}))]
        for status, change in cases:
            with self.subTest(status=status):
                check = Issue051("runTest")
                check.setUp()
                try:
                    data = generate()
                    if change:
                        change(data["records"]["bom"])
                    if status == "not_found":
                        data["records"]["material-lots"].clear()
                    check.upstream(data)
                    check.sync("mes")
                    trace = check.ok(check.viewer.get("/api/platform/production/traceability",
                                                     params={"sn": "SN-DEMO-001"}))["traces"][0]
                    self.assertEqual(trace["bom_status"], status)
                    self.assertTrue(trace["order"] and trace["events"] and trace["repairs"])
                    self.assertEqual({row["fields"]["stage"] for row in trace["inspections"]},
                                     {"SPI", "AOI", "AXI", "ICT", "FCT"})
                    self.assertEqual(len(trace["materials"]), 0 if status == "not_found" else 2)
                finally:
                    check.doCleanups()

    def test_bom_query_exception_keeps_other_trace_evidence(self):
        self.sync("mes")
        original = Sources.rows

        def query(db, source, resource, **criteria):
            if resource == "bom":
                raise sqlite3.OperationalError("模拟 BOM 查询超时")
            return original(db, source, resource, **criteria)

        with patch.object(Sources, "rows", side_effect=query):
            result = self.ok(self.viewer.get("/api/platform/production/traceability",
                                             params={"sn": "SN-DEMO-001"}))["traces"][0]
        self.assertEqual(result["bom_status"], "error")
        self.assertTrue(result["missing_information"] and result["inspections"] and result["materials"])
