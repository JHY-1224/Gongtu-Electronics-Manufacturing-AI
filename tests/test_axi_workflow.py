"""Regression checks for bound original AXI images, boxes and human decisions."""

import hashlib
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image

from gongtu.app import create_app
from gongtu.store import Store
from test_workbench import StubRuntime


POINT = {"board_id": "DEMO-AXI-01", "side": "top", "location": "U01-02"}
CAPTURE = {
    **POINT, "source": "DEMO-AXI", "event_id": "AXI-01", "image_id": "XRAY-343",
    "view": "oblique", "image_scope": "local_field", "provenance": "research_sample",
    "source_ref": "unit-test image", "machine_result": "fail",
}


def image_bytes(color=48, *, oriented=False):
    stream = BytesIO()
    image = Image.new("RGB", (60, 30), (color, color, color))
    image.putpixel((3, 5), (255, 0, 0))
    if oriented:
        exif = image.getexif()
        exif[274] = 6
        image.save(stream, format="PNG", exif=exif)
    else:
        image.save(stream, format="PNG")
    return stream.getvalue()


class AXIRuntime(StubRuntime):
    result = '[{"category":"other","bbox_2d":[110,120,331,551],"note":"影像可疑，待复核"}]'
    finish_reason = "stop"

    def ask(self, system, prompt, frame):
        self.calls.append((system, prompt, frame))
        return {
            "answer": self.result, "mode": "vision", "model": "test-vl", "revision": "test-pin",
            "elapsed_ms": 1, "finish_reason": self.finish_reason,
        }


class AXITests(unittest.TestCase):
    def setUp(self):
        scratch = self.enterContext(tempfile.TemporaryDirectory())
        self.store = Store(Path(scratch) / "scope.sqlite3")
        self.runtime = AXIRuntime()
        self.client = self.enterContext(TestClient(
            create_app(self.runtime, self.store), base_url="http://127.0.0.1",
        ))
        self.original = image_bytes()
        self.target = self.anchor()

    def anchor(self, **overrides):
        point = POINT | {
            "source": "LED-TRACE", "event_id": "AOI-01", "stage": "AOI", "lot": "B01",
        } | overrides
        response = self.client.post("/api/inspections", data={"event": json.dumps(point)})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()["id"]

    def capture(self, payload=CAPTURE, original=None, target=None, status=201):
        response = self.client.post(
            f"/api/inspections/{target or self.target}/axi",
            data={"event": json.dumps(payload)},
            files={"file": ("LED.png", self.original if original is None else original, "image/png")},
        )
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def detail(self, ident):
        return self.client.get(f"/api/inspections/{ident}").raise_for_status().json()

    def post(self, row, path, body, status):
        response = self.client.post(f"/api/inspections/{row['id']}/axi/{path}", json=body)
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def identity(self, row):
        return {k: row[k] for k in POINT} | {"image_sha256": row["evidence_sha256"]}

    def locate(self, row, status=201, **overrides):
        body = self.identity(row) | {
            "origin": "device", "origin_ref": "AXI report 23", "category": "void",
            "box": [5, 3, 28, 29], "note": "候选点位",
        } | overrides
        return self.post(row, "locations", body, status)

    def test_raw_image_and_bidirectional_links_survive_replay(self):
        row = self.capture()
        identical = self.capture(status=200)
        self.assertEqual(row["id"], identical["id"])
        self.assertEqual(row["lot"], "B01")
        self.assertEqual(row["evidence_sha256"], hashlib.sha256(self.original).hexdigest())
        self.assertEqual(row["axi"]["target_id"], self.target)
        original = self.client.get(row["axi"]["original_url"])
        self.assertEqual(original.content, self.original)
        self.assertIn("attachment", original.headers["content-disposition"])
        self.assertEqual(self.detail(self.target)["axi_links"][0]["id"], row["id"])
        filters = {"stage": "AXI", "board": POINT["board_id"], "side": "top", "location": "U01-02"}
        result = self.client.get("/api/inspections", params=filters).json()["records"]
        self.assertEqual([item["id"] for item in result], [row["id"]])
        self.assertEqual(self.client.get("/api/inspections", params=filters | {"side": "bottom"}).json()["records"], [])

    def test_preserve_raw_axis_order_and_gray_range(self):
        row = self.capture(original=image_bytes(oriented=True))
        preview = self.client.get(row["image_url"]).content
        with Image.open(BytesIO(preview)) as image:
            self.assertEqual(image.size, (60, 30))
            self.assertEqual(image.getpixel((3, 5)), (255, 0, 0))
            self.assertEqual(len(image.getexif()), 0)
        stream = BytesIO()
        raster = Image.new("I;16", (3, 1))
        for x, value in enumerate((0, 32768, 65535)):
            raster.putpixel((x, 0), value)
        raster.save(stream, format="PNG")
        gray = self.capture(CAPTURE | {"event_id": "AXI-02", "image_id": "XRAY-GRAY"}, original=stream.getvalue())
        with Image.open(BytesIO(self.client.get(gray["image_url"]).content)) as image:
            self.assertEqual([image.getpixel((x, 0))[0] for x in range(3)], [0, 127, 255])

    def test_refuse_mismatched_target_and_duplicate_identity_without_partial_row(self):
        for field, value in {"board_id": "WRONG", "side": "bottom", "location": "U01-01", "lot": "wrong"}.items():
            with self.subTest(field=field):
                self.capture(CAPTURE | {field: value}, status=409)
        self.capture(CAPTURE | {"source_ref": None}, status=422)
        self.capture(original=b"not an image", status=422)
        self.assertEqual(self.detail(self.target)["axi_links"], [])
        row = self.capture()
        second = self.anchor(event_id="AOI-02")
        self.capture(target=second, status=409)
        self.capture(CAPTURE | {"event_id": "AXI-02", "image_id": "XRAY-NEW"}, status=409)
        self.capture(CAPTURE | {"event_id": "AXI-02"}, original=image_bytes(124), status=409)
        self.capture(CAPTURE | {"event_id": "AXI-03", "image_id": "XRAY-NEW"}, target=row["id"], status=409)
        listed = self.client.get("/api/inspections?stage=AXI").json()["records"]
        self.assertEqual([item["id"] for item in listed], [row["id"]])

    def test_validate_original_box_and_preserve_device_evidence(self):
        row = self.capture()
        for box in ([0, 0, 61, 30], [1, 1, 1, 6], [5, 5, 2, 7], [0, 0, 27.5, 31], [False, 0, 12, 20]):
            self.locate(row, status=422, box=box)
        self.locate(row, status=409, image_sha256="0" * 64)
        full = self.locate(row, box=[0, 0, 60, 30])
        replay = self.locate(row, status=200, box=[0, 0, 60, 30])
        self.assertEqual((full["location_ids"], replay["created"]), (replay["location_ids"], 0))
        self.assertEqual(full["inspection"]["axi"]["candidate_count"], 1)
        self.assertEqual(full["inspection"]["axi"]["candidates"][0]["origin"], "device")
        self.assertIsNone(full["inspection"]["axi"]["candidates"][0]["review"])

    def test_human_review_binds_exact_box_and_versions(self):
        row = self.capture()
        box_id = self.locate(row)["location_ids"][0]
        other = self.capture(CAPTURE | {"event_id": "AXI-02", "image_id": "OTHER"}, image_bytes(112))
        body = self.identity(row) | {
            "reviewer": "DEMO-QA", "decision": "reinspect", "note": "需同点其他视图", "expected_revision": 0,
        }
        path = f"locations/{box_id}/reviews"
        self.post(row, path, body | {"board_id": "WRONG"}, 409)
        self.post(other, path, body | self.identity(other), 404)
        first = self.post(row, path, body, 201)
        self.assertEqual(first["axi"]["candidates"][0]["review"]["revision"], 1)
        self.post(row, path, body, 200)
        self.post(row, path, body | {"note": "another opinion"}, 409)
        second = self.post(row, path, body | {"expected_revision": 1, "decision": "false_call"}, 201)
        history = second["axi"]["candidates"][0]["review_history"]
        self.assertEqual([item["decision"] for item in history], ["reinspect", "false_call"])
        self.assertEqual(second["machine_result"], "fail")
        generic = {k: v for k, v in body.items() if k != "image_sha256"} | {"event_id": row["event_id"]}
        self.assertEqual(self.client.post(f"/api/inspections/{row['id']}/reviews", json=generic).status_code, 409)

    def test_frame_review_works_without_a_box_and_keeps_box_reviews_independent(self):
        row = self.capture()
        body = self.identity(row) | {
            "reviewer": "DEMO-QA", "decision": "reinspect", "note": "图像缺少可核实的同点证据", "expected_revision": 0,
        }
        self.post(row, "frame-reviews", body | {"image_sha256": "0" * 64}, 409)
        first = self.post(row, "frame-reviews", body, 201)
        self.assertEqual(first["axi"]["candidate_count"], 0)
        self.assertEqual(first["review"]["scope"], "image")
        self.assertEqual(first["review"]["revision"], 1)
        self.post(row, "frame-reviews", body, 200)
        self.post(row, "frame-reviews", body | {"note": "changed from stale view"}, 409)
        item = self.locate(row)["location_ids"][0]
        box_reviewed = self.post(row, f"locations/{item}/reviews", body, 201)
        self.assertEqual(box_reviewed["review"]["revision"], 1)
        self.assertEqual(box_reviewed["axi"]["candidates"][0]["review"]["revision"], 1)
        amended = self.post(row, "frame-reviews", body | {"expected_revision": 1}, 201)
        self.assertEqual(amended["review"]["revision"], 2)
        self.assertEqual(amended["axi"]["candidates"][0]["review"]["revision"], 1)

    def test_concurrent_box_reviews_use_current_revision(self):
        row = self.capture()
        box_id = self.locate(row)["location_ids"][0]
        def submit(note):
            body = self.identity(row) | {
                "reviewer": "QA", "decision": "reinspect", "note": note, "expected_revision": 0,
            }
            return self.client.post(f"/api/inspections/{row['id']}/axi/locations/{box_id}/reviews", json=body).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(submit, ["one", "two"])), [201, 409])

    def test_base_model_grounding_validate_scale_and_atomic_parse(self):
        row = self.capture()
        point = self.identity(row)
        self.post(row, "suggest", point | {"image_sha256": "0" * 64}, 409)
        self.assertFalse(self.runtime.calls)
        output = self.post(row, "suggest", point, 200)
        box = output["inspection"]["axi"]["candidates"][0]
        self.assertEqual((box["origin"], box["box"], box["model_revision"]), ("base_model", [6, 3, 20, 17], "test-pin"))
        self.assertEqual(self.post(row, "suggest", point, 200)["created"], 0)
        self.runtime.result = json.dumps([
            {"category": "void", "bbox_2d": [0, 0, 1000, 1000], "note": "new valid"},
            {"category": "other", "bbox_2d": [10, 0, 1001, 1000], "note": "out of bounds"},
        ])
        self.post(row, "suggest", point, 502)
        self.runtime.result = "[]"
        self.assertEqual(self.post(row, "suggest", point, 200)["location_ids"], [])
        self.runtime.finish_reason = "length"
        self.post(row, "suggest", point, 502)
        self.assertEqual(self.detail(row["id"])["axi"]["candidate_count"], 1)
