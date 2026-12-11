"""Local API checks for the evidence matching and model routing contracts."""

import json
import tempfile
import unittest
from io import BytesIO
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image

from gongtu.app import create_app
from gongtu.runtime import RuntimeFailure
from gongtu.store import Store


class StubRuntime:
    def __init__(self):
        self.calls = []

    def status(self):
        return {"models": {}, "busy": False, "execution": "test", "adapter": None}

    def ask(self, system, prompt, frame):
        self.calls.append((system, prompt, frame))
        return {"answer": "核对同板记录 [K1] [K99]", "mode": "vision" if frame else "text"}

    def transcribe(self, audio, suffix):
        return {"transcript": "SPI 锡膏印刷", "model": "test"}


class WorkbenchTests(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        self.db_path = Path(self.scratch.name) / "inspections.sqlite3"
        self.runtime = StubRuntime()
        self.store = Store(self.db_path)
        self.client = self.enterContext(TestClient(
            create_app(self.runtime, self.store), base_url="http://127.0.0.1",
        ))
        self.event = {
            "source": "test-export", "event_id": "EV-001", "board_id": "BOARD-001",
            "lot": "LOT-01", "stage": "SPI", "side": "top", "location": "U12-2",
            "machine_result": "fail",
            "measurement": {"feature": "体积", "unit": "%", "value": "65", "lower": "70", "upper": "115"},
        }
        out = BytesIO()
        Image.new("RGB", (24, 12), "#34705a").save(out, format="PNG")
        self.image = out.getvalue()

    def register(self, event=None, image=None):
        fields = {"event": (None, json.dumps(event or self.event))}
        if image is not None:
            fields["image"] = ("board.png", image, "image/png")
        return self.client.post("/api/inspections", files=fields)

    def test_identical_import_and_conflicting_export(self):
        first = self.register(image=self.image)
        self.assertEqual(first.status_code, 201, first.text)
        row = first.json()
        self.assertEqual(row["measurement_result"], "below_lower")
        same = self.register(image=self.image)
        self.assertEqual(same.status_code, 200, same.text)
        self.assertEqual(same.json()["id"], row["id"])
        self.assertEqual(self.register(image=None).status_code, 409)
        self.assertEqual(self.register({**self.event, "board_id": "DIFFERENT"}, self.image).status_code, 409)
        self.assertEqual(self.client.get(row["image_url"]).headers["content-type"], "image/png")
        self.assertEqual(len(self.client.get("/api/inspections?board=BOARD-001").json()["records"]), 1)
        self.assertEqual(self.client.get("/api/inspections?stage=AXI").json()["records"], [])
        self.assertEqual(Store(self.db_path).get(row["id"])["evidence_sha256"], row["evidence_sha256"])

    def test_append_review_and_guard_board_and_revision(self):
        rec = self.register().json()
        endpoint = f"/api/inspections/{rec['id']}/reviews"
        review = {
            "board_id": "BOARD-001", "event_id": "EV-001", "side": "top",
            "location": "U12-2", "reviewer": "local-test", "decision": "reinspect",
            "note": "复查同板测量记录", "expected_revision": 0,
        }
        self.assertEqual(self.client.post(endpoint, json={**review, "board_id": "wrong"}).status_code, 409)
        first = self.client.post(endpoint, json=review)
        self.assertEqual(first.status_code, 201, first.text)
        self.assertEqual(self.client.post(endpoint, json=review).status_code, 409)
        second = self.client.post(endpoint, json={
            **review, "expected_revision": 1, "decision": "confirmed_defect",
        })
        self.assertEqual(second.status_code, 201, second.text)
        self.assertEqual([r["revision"] for r in second.json()["review_history"]], [1, 2])
        self.assertEqual(second.json()["machine_result"], "fail")

    def test_route_text_image_and_associated_record(self):
        row = self.register(image=self.image).json()
        path = "/api/assistant/ask"
        text = self.client.post(path, data={"question": "SPI 锡膏量低怎么排查？"})
        self.assertEqual(text.status_code, 200, text.text)
        self.assertNotIn("[K99]", text.json()["answer"])
        self.assertIsNone(self.runtime.calls[-1][2])
        speech = self.client.post(path, data={
            "question": "核查看似 SPI 的语音稿", "input_source": "speech",
        })
        self.assertEqual(speech.status_code, 200, speech.text)
        self.assertEqual(speech.json()["input_source"], "speech")
        self.assertIn("提问来自可编辑的语音转写", self.runtime.calls[-1][1])
        associated = self.client.post(path, data={
            "question": "核查这条记录", "inspection_id": row["id"],
        })
        self.assertEqual(associated.status_code, 200, associated.text)
        self.assertEqual(associated.json()["mode"], "vision")
        self.assertEqual([item["stage"] for item in associated.json()["model_stages"]], ["vision", "text"])
        self.assertIsNotNone(self.runtime.calls[-2][2])
        self.assertIsNone(self.runtime.calls[-1][2])
        self.assertIn("视觉模型待核观察", self.runtime.calls[-1][1])
        self.assertIn("BOARD-001", self.runtime.calls[-1][1])
        self.assertEqual(associated.json()["image_sha256"], row["evidence_sha256"])
        unrelated = self.client.post(path, data={"question": "核查", "inspection_id": row["id"]},
                                     files={"image": ("other.png", self.image, "image/png")})
        self.assertEqual(unrelated.status_code, 422, unrelated.text)

    def test_example_and_explicit_error_after_visual_stage(self):
        sample = self.client.get("/api/examples/board")
        self.assertEqual(sample.headers["content-type"], "image/png")
        with Image.open(BytesIO(sample.content)) as image:
            self.assertEqual(image.size, (320, 200))
        native_ask = self.runtime.ask

        def vision_only(system, prompt, frame):
            if frame is None:
                raise RuntimeFailure(503, "文字模型不可用")
            return native_ask(system, prompt, frame)

        self.runtime.ask = vision_only
        response = self.client.post("/api/assistant/ask", data={"example": "true"})
        self.assertEqual(response.status_code, 503)
        self.assertIn("视觉取证已完成，文字答复失败", response.json()["detail"])
        self.assertEqual(len(self.runtime.calls), 1)

    def test_invalid_input_and_cross_origin(self):
        self.assertEqual(self.register(image=b"not an image").status_code, 422)
        bad = {**self.event, "measurement": {**self.event["measurement"], "lower": "200"}}
        self.assertEqual(self.register(bad).status_code, 422)
        found = self.client.post("/api/assistant/ask", data={"question": "SPI"},
                                 headers={"Origin": "https://example.org"})
        self.assertEqual(found.status_code, 403)
        self.assertEqual(self.client.get("/api/inspections/not-found").status_code, 404)
        self.assertEqual(self.client.get("/api/status", headers={"Host": "example.org"}).status_code, 400)

    def test_transcript_is_unverified_and_traceable(self):
        response = self.client.post("/api/assistant/transcribe",
                                    files={"audio": ("voice.wav", b"test", "audio/wav")})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertFalse(response.json()["human_verified"])
        self.assertEqual(len(response.json()["audio_sha256"]), 64)


if __name__ == "__main__":
    unittest.main()
