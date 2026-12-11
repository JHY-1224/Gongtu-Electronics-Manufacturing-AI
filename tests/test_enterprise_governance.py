"""Enterprise workflow evidence, three-role mock receipts and audio ownership."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from gongtu.app import create_app
from gongtu.axi import AXIImport
from gongtu.contracts import Inspection
from gongtu.media import prepare_image
from gongtu.enterprise.diagnostics import DiagnosticInput, Diagnostics
from gongtu.enterprise.knowledge import Knowledge
from gongtu.enterprise.queue import Queue, Worker
from gongtu.enterprise.security import Access
from gongtu.store import Store
from gongtu.workflow import Conflict
from test_enterprise_knowledge import PASSWORD
from test_axi_workflow import image_bytes
from test_workbench import StubRuntime


class EnterpriseGovernance(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Store(home / "governance.sqlite3")
        self.runtime = StubRuntime()
        with patch.dict(os.environ, {"GONGTU_REQUIRE_LOGIN": "1"}):
            app = create_app(self.runtime, self.store)
        access = Access(self.store)
        self.users = {}
        for alias, role in [("ops", "operator"), ("qa", "reviewer"), ("admin", "admin"), ("view", "viewer")]:
            user = "g-" + alias
            access.create_user(user, user, role, PASSWORD)
            client = self.enterContext(TestClient(app, base_url="http://127.0.0.1"))
            client.post("/api/platform/session", json={"username": user, "password": PASSWORD}).raise_for_status()
            self.users[alias] = client

    def post(self, user, route, body, code):
        response = self.users[user].post("/api/platform" + route, json=body)
        self.assertEqual(response.status_code, code, response.text)
        return response.json()

    def test_mock_adapter_permission_idempotence_and_receipt(self):
        mapped = self.post("view", "/integrations/mes/map", {"record": {"boardSn": "SN", "workOrder": "WO"}}, 200)
        self.assertEqual(mapped["normalized"], {"board_id": "SN", "work_order": "WO"})
        cmd = {"provider": "wecom", "request_key": "demo", "reason": "模拟告警通知", "record": {"destinationRef": "ROOM-01"}}
        first = self.post("ops", "/integrations/commands", cmd, 201)
        self.assertEqual(self.post("ops", "/integrations/commands", cmd, 200)["id"], first["id"])
        self.post("ops", "/integrations/commands", cmd | {"reason": "changed"}, 409)
        route = "/integrations/commands/" + first["id"]
        self.post("admin", route + "/dispatch", {"expected_revision": 1, "note": "未审批"}, 409)
        self.post("ops", route + "/approve", {"expected_revision": 1, "note": "越权"}, 403)
        self.post("qa", route + "/approve", {"expected_revision": 1, "note": "模拟批准"}, 200)
        final = self.post("admin", route + "/dispatch", {"expected_revision": 2, "note": "核验回执"}, 200)
        again = self.post("admin", route + "/dispatch", {"expected_revision": 2, "note": "核验回执"}, 200)
        self.assertEqual(again["receipt"], final["receipt"])
        self.assertEqual(final["receipt"]["mode"], "simulated")
        self.assertEqual(final["receipt"]["accepted_fingerprint"], final["fingerprint"])
        self.assertEqual(self.users["view"].get("/api/platform" + route).status_code, 404)

    def test_langgraph_report_has_explicit_sources_missing_and_human_review(self):
        job = self.post("ops", "/diagnostics", {"request_key": "diag-1", "route": "equipment",
                                                "question": "检查设备异常"}, 202)
        worker = Worker(Queue(self.store), self.runtime,
                        {"diagnostic": Diagnostics(self.store, Knowledge(self.store), self.runtime).run})
        self.assertTrue(worker.run_one())
        path = "/api/platform/tasks/" + job["id"]
        self.assertEqual(self.users["view"].get(path).status_code, 404)
        result = self.users["ops"].get(path).json()["items"][0]["result"]
        self.assertEqual(result["missing_information"], ["equipment_id", "point_id"])
        self.assertEqual(result["sources"], [])
        self.assertEqual(result["human_review_status"], "pending")
        route = "/diagnostics/" + job["id"] + "/reviews"
        self.post("ops", route, {"decision": "needs_evidence", "note": "本人无审阅权限", "expected_revision": 0}, 403)
        seen = self.post("qa", route, {"decision": "needs_evidence", "note": "需要设备测点", "expected_revision": 0}, 201)
        self.assertEqual(seen["items"][0]["result"]["human_review_status"], "needs_evidence")

    def test_confirmed_maintenance_creates_reviewable_candidate_and_search_evaluation(self):
        self.post("ops", "/equipment", {"equipment_id": "M1", "equipment_type": "motor", "name": "电机",
                                       "manufacturer": "DEMO", "model": "M-01", "factory": "F", "line": "L"}, 201)
        work = {"work_order": "RW1", "completed_at": "2026-12-10T08:00:00+08:00", "confirmed": True,
                "outcome": "演练：检查轴承振动并复核同工况", "evidence_ref": "DEMO-HISTORY"}
        self.post("ops", "/equipment/M1/maintenance", work, 403)
        self.post("ops", "/equipment/M1/maintenance", work | {"confirmed": False}, 201)
        value = {"source_kind": "confirmed_maintenance", "source_id": "RW1", "equipment_id": "M1", "title": "轴承振动",
                 "supporting": ["演练回执在案"], "unknown": ["未证明根因"]}
        self.post("ops", "/learning", value, 409)
        self.post("qa", "/equipment/M1/maintenance/RW1/confirm", {"note": "核对维修记录"}, 200)
        draft = self.post("ops", "/learning", value, 201)["document"]
        self.post("ops", "/learning", value, 409)
        self.assertEqual(draft["versions"][0]["state"], "draft")
        decision_path = "/knowledge/" + draft["id"] + "/versions/1/decision"
        for action in ("approve", "publish"):
            self.post("qa", decision_path, {"action": action, "expected_active": None, "reason": "审核演练来源"}, 200)
        score = self.post("qa", "/knowledge/evaluate",
                          {"cases": [{"query": "轴承振动", "expected_document_id": draft["id"]}]}, 201)
        self.assertEqual(score["hit_at_5"], 1)

    def test_audio_sha_acl_and_human_confirmation(self):
        op = self.users["ops"]
        raw = b"audio-from-runtime-stub"
        response = op.post("/api/assistant/transcribe", files={"audio": ("operator.wav", raw, "audio/wav")})
        self.assertEqual(response.status_code, 200, response.text)
        ident = response.json()["speech_record_id"]
        path = "/api/platform/speech/" + ident
        self.assertEqual(op.get(path + "/original").content, raw)
        self.assertEqual(self.users["view"].get(path).status_code, 404)
        message = {"question": "复核校对后的语音稿", "input_source": "speech", "speech_record_id": ident}
        self.assertEqual(op.post("/api/assistant/ask", data=message).status_code, 200)
        self.assertEqual(op.get(path).json()["confirmations"][0]["text"], message["question"])
        self.assertEqual(self.users["qa"].post("/api/assistant/ask", data=message).status_code, 403)
        self.assertEqual(op.post("/api/assistant/ask", data=message | {"input_source": "typed"}).status_code, 422)

    def test_blank_transcript_with_image_or_ledger_never_creates_confirmation(self):
        client = self.users["ops"]
        response = client.post("/api/assistant/transcribe", files={"audio": ("operator.wav", b"stub", "audio/wav")})
        ident = response.json()["speech_record_id"]
        inspection, _ = self.store.register(Inspection(source="demo", event_id="VOICE", board_id="BOARD",
                                                       stage="AOI", side="top"), None, None)
        form = {"input_source": "speech", "speech_record_id": ident, "question": " \t \n "}
        endpoint = "/api/assistant/ask"
        with patch.object(self.runtime, "ask", wraps=self.runtime.ask) as ask:
            self.assertEqual(client.post(endpoint, data=form | {"inspection_id": inspection}).status_code, 422)
            self.assertEqual(client.post(endpoint, data=form, files={"image": ("test.png", image_bytes())}).status_code, 422)
            self.assertEqual(client.get(f"/api/platform/speech/{ident}").json()["confirmations"], [])
            ask.assert_not_called()
        self.assertEqual(client.post(endpoint, data={"inspection_id": inspection}).status_code, 200)

    def test_alarm_rejects_unattributed_and_other_device_inspections(self):
        from gongtu.enterprise.equipment import Alarm, Operations

        for name in ("A", "B"):
            self.post("ops", "/equipment", {"equipment_id": name, "equipment_type": "aoi", "name": name,
                                             "manufacturer": "DEMO", "model": "DEMO", "factory": "F", "line": "L"}, 201)
        records = {}
        for device in ("A", "B", None):
            record = Inspection(source="demo", event_id=f"AOI-{device}", board_id="BOARD", stage="AOI",
                                side="top", equipment_id=device)
            records[device], _ = self.store.register(record, None, None)
        alarm = Alarm(alarm_id="DEMO", equipment_id="A", alarm_code="FAN", alarm_description="隔离测试报警",
                      severity="major", occurred_at="2026-12-10T08:00:00+08:00", inspection_id=records["A"])
        with self.store.connect() as db:
            alarm_id, _ = Operations(self.store)._insert_alarm(db, "device:demo", alarm)
        form = {"request_key": "alarm-guard", "route": "alarm", "question": "核对报警", "alarm_id": alarm_id}
        for device in ("B", None):
            self.post("ops", "/diagnostics", form | {"inspection_id": records[device]}, 409)
        diagnosis = Diagnostics(self.store, Knowledge(self.store), self.runtime)
        legacy = DiagnosticInput.model_validate(form | {"inspection_id": records["B"]})
        with self.assertRaisesRegex(Conflict, "检测记录必须明确属于报警设备"):
            diagnosis.run({"body": legacy.model_dump(mode="json")})
        queue = Queue(self.store)
        job = self.post("ops", "/diagnostics", form, 202)
        worker = Worker(queue, self.runtime, {"diagnostic": diagnosis.run})
        self.assertTrue(worker.run_one())
        result = self.users["ops"].get(f"/api/platform/tasks/{job['id']}").json()["items"][0]["result"]
        self.assertEqual({source["id"] for source in result["sources"] if source["type"] == "inspection"}, {records["A"]})

    def test_admin_only_session_revocation(self):
        self.assertEqual(self.users["view"].get("/api/platform/staff").status_code, 403)
        self.post("qa", "/staff/g-ops/revoke-sessions", {"note": "无账号管理权限"}, 403)
        result = self.post("admin", "/staff/g-ops/revoke-sessions", {"note": "隔离演练结束会话"}, 200)
        self.assertEqual(result["revoked"], 1)
        self.assertEqual(self.users["ops"].get("/api/inspections").status_code, 401)

    def test_truncated_diagnostic_keeps_facts_without_partial_hypothesis(self):
        diagnosis = Diagnostics(self.store, Knowledge(self.store), self.runtime)
        state = {
            "request": {"use_model": True, "route": "equipment", "inspection_id": None, "question": "核对测试"},
            "facts": [{"type": "equipment", "data": {"id": "demo"}}],
            "sources": [{"type": "equipment", "id": "demo"}],
            "contrary": [], "missing": [], "observations": [],
        }
        with patch.object(self.runtime, "ask", return_value={"answer": "不完整的回复", "finish_reason": "length"}):
            result = diagnosis.assemble(state)["result"]
        self.assertEqual(result["known_facts"], state["facts"])
        self.assertEqual(result["possible_causes"], [])
        self.assertIn("生成上限", result["missing_information"][-1])

    def test_axi_frame_review_requires_reviewer_and_uses_session_identity(self):
        point = {"board_id": "DEMO-01", "side": "top", "location": "LED01"}
        anchor, _ = self.store.register(Inspection(source="demo", event_id="POINT", stage="AXI", **point), None, None)
        entry = AXIImport(source="demo", event_id="AXI", image_id="XR-01", view="unspecified",
                          image_scope="local_field", provenance="research_sample", source_ref="test", **point)
        original = image_bytes()
        preview, metadata = prepare_image(original, raw_orientation=True)
        ident, _ = self.store.register_axi(anchor, entry, original, preview, metadata | {"filename": "image.png"})
        body = point | {"image_sha256": self.store.get(ident)["evidence_sha256"], "reviewer": "claimed-name",
                        "decision": "reinspect", "expected_revision": 0, "note": "隔离整图复判"}
        endpoint = f"/api/inspections/{ident}/axi/frame-reviews"
        self.assertEqual(self.users["ops"].post(endpoint, json=body).status_code, 403)
        response = self.users["qa"].post(endpoint, json=body)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["review"]["reviewer"], "g-qa")
