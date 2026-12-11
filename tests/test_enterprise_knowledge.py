"""Knowledge permissions, publication gates, and structured extraction."""

import json
import os
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from openpyxl import Workbook
from PIL import Image

from gongtu.app import create_app
from gongtu.enterprise.files import extract_document, table_rows
from gongtu.enterprise.schema import migrate
from gongtu.enterprise.security import Access
from gongtu.store import Store
from test_workbench import StubRuntime

PASSWORD = "locally-generated-test-password"
DOCUMENT = {"title": "印刷规程", "source_ref": "演练文档 QMS-01", "space": "pcba"}


class KnowledgeTests(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.store = Store(Path(root) / "workbench.sqlite3")
        migrate(self.store)
        self.runtime = StubRuntime()
        with patch.dict(os.environ, {"GONGTU_REQUIRE_LOGIN": "1"}):
            app = create_app(self.runtime, self.store)
        self.clients = {}
        self.clients["guest"] = self.enterContext(TestClient(app, base_url="http://127.0.0.1"))
        for name, role in [("operator-a", "operator"), ("operator-b", "operator"), ("qa-review", "reviewer"),
                           ("admin-one", "admin"), ("viewer-one", "viewer")]:
            Access(self.store).create_user(name, name, role, PASSWORD)
            cli = self.enterContext(TestClient(app, base_url="http://127.0.0.1"))
            login = cli.post("/api/platform/session", json={"username": name, "password": PASSWORD})
            self.assertEqual(login.status_code, 200, login.text)
            self.assertIn("HttpOnly", login.headers["Set-Cookie"])
            self.clients[name] = cli

    def upload(self, text, metadata=DOCUMENT, author="operator-a", status=201, filename="工艺.txt"):
        result = self.clients[author].post("/api/platform/knowledge", data={"metadata": json.dumps(metadata)},
                                           files={"file": (filename, text.encode("utf-8"))})
        self.assertEqual(result.status_code, status, result.text)
        return result.json()

    def decide(self, ident, version, action, active, user="qa-review", status=200):
        result = self.clients[user].post(f"/api/platform/knowledge/{ident}/versions/{version}/decision", json={
            "action": action, "expected_active": active, "reason": "演练审核",
        })
        self.assertEqual(result.status_code, status, result.text)
        return result.json()

    def test_drafts_isolated_and_only_released_snapshot_enters_rag(self):
        guest = self.clients["guest"]
        self.assertEqual(guest.get("/api/platform/knowledge").status_code, 401)
        self.assertEqual(guest.get("/api/inspections").status_code, 401)
        first = self.upload("锡膏印刷检查钢网孔壁，做试印量测。")
        ident = first["id"]
        self.assertEqual(self.upload("锡膏印刷检查钢网孔壁，做试印量测。", status=200)["id"], ident)
        other = self.clients["operator-b"]
        self.assertEqual(other.get(f"/api/platform/knowledge/{ident}").status_code, 404)
        self.assertEqual(other.get("/api/platform/knowledge/search", params={"q": "钢网孔壁"}).json()["results"], [])
        self.decide(ident, 1, "approve", None, "operator-a", 403)
        self.decide(ident, 1, "publish", None, status=409)
        self.decide(ident, 1, "approve", None)
        self.decide(ident, 1, "publish", None)
        view = self.clients["viewer-one"]
        raw = view.get(f"/api/platform/knowledge/{ident}/versions/1/original")
        self.assertEqual(raw.content.decode(), "锡膏印刷检查钢网孔壁，做试印量测。")
        self.assertEqual(view.get("/api/platform/knowledge/search", params={"q": "钢网孔壁"}).json()["results"][0]["version"], 1)
        result = view.post("/api/assistant/ask", data={"question": "钢网孔壁如何检查？"})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertIn("印刷规程 · v1", self.runtime.calls[-1][1])

    def test_active_index_updates_and_rollback_preserves_version(self):
        ident = self.upload("初版回流炉曲线核对工作台。")["id"]
        self.decide(ident, 1, "approve", None)
        self.decide(ident, 1, "publish", None)
        self.upload("新版回流炉曲线检查，记录热电偶。", DOCUMENT | {"document_id": ident})
        self.decide(ident, 2, "approve", 1)
        self.decide(ident, 2, "publish", 1)
        view = self.clients["viewer-one"]
        path = "/api/platform/knowledge/search"
        self.assertEqual(view.get(path, params={"q": "回流炉"}).json()["results"][0]["version"], 2)
        self.assertEqual(view.get(f"/api/platform/knowledge/{ident}/versions/1").status_code, 404)
        self.decide(ident, 1, "rollback", 1, status=409)
        self.decide(ident, 1, "rollback", 2)
        self.assertEqual(view.get(path, params={"q": "回流炉"}).json()["results"][0]["version"], 1)
        self.decide(ident, 1, "retire", 1)
        self.assertEqual(view.get(path, params={"q": "回流炉"}).json()["results"], [])
        log = self.clients["admin-one"].get("/api/platform/audit").json()["records"]
        self.assertIn("knowledge.rollback", [event["action"] for event in log])
        self.assertEqual(view.get("/api/platform/audit").status_code, 403)

    def test_parse_failure_retains_original_and_wrong_login_sanitized(self):
        item = self.upload("伪装 PDF", filename="failure.pdf")
        self.assertEqual(item["versions"][0]["processing"]["status"], "failed")
        self.decide(item["id"], 1, "approve", None, status=409)
        guest = self.clients["guest"]
        invalid = guest.post("/api/platform/session", json={"username": "operator-a", "password": "invalid"})
        self.assertEqual(invalid.status_code, 422)
        self.assertNotIn("invalid", invalid.text)
        client = self.clients["operator-a"]
        self.assertEqual(client.post("/api/platform/session/logout").status_code, 200)
        self.assertEqual(client.get("/api/platform/knowledge").status_code, 401)

    def test_spreadsheet_extracts_static_values_and_locators(self):
        workbook = Workbook()
        workbook.active.title = "测点"
        workbook.active.append(["metric", "value"])
        workbook.active.append(["温度", 90])
        stream = BytesIO()
        workbook.save(stream)
        raw = stream.getvalue()
        parts, processing = extract_document(raw, ".xlsx", self.runtime)
        self.assertEqual(processing["method"], "xlsx_values")
        self.assertEqual(parts[-1], ("测点 第 2 行", "温度 | 90"))
        self.assertEqual(table_rows(raw, ".xlsx"), [{"metric": "温度", "value": 90}])

    def test_scanned_single_image_pdf_retains_page_locator(self):
        stream = BytesIO()
        Image.new("RGB", (40, 30), "#fafafa").save(stream, format="PDF")
        parts, processing = extract_document(stream.getvalue(), ".pdf", self.runtime)
        self.assertEqual(parts[0][0], "PDF 第 1 页机器转写")
        self.assertEqual(processing["method"], "pdf_text_and_ocr")
        self.assertEqual(processing["ocr_pages"][0]["page"], 1)

    def test_unreviewed_image_cannot_be_published(self):
        stream = BytesIO()
        Image.new("RGB", (50, 30), "#ededed").save(stream, format="PNG")
        image = self.clients["operator-a"].post(
            "/api/platform/knowledge", data={"metadata": json.dumps(DOCUMENT | {"space": "vision"})},
            files={"file": ("demo.png", stream.getvalue())},
        ).raise_for_status().json()
        self.assertEqual(image["versions"][0]["processing"]["method"], "vision_ocr")
        self.decide(image["id"], 1, "approve", None, status=409)
