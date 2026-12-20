"""Application defaults and admission checks without CUDA or public API calls."""
import hashlib
import os
import secrets
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from gongtu.app import create_app
from gongtu.bailian import Bailian
from gongtu.enterprise.security import Access
from gongtu.enterprise.sources import Sources
from gongtu.mock.fixtures import make_image
from gongtu.runtime import RuntimeFailure
from gongtu.sealed_runtime import RELEASE, SealedRuntime
from gongtu.store import Store
from scripts.sealed_worker import validated_box
from scripts.verify_sealed_models import MANIFEST


class SealedTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, GONGTU_WORKER="0", GONGTU_REQUIRE_LOGIN="1",
                                     GONGTU_INFERENCE_TOKEN_FILE=""))
        store = Store(self.tmp / "demo.sqlite3")
        app = create_app(store=store, sources=Sources(store, {}))
        password = secrets.token_urlsafe(25)
        Access(store).create_user("test-sealed", "验收账号", "operator", password)
        self.client = self.enterContext(TestClient(app, base_url="http://127.0.0.1"))
        self.client.post("/api/platform/session", json={"username": "test-sealed", "password": password}).raise_for_status()

    def test_offline_default_does_not_contact_bailian_or_base(self):
        self.assertEqual(hashlib.sha256(MANIFEST.read_bytes()).hexdigest(), RELEASE)
        with patch.object(Bailian, "reference") as cloud, patch("gongtu.runtime.LocalRuntime.ask") as base:
            data = self.client.get("/api/status").json()
            self.assertEqual(data["execution"], "private_gpu")
            self.assertFalse(any(m["available"] for m in data["models"].values()))
            self.assertEqual(self.client.post("/api/assistant/ask", data={"question": "说明印刷工序"}).status_code, 503)
            self.assertEqual(self.client.post("/api/platform/tts", json={"text": "焊膏"}).status_code, 503)
            cloud.assert_not_called()
            base.assert_not_called()

    def test_release_mismatch_and_transport(self):
        path = self.tmp/"session"
        path.write_text(secrets.token_hex(32))
        with patch.dict(os.environ, GONGTU_INFERENCE_TOKEN_FILE=str(path)), patch("gongtu.sealed_runtime.httpx.Client") as client:
            session = client.return_value.__enter__.return_value
            response = session.post.return_value
            response.status_code = 200
            response.json.return_value = {"release": "other", "answer": "old"}
            with self.assertRaisesRegex(RuntimeFailure, "不匹配"):
                SealedRuntime().ask("system", "prompt", None)
            kwargs = client.call_args.kwargs
            self.assertTrue(kwargs["base_url"].startswith("http://127.0.0.1:"))
            self.assertFalse(kwargs["trust_env"])
            self.assertFalse(kwargs["follow_redirects"])
            response.status_code = 429
            with self.assertRaisesRegex(RuntimeFailure, "另一项"):
                SealedRuntime().ask("system", "prompt", None)
            self.assertEqual(session.post.call_count, 2)

    def test_normal_reference_is_explicit_and_single_turn(self):
        board, other = make_image("AOI", "A"), make_image("AOI", "B")
        send = self.client.post
        endpoint = "/api/assistant/ask"
        with patch.object(SealedRuntime, "_request") as request:
            request.return_value = dict(answer="已观察", elapsed_ms=1, release=RELEASE)
            self.assertEqual(send(endpoint,files={"reference_image": ("ref.png",other)}).status_code,422)
            self.assertEqual(send(endpoint,files={"image": ("a.png",board),
                                                 "reference_image": ("ref.png",board)}).status_code,422)
            request.assert_not_called()
            res = send(endpoint, data={"question":"核对裸板图案"}, files={"image": ("a.png",board),
                                                                     "reference_image": ("ref.png",other)})
            self.assertEqual(res.status_code,200)
            self.assertEqual([x.args[0] for x in request.call_args_list],["vision","text"])
            self.assertTrue(request.call_args_list[0].args[1]["reference"])
            self.assertNotIn("reference", request.call_args_list[1].args[1])
            self.assertIsNone(request.call_args_list[1].args[1]["question"])
            self.assertTrue(res.json()["reference_sha256"])

    def test_confirmed_review_and_serena(self):
        def infer(role, job):
            if role == "speech":
                return {"transcript": "请核对", "model_transcript":"请核对"}
            if role == "tts":
                return {"audio": "invalid"}
            self.assertEqual(job["review"], "请简要解释焊膏检测的目的")
            return {"answer": "检查印刷结果", "elapsed_ms": 1}

        with patch.object(SealedRuntime, "_request", side_effect=infer):
            receipt = self.client.post("/api/assistant/transcribe", files={"audio":("input.wav",b"fixture")}).json()
            self.assertFalse(receipt["human_verified"])
            result = self.client.post("/api/assistant/ask", data={
                "input_source":"speech", "speech_record_id":receipt["speech_record_id"], "question":"请简要解释焊膏检测的目的"})
            self.assertEqual(result.status_code,200)
            with patch("gongtu.enterprise.speech.speak") as system:
                self.assertEqual(self.client.post("/api/platform/tts", json={"text":"播报"}).status_code,502)
                system.assert_not_called()

    def test_incomplete_visual_observation_retries_only_in_private_service(self):
        endpoint = "/api/assistant/ask"
        files = {"image": ("source.png", make_image("AOI", "A"))}
        question = "请帮我核对现场工位标识"
        first = RuntimeFailure(422, "incomplete")
        reply = {"elapsed_ms": 10, "answer": "相对位置有待复核"}
        with patch.object(Bailian, "reference") as cloud, patch.object(SealedRuntime, "_request") as ask:
            ask.side_effect = [first, reply, reply]
            result = self.client.post(endpoint, files=files, data={"question": question}).json()
            self.assertIn("补充观察", result["answer"])
            self.assertEqual(result["model_stages"][0]["retry"], "independent_view")
            self.assertEqual([call.args[0] for call in ask.call_args_list], ["vision", "vision", "text"])
            jobs = [call.args[1] for call in ask.call_args_list]
            self.assertEqual(jobs[0]["image"], jobs[1]["image"])
            self.assertNotIn(question, jobs[1]["prompt"])
            self.assertIn(question, jobs[2]["prompt"])
            for failure, count in [(RuntimeFailure(503, "offline"), 1), (first, 2)]:
                ask.reset_mock()
                ask.side_effect = failure
                self.assertEqual(self.client.post(endpoint, files=files, data={"question": question}).status_code,
                                 failure.status)
                self.assertEqual(ask.call_count, count)
            cloud.assert_not_called()

    def test_bare_board_boxes(self):
        self.assertEqual(validated_box("[10, 5, 100, 30]"),[10,5,100,30])
        for raw in ["NONE","[0,0,1001,23]", "[0,0,999,999]", "[40,0,10,21]", "[0,1,2,3] 后续文字"]:
            self.assertIsNone(validated_box(raw))
