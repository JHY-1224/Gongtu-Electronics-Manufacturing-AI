"""Mock REST, synchronized evidence and independent human review."""

import copy
import hashlib
import hmac
import json
import tempfile
import time
import unittest
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from gongtu.app import create_app
from gongtu.enterprise.diagnostics import Diagnostics
from gongtu.enterprise.knowledge import Knowledge
from gongtu.enterprise.queue import Queue, Worker
from gongtu.enterprise.scenarios import ScenarioAnalysis
from gongtu.enterprise.security import Access
from gongtu.enterprise.source_adapters import SourceConfig
from gongtu.enterprise.sources import Sources
from gongtu.enterprise.traceability import Traceability
from gongtu.mock.api import create_service
from gongtu.mock.fixtures import DEMO, generate
from gongtu.store import Store
from test_enterprise_knowledge import PASSWORD
from test_workbench import StubRuntime

START, STOP = "2026-12-10T01:10:00Z", "2026-12-10T01:45:00Z"
SOURCES = {"mes": "http://127.0.0.1:5330", "equipment": "http://127.0.0.1:5331"}
TOKEN, REPLAY = "synthetic-read-token", "synthetic-replay-token"
WEBHOOK = "synthetic-webhook-test-secret"


class Transport:
    def __init__(self, dataset):
        self.clients = {kind: TestClient(create_service(kind, TOKEN, REPLAY, dataset=dataset), base_url=url)
                        for kind, url in SOURCES.items()}
        self.faults = []
        self.fault_cursor = None

    def request(self, request):
        if self.faults and request.url.path == "/api/v1/changes" and (
                self.fault_cursor is None or int(request.url.params.get("cursor", 0)) == self.fault_cursor):
            fault = self.faults.pop(0)
            if fault is None:
                raise httpx.ReadTimeout("模拟上游中断", request=request)
            return httpx.Response(fault, json={"error": "临时故障"})
        kind = "mes" if request.url.port == 5330 else "equipment"
        response = self.clients[kind].request(request.method, request.url.raw_path.decode(), headers=dict(request.headers))
        return httpx.Response(response.status_code, headers=response.headers, content=response.content)

    def factory(self, **kwargs):
        return httpx.Client(transport=httpx.MockTransport(self.request), **kwargs)


class MockSourceAPITests(unittest.TestCase):
    def setUp(self):
        self.dataset = generate()
        self.transport = Transport(self.dataset)

    def get(self, service, path, token=TOKEN, **params):
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        return self.transport.clients[service].get(path, headers=headers, params=params)

    def test_mes_auth_openapi_pagination_filter_and_artifact(self):
        paths = self.get("mes", "/openapi.json", None).json()["paths"]
        for endpoint in ("factories", "workshops", "lines", "stations", "equipment", "work-orders", "process-routes",
                         "material-lots", "production-events", "quality-cases", "repair-records", "retest-records"):
            self.assertIn("/api/v1/" + endpoint, paths)
        self.assertEqual(self.dataset, generate())
        denied = self.get("mes", "/api/v1/factories", None)
        self.assertEqual((denied.status_code, denied.json()["error"]["code"]), (401, "unauthorized"))
        query = dict(sn="SN-DEMO-001", page_size=1, since=START, until=STOP)
        first = self.get("mes", "/api/v1/production-events", **query).json()
        second = self.get("mes", "/api/v1/production-events", page=2, **query).json()
        self.assertEqual(first["total"], 8)
        self.assertNotEqual(first["records"][0]["source_record_id"], second["records"][0]["source_record_id"])
        self.assertTrue(all(first[key] == expected for key, expected in DEMO.items()))
        self.assertEqual(self.get("mes", "/api/v1/products/UNKNOWN").status_code, 404)
        self.assertEqual(self.get("mes", "/api/v1/lines", since="2026-12-10").status_code, 422)
        product = self.get("mes", "/api/v1/products/SN-DEMO-001").json()
        self.assertEqual(product["fields"]["work_order"], "WO-DEMO-01")
        trace = self.get("mes", "/api/v1/traceability/SN-DEMO-001").json()
        self.assertEqual(trace["related"]["inspections/electrical"]["total"], 2)
        original = self.get("mes", "/api/v1/artifacts/AOI-001")
        expected = trace["related"]["inspections/aoi"]["records"][0]["fields"]["image"]["sha256"]
        self.assertEqual(hashlib.sha256(original.content).hexdigest(), expected)

    def test_gateway_history_replay_permissions_and_source_time(self):
        base = "/api/v1/equipment/REFLOW-01/history"
        complete = self.get("equipment", base, code="FAN_I").json()
        self.assertEqual(complete["total"], 8)
        self.assertEqual(self.get("equipment", base, equipment_id="UPS-01").status_code, 422)
        self.assertEqual(self.get("equipment", "/api/v1/changes", as_of=STOP).status_code, 403)
        short = self.get("equipment", base, code="FAN_I", as_of="2026-12-10T01:34:00Z").json()
        self.assertNotIn("RF-FAN-26", {item["source_record_id"] for item in short["records"]})
        self.assertEqual(self.get("equipment", "/api/v1/changes", REPLAY, limit=4, as_of=STOP).json()["next_cursor"], 4)
        self.assertEqual(self.get("equipment", "/api/v1/equipment/status", equipment_id="REFLOW-01").json()["total"], 3)
        self.assertEqual(self.get("equipment", "/api/v1/alarms", equipment_id="REFLOW-01").json()["total"], 1)
        self.assertEqual(self.get("equipment", "/api/v1/factories").status_code, 404)


class WorkbenchDemoTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.store = Store(Path(temp) / "isolated.sqlite3")
        self.dataset = generate()
        self.configure(self.dataset)

    def configure(self, data):
        self.transport = Transport(data)
        configs = {name: SourceConfig(url, TOKEN, REPLAY, WEBHOOK) for name, url in SOURCES.items()}
        self.sources = Sources(self.store, configs, self.transport.factory)
        self.runtime = StubRuntime()
        self.app = create_app(self.runtime, self.store, sources=self.sources)
        access = Access(self.store)
        self.people = {}
        for name, role in (("viewer", "viewer"), ("operator", "operator"), ("reviewer", "reviewer"), ("admin", "admin")):
            access.create_user(name, name, role, PASSWORD)
            client = self.enterContext(TestClient(self.app, base_url="http://localhost"))
            client.post("/api/platform/session", json={"username": name, "password": PASSWORD}).raise_for_status()
            self.people[name] = client
        self.op, self.qa, self.viewer, self.admin = (self.people[x] for x in ("operator", "reviewer", "viewer", "admin"))

    def ok(self, response, expected=200):
        self.assertEqual(response.status_code, expected, response.text)
        return response.json()

    def sync(self, source, **query):
        return self.ok(self.op.post("/api/platform/connections/" + source + "/sync", json=query))

    def all_sources(self):
        self.sync("mes")
        self.sync("equipment")

    def history(self):
        return self.ok(self.viewer.get("/api/platform/gateway/equipment/REFLOW-01/history",
                                       params={"code": "FAN_I", "since": START, "until": STOP}))

    def run_scenario(self, scenario, **query):
        body = {"request_key": "demo-" + scenario, "scenario": scenario, "question": "查验演示焊桥、回流风机和 SOP",
                "since": START, "until": STOP, **query}
        route = "/api/platform/diagnostic-scenarios"
        batch = self.ok(self.op.post(route, json=body), 202)
        self.assertEqual(self.ok(self.op.post(route, json=body))["id"], batch["id"])
        knowledge = Knowledge(self.store)
        rules = json.loads(Path("platform/demo-equipment-rules.json").read_text())
        analysis = ScenarioAnalysis(Traceability(self.sources), knowledge, self.runtime, rules)
        runner = Diagnostics(self.store, knowledge, self.runtime, scenarios=analysis)
        worker = Worker(Queue(self.store), self.runtime, {"diagnostic": runner.run})
        self.assertTrue(worker.run_one())
        item = self.ok(self.op.get("/api/platform/tasks/" + batch["id"]))["items"][0]
        self.assertEqual(item["state"], "succeeded", item["error"])
        return batch["id"], item["result"]

    def publish_knowledge(self):
        meta = {"space": "pcba", "title": "DEMO 风机和焊桥 SOP", "source_ref": "DEMO 定稿"}
        created = self.ok(self.op.post("/api/platform/knowledge", data={"metadata": json.dumps(meta)}, files={
            "file": ("demo.txt", "回流设备风机报警与焊桥，复核 SPI、AOI 和板温 SOP。".encode())
        }), 201)
        path = f"/api/platform/knowledge/{created['id']}/versions/1/decision"
        for action in ("approve", "publish"):
            self.ok(self.qa.post(path, json={"action": action, "expected_active": None, "reason": "核对演示依据"}))
        return created["id"]

    def test_same_board_work_order_and_multistage_evidence(self):
        self.all_sources()
        route = "/api/platform/production/traceability"
        value = self.ok(self.op.get(route, params={"sn": "SN-DEMO-001", "board_id": "BOARD-001",
                                                   "work_order": "WO-DEMO-01", "equipment_id": "REFLOW-01",
                                                   "since": START, "until": STOP}))["traces"][0]
        self.assertEqual(value["missing_information"], [])
        self.assertEqual(value["factory"]["fields"]["factory_id"], "HD-01")
        self.assertEqual(len(value["materials"]), 2)
        self.assertEqual({row["fields"]["stage"] for row in value["inspections"]}, {"SPI", "AOI", "AXI", "ICT", "FCT"})
        self.assertEqual([row["source_record_id"] for row in value["retests"]], ["RT-1"])
        self.assertFalse(self.ok(self.op.get(route, params={"sn": "SN-DEMO-001", "board_id": "BOARD-002"}))["traces"])
        counts = self.ok(self.op.get(route, params={"work_order": "WO-DEMO-01", "equipment_id": "REFLOW-01"}))
        self.assertEqual(len(counts["traces"]), 3)

    def test_late_missing_duplicate_and_intact_replay(self):
        staged = self.sync("equipment", as_of="2026-12-10T01:34:00Z")
        self.assertEqual(staged["duplicate"], 1)
        self.assertEqual(staged["late"], 0)
        self.assertEqual({row["fields"]["quality_code"] for row in self.history()["measurements"]}, {"good", "missing"})
        final = self.sync("equipment")
        self.assertEqual(final["late"], 1)
        rows = self.history()["measurements"]
        self.assertEqual(len({row["source_record_id"] for row in rows}), len(rows))
        late = next(row for row in rows if row["source_record_id"] == "RF-FAN-26")
        self.assertEqual((late["fields"]["value"], late["fields"]["unit"], late["fields"]["raw_unit"]), ("4.7", "A", "mA"))
        self.assertLess(late["event_time"], late["source_time"])
        replay = self.sync("equipment")
        self.assertEqual((replay["inserted"], replay["cursor"]), (0, final["cursor"]))

    def test_independent_retry_and_resume_next_page(self):
        self.transport.fault_cursor = 50
        self.transport.faults[:] = [None, 503, 503]
        failed = self.op.post("/api/platform/connections/equipment/sync", json={})
        self.assertEqual(failed.status_code, 502)
        run = self.ok(self.viewer.get("/api/platform/connections/sync-runs"))["records"][0]["receipt"]
        self.assertEqual((run["state"], run["cursor"]), ("failed", 50))
        self.sync("mes")
        self.transport.faults[:] = [503]
        recovered = self.sync("equipment")
        self.assertGreater(recovered["cursor"], 50)
        calls = self.ok(self.qa.get("/api/platform/connections/logs"))["calls"]
        self.assertIn(3, {row["attempt"] for row in calls if not row["ok"]})
        self.assertIn(2, {row["attempt"] for row in calls if row["ok"]})
        self.assertNotIn(TOKEN, json.dumps(calls))

    def test_mapping_and_invalid_record_isolation(self):
        data = copy.deepcopy(self.dataset)
        rows = data["records"]["measurements"]
        first = rows[0]["fields"]
        first["cnReading"] = first.pop("value")
        broken = rows[1]["fields"]
        broken["unit"] = "forged-unit"
        self.transport = Transport(data)
        self.sources.client_factory = self.transport.factory
        configuration = {"expected_version": 0, "aliases": {"measurements": {"value": "cnReading"}}}
        path = "/api/platform/connections/equipment/mappings"
        self.assertEqual(self.op.post(path, json=configuration).status_code, 403)
        self.assertEqual(self.ok(self.admin.post(path, json=configuration))["version"], 1)
        result = self.sync("equipment")
        self.assertEqual((result["state"], result["rejected"]), ("completed_with_rejections", 1))
        self.assertGreater(result["inserted"], 100)
        self.assertEqual(self.admin.post(path, json={"expected_version": 1, "aliases": {}}).status_code, 409)
        raw = self.ok(self.op.get("/api/platform/source-original/equipment/" + rows[0]["source_record_id"],
                                  params={"resource": "measurements"}))
        self.assertIn("cnReading", raw["fields"])

    def test_roles_and_signed_webhook_replay(self):
        self.assertEqual(self.viewer.post("/api/platform/connections/mes/sync", json={}).status_code, 403)
        self.assertEqual(self.viewer.get("/api/platform/connections/logs").status_code, 403)
        timestamp = str(int(time.time()))
        raw = json.dumps({"delivery_id": "D1", "event": "data_available", "emitted_at": START}).encode()
        def send(payload, signed, at=timestamp):
            return self.op.post("/api/platform/connections/mes/webhooks", content=payload, headers={
                "X-Gongtu-Timestamp": at, "X-Gongtu-Signature": signed, "Content-Type": "application/json"})
        def signed(payload):
            return "sha256=" + hmac.digest(WEBHOOK.encode(), timestamp.encode() + b"." + payload, "sha256").hex()
        self.assertEqual(send(raw, "sha256=invalid").status_code, 401)
        self.assertEqual(send(raw, signed(raw), "1").status_code, 401)
        self.assertFalse(self.ok(send(raw, signed(raw)), 202)["replayed"])
        self.assertTrue(self.ok(send(raw, signed(raw)), 202)["replayed"])
        modified = raw.replace(START.encode(), STOP.encode())
        self.assertEqual(send(modified, signed(modified)).status_code, 409)
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM source_records").fetchone()[0], 0)

    def test_scenario_a_quality_aoi_visual_profile_and_draft(self):
        self.all_sources()
        source_id = self.publish_knowledge()
        _, report = self.run_scenario("quality", sn="SN-DEMO-001", use_model=True)
        self.assertTrue(report["visual"]["original_verified"])
        self.assertEqual(report["process_profile"]["peak_c"], "230")
        self.assertIn(source_id, {item["id"] for item in report["sources"]})
        self.assertTrue(report["model_run"])
        self.assertTrue(any("SPI" in item for item in report["observations"]))
        self.assertEqual(report["draft"]["kind"], "quality_corrective_action")
        self.assertTrue(report["draft"]["requires_human_approval"])

    def test_scenario_b_device_warning_and_independent_review(self):
        self.all_sources()
        ident, report = self.run_scenario("equipment", equipment_id="REFLOW-01")
        self.assertEqual((report["risk"], report["draft"]["kind"]), ("warning", "maintenance_order"))
        self.assertIn("RF-HISTORY-01", {row["id"] for row in report["sources"]})
        self.assertTrue(any("缺失" in item for item in report["missing_information"]))
        route = "/api/platform/diagnostics/" + ident + "/reviews"
        body = {"expected_revision": 0, "decision": "needs_evidence", "note": "模拟审核，继续核对确认"}
        self.assertEqual(self.op.post(route, json=body).status_code, 403)
        final = self.ok(self.qa.post(route, json=body), 201)
        self.assertEqual(final["items"][0]["result"]["human_review_status"], "needs_evidence")
        self.assertEqual(final["items"][0]["result"]["draft"]["state"], "draft")

    def test_scenario_c_joint_observations_not_causal_facts(self):
        self.all_sources()
        _, report = self.run_scenario("joint", board_id="BOARD-001", equipment_id="REFLOW-01")
        self.assertTrue(any("五分钟内共现" in item for item in report["observations"]))
        self.assertEqual(report["cohort"], [{"sn": "SN-DEMO-002", "aoi_id": "AOI-002"}])
        self.assertTrue(report["contrary_evidence"])
        self.assertTrue(report["possible_causes"][0]["requires_review"])
        self.assertNotIn("root_cause", report)
        self.assertFalse(report["is_production"])

    def test_joint_wrong_equipment_reports_missing_no_cross_device_fact(self):
        self.all_sources()
        _, report = self.run_scenario("joint", sn="SN-DEMO-001", equipment_id="UPS-01")
        self.assertIn("选定设备与已关联的同板过站设备不一致", report["missing_information"])
        self.assertNotIn("RF-ALARM-01", {item["id"] for item in report["sources"]})
        self.assertEqual(report["risk"], "unknown")

    def test_reviewed_demo_case_is_only_knowledge_draft_until_published(self):
        self.all_sources()
        form = {"source_kind": "demo_quality_case", "source_id": "QC-1", "title": "演示回流证据",
                "supporting": ["同点复测在案"], "unknown": ["根因待定"]}
        result = self.ok(self.op.post("/api/platform/learning", json=form), 201)["document"]
        self.assertEqual(result["versions"][0]["state"], "draft")
        self.assertTrue(result["title"].startswith("DEMO"))
        route = "/api/platform/knowledge/" + result["id"] + "/versions/1/decision"
        decision = {"action": "approve", "expected_active": None, "reason": "核对证据来源"}
        self.assertEqual(self.op.post(route, json=decision).status_code, 403)
        self.ok(self.qa.post(route, json=decision))
        self.ok(self.qa.post(route, json=decision | {"action": "publish"}))
        hits = self.ok(self.viewer.get("/api/platform/knowledge/search", params={"q": "演示回流证据"}))["results"]
        self.assertIn(result["id"], {item["id"] for item in hits})
