"""Regression coverage for normalized device imports and pad-level evidence."""

import csv
import hashlib
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from io import StringIO
from pathlib import Path

from fastapi.testclient import TestClient

from gongtu.app import create_app
from gongtu.spi_csv import COLUMNS
from gongtu.store import Store
from test_workbench import StubRuntime


SPI = {
    "source": "SPI-DEMO", "event_id": "SPI-001", "board_id": "PCBA-0001", "lot": "DEMO-LOT",
    "side": "top", "location": "U12-2", "panel_id": "P-01", "panel_position": "A2",
    "recipe_revision": "R17", "inspected_at": "2026-12-10T09:12:00+08:00", "machine_result": "fail",
    "feature": "锡膏体积", "unit": "%", "value": "65", "lower": "70", "upper": "115",
}
IDENTITY = {key: SPI[key] for key in ("board_id", "lot", "side", "location")}
AOI = {
    **IDENTITY, "source": "AOI-DEMO", "event_id": "AOI-001", "observed_at": "2026-12-10T09:14:00+08:00",
    "machine_result": "fail", "reviewer": "QA-01", "note": "确认同焊盘少锡",
    "evidence_ref": "AOI-RPT-001", "decision": "confirmed_defect", "expected_revision": 0,
}
REWORK = {
    **IDENTITY, "work_order": "RW-001", "operator": "OP-02", "completed_at": "2026-12-10T09:25:00+08:00",
    "note": "登记返修完工", "evidence_ref": "WORK-RECEIPT-001", "expected_revision": 1,
}
RETEST = {
    **AOI, "event_id": "AOI-002", "observed_at": "2026-12-10T09:29:00+08:00", "machine_result": "pass",
    "reviewer": "QA-02", "note": "复测图覆盖同一焊盘", "evidence_ref": "AOI-RPT-002",
    "decision": "pass", "coverage_complete": True, "expected_revision": 2,
}


def export(*rows, encoding="utf-8"):
    data = StringIO(newline="")
    writer = csv.DictWriter(data, fieldnames=COLUMNS)
    writer.writeheader()
    writer.writerows(rows)
    return data.getvalue().encode(encoding)


class InspectionWorkflowTests(unittest.TestCase):
    def setUp(self):
        scratch = self.enterContext(tempfile.TemporaryDirectory())
        self.db = Path(scratch) / "inspections.sqlite3"
        self.store = Store(self.db)
        self.runtime = StubRuntime()
        self.client = self.enterContext(TestClient(
            create_app(self.runtime, self.store), base_url="http://127.0.0.1",
        ))

    def upload(self, original, status=201):
        response = self.client.post("/api/inspections/spi/import", files={"file": ("sample.csv", original, "text/csv")})
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def inspection(self, row=SPI):
        return self.upload(export(row))["inspection_ids"][0]

    def detail(self, ident):
        response = self.client.get(f"/api/inspections/{ident}")
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def append(self, ident, step, body, status=201):
        response = self.client.post(f"/api/inspections/{ident}/workflow/{step}", json=body)
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def test_group_measurements_and_replay_exact_original(self):
        other = SPI | {"feature": "锡膏面积", "value": "70", "upper": ""}
        original = export(SPI, other, SPI, encoding="utf-8-sig")
        result = self.upload(original)
        ident = result["inspection_ids"][0]
        self.assertEqual(result["created"], 1)
        self.assertEqual(result["sha256"], hashlib.sha256(original).hexdigest())
        details = self.detail(ident)
        self.assertEqual(details["workflow"]["state"], "awaiting_aoi")
        self.assertEqual(details["panel_position"], "A2")
        self.assertEqual({m["feature"]: m["result"] for m in details["measurement_checks"]},
                         {"锡膏体积": "below_lower", "锡膏面积": "within_limits"})
        raw = self.client.get(f"/api/inspections/spi/imports/{result['sha256']}")
        self.assertEqual(raw.content, original)
        self.assertIn("attachment", raw.headers["content-disposition"])
        replay = self.upload(original, 200)
        self.assertEqual((replay["inspection_ids"], replay["created"], replay["existing"]), ([ident], 0, 1))
        equivalent = self.upload(export(other, SPI | {"value": "65.0"}))
        self.assertEqual(equivalent["inspection_ids"], [ident])
        self.assertEqual(equivalent["existing"], 1)
        self.assertEqual(len(self.detail(ident)["spi_imports"]), 2)

    def test_invalid_csv_and_conflicting_import_are_atomic(self):
        self.inspection()
        for row in [SPI | {"panel_position": ""}, SPI | {"inspected_at": "2026-12-10T09:12:00"},
                    SPI | {"lower": "120"}, SPI | {"value": "NaN"}, SPI | {"board_id": ""}]:
            with self.subTest(row=row):
                detail = self.upload(export(row), 422)["detail"]
                self.assertIn("CSV 第 2 行", detail)
        self.upload(b"board_id,value\n123,3\n", 422)
        self.upload(export(SPI, SPI | {"board_id": "OTHER"}), 422)
        self.upload(export(SPI, SPI | {"value": "66"}), 422)
        conflict = export(SPI | {"event_id": "WOULD-BE-NEW"}, SPI | {"value": "66"})
        self.upload(conflict, 409)
        missing = self.client.get(f"/api/inspections/spi/imports/{hashlib.sha256(conflict).hexdigest()}")
        self.assertEqual(missing.status_code, 404)
        listing = self.client.get("/api/inspections?stage=SPI").json()["records"]
        self.assertEqual([row["event_id"] for row in listing], [SPI["event_id"]])

    def test_checkout_verified_and_replay_actions_without_duplicates(self):
        ident = self.inspection()
        self.assertEqual(self.append(ident, "aoi-review", AOI)["workflow"]["state"], "awaiting_rework")
        self.assertEqual(self.append(ident, "rework", REWORK)["workflow"]["state"], "awaiting_retest")
        done = self.append(ident, "retest", RETEST)
        self.assertEqual(done["workflow"]["state"], "verified")
        self.assertEqual(done["machine_result"], "fail")
        self.assertEqual(done["measurement_checks"][0]["result"], "below_lower")
        self.assertEqual([a["step"] for a in done["workflow"]["history"]], ["aoi-review", "rework", "retest"])
        self.assertEqual(self.append(ident, "aoi-review", AOI, 200)["workflow"]["revision"], 3)
        self.append(ident, "aoi-review", AOI | {"note": "changed"}, 409)
        self.append(ident, "rework", REWORK | {"expected_revision": 3}, 409)
        rows = self.client.get("/api/inspections", params={"board": SPI["board_id"], "stage": "SPI"}).json()["records"]
        self.assertEqual(rows[0]["workflow"], {"revision": 3, "state": "verified"})
        ask = self.client.post("/api/assistant/ask", data={"inspection_id": ident})
        self.assertEqual(ask.status_code, 200, ask.text)
        self.assertIn('"state": "verified"', self.runtime.calls[-1][1])
        self.assertIn('"result": "below_lower"', self.runtime.calls[-1][1])

    def test_identity_evidence_order_and_independent_aoi_events(self):
        ident = self.inspection()
        self.append(ident, "rework", REWORK | {"expected_revision": 0}, 409)
        for field, value in (("board_id", "WRONG"), ("lot", "WRONG"), ("side", "bottom"), ("location", "U12-3"),
                             ("observed_at", "2026-12-10T01:12:00Z")):
            with self.subTest(field=field):
                self.append(ident, "aoi-review", AOI | {field: value}, 409)
        self.append(ident, "aoi-review", AOI)
        self.append(ident, "retest", RETEST | {"expected_revision": 1}, 409)
        self.append(ident, "rework", REWORK)
        self.append(ident, "retest", RETEST | {"event_id": AOI["event_id"]}, 409)
        self.append(ident, "retest", RETEST | {"observed_at": "2026-12-10T01:24:59Z"}, 409)
        self.append(ident, "retest", RETEST | {"coverage_complete": False}, 422)
        self.append(ident, "retest", RETEST | {"machine_result": "fail"}, 422)
        self.assertEqual(self.detail(ident)["workflow"]["revision"], 2)

    def test_inconclusive_then_fail_allows_another_repair_round(self):
        ident = self.inspection()
        first = self.append(ident, "aoi-review", AOI | {"decision": "reinspect"})
        self.assertEqual(first["workflow"]["state"], "awaiting_aoi")
        self.append(ident, "aoi-review", AOI | {
            "event_id": "AOI-1B", "observed_at": "2026-12-10T09:15:00+08:00", "expected_revision": 1,
        })
        self.append(ident, "rework", REWORK | {"expected_revision": 2})
        unclear = self.append(ident, "retest", RETEST | {
            "decision": "inconclusive", "coverage_complete": False, "expected_revision": 3,
        })
        self.assertEqual(unclear["workflow"]["state"], "awaiting_retest")
        further = self.append(ident, "retest", RETEST | {
            "event_id": "AOI-003", "observed_at": "2026-12-10T09:31:00+08:00", "machine_result": "fail",
            "decision": "fail", "expected_revision": 4,
        })
        self.assertEqual(further["workflow"]["state"], "awaiting_rework")
        self.append(ident, "rework", REWORK | {
            "work_order": "RW-002", "completed_at": "2026-12-10T09:38:00+08:00", "expected_revision": 5,
        })
        done = self.append(ident, "retest", RETEST | {
            "event_id": "AOI-004", "observed_at": "2026-12-10T09:40:00+08:00", "expected_revision": 6,
        })
        self.assertEqual(done["workflow"]["state"], "verified")
        self.assertEqual(done["workflow"]["revision"], 7)

    def test_distinct_aoi_record_is_checked_and_linked_in_either_order(self):
        ident = self.inspection()
        event = {
            **IDENTITY, "stage": "AOI", "source": AOI["source"], "event_id": AOI["event_id"],
            "machine_result": "fail", "inspected_at": AOI["observed_at"],
        }
        aoi = self.client.post("/api/inspections", data={"event": json.dumps(event)})
        self.assertEqual(aoi.status_code, 201, aoi.text)
        self.append(ident, "aoi-review", AOI | {"machine_result": "unknown"}, 409)
        linked = self.append(ident, "aoi-review", AOI)
        self.assertEqual(linked["workflow"]["history"][0]["aoi_inspection_id"], aoi.json()["id"])
        self.append(ident, "rework", REWORK)
        self.append(ident, "retest", RETEST)
        later = event | {
            "event_id": RETEST["event_id"], "machine_result": "pass", "inspected_at": RETEST["observed_at"],
        }
        self.assertEqual(self.client.post("/api/inspections", data={"event": json.dumps(
            later | {"board_id": "WRONG"},
        )}).status_code, 409)
        registered = self.client.post("/api/inspections", data={"event": json.dumps(later)})
        self.assertEqual(registered.status_code, 201, registered.text)
        self.assertEqual(self.detail(ident)["workflow"]["history"][-1]["aoi_inspection_id"], registered.json()["id"])

    def test_concurrent_writes_and_false_call_terminal(self):
        ident = self.inspection()
        def submit(decision):
            return self.client.post(f"/api/inspections/{ident}/workflow/aoi-review",
                                    json=AOI | {"decision": decision}).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(submit, ["false_call", "confirmed_defect"]))
        self.assertEqual(sorted(results), [201, 409])
        self.assertEqual(self.detail(ident)["workflow"]["revision"], 1)
        second = self.inspection(SPI | {"event_id": "SPI-002"})
        self.append(second, "aoi-review", AOI, 409)
        dismissed = self.append(second, "aoi-review", AOI | {"decision": "false_call", "event_id": "AOI-NEW"})
        self.assertEqual(dismissed["workflow"]["state"], "dismissed")
        self.append(second, "rework", REWORK, 409)

    def test_v1_row_survives_additive_schema_upgrade(self):
        path = self.db.with_name("legacy.sqlite3")
        import sqlite3
        legacy = {**IDENTITY, "source": "legacy", "event_id": "old-1", "stage": "SPI",
                  "machine_result": "unknown", "measurement": None}
        with sqlite3.connect(path) as db:
            db.execute(
                "CREATE TABLE inspections (id TEXT PRIMARY KEY, source TEXT NOT NULL, event_id TEXT NOT NULL, "
                "body TEXT NOT NULL, evidence_hash TEXT, original BLOB, preview BLOB, created_at TEXT NOT NULL, "
                "UNIQUE(source,event_id))"
            )
            db.execute("INSERT INTO inspections VALUES('legacy-id',?,?,?,NULL,NULL,NULL,'2026-12-10')",
                       ("legacy", "old-1", json.dumps(legacy)))
        client = self.enterContext(TestClient(create_app(object(), Store(path)), base_url="http://127.0.0.1"))
        detail = client.get("/api/inspections/legacy-id").json()
        self.assertIsNone(detail["workflow"])
        self.assertEqual(detail["measurement_result"], "not_measured")
        self.assertEqual(client.post("/api/inspections", data={"event": json.dumps(legacy)}).status_code, 200)
        self.assertEqual(client.post("/api/inspections/legacy-id/workflow/aoi-review", json=AOI).status_code, 409)
