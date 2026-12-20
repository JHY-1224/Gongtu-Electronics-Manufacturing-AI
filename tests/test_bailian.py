"""All providers are replaced at the network boundary. No paid requests or user keys."""
import base64
import json
import os
import secrets
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from gongtu.app import EXAMPLE_IMAGE, create_app
from gongtu.bailian import Bailian, CHAT_MODELS, DECISION, PCM_LIMIT, SPEECH, VISION
from gongtu.enterprise.security import Access
from gongtu.enterprise.sources import Sources
from gongtu.store import Store


class ReferenceTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.secret = secrets.token_urlsafe(24)
        self.enterContext(patch.dict(os.environ, GONGTU_BAILIAN_WORKSPACE="llm-fixture",
                                    DASHSCOPE_API_KEY=self.secret, GONGTU_BAILIAN_ENV_FILE="",
                                    GONGTU_REQUIRE_LOGIN="0", GONGTU_WORKER="0"))
        store = Store(self.root / "test.db")
        app = create_app(store=store, sources=Sources(store, {}))
        self.client = self.enterContext(TestClient(app, base_url="http://127.0.0.1"))
        password = secrets.token_urlsafe(16)
        Access(store).create_user("client-test", "测试", "viewer", password)
        self.assertEqual(self.client.post("/api/platform/session", json={
            "username":"client-test", "password":password}).status_code, 200)
        self.path = "/api/assistant/reference"
        self.body = dict(model=VISION, question="测试", confirmed=True)
        self.post = self.enterContext(patch("gongtu.bailian.httpx.Client.post", autospec=True))
        self.connect = self.enterContext(patch("gongtu.bailian.connect"))
        self.reply = {"choices":[{"message":{"content":"答复", "reasoning_content":"不可展示"}, "finish_reason":"stop"}]}
        self.post.return_value = httpx.Response(200, json=self.reply)

    def request(self, **changes):
        return self.client.request("POST", self.path, json=self.body | changes)

    def test_boundary(self):
        result = self.client.get("/api/platform/bailian")
        self.assertNotIn(self.secret, result.text)
        self.assertEqual(len(result.json()["models"]), 5)
        for changes in (dict(model="unknown"),dict(confirmed=False),dict(confirmed=1),dict(history=["x"]),
                        dict(question=" "),dict(question="x"*2001),dict(endpoint="https://example.net")):
            self.assertEqual(self.request(**changes).status_code,422)
        self.client.cookies.clear()
        self.assertEqual(self.request().status_code,401)
        self.post.assert_not_called()
        self.connect.assert_not_called()

    def test_no_implicit_enable_or_other_host(self):
        for space in ("", "llm-test.attacker", "llm-test/path"):
            with patch.dict(os.environ, GONGTU_BAILIAN_WORKSPACE=space):
                self.assertFalse(Bailian().catalog()["configured"])
        envfile = self.root / "test.env"
        envfile.write_text("ASSISTANT_TEXT_API_KEY=" + self.secret + "\nASSISTANT_TEXT_MODEL_BASE_URL=https://example.org")
        envfile.chmod(0o600)
        with patch.dict(os.environ, GONGTU_BAILIAN_ENV_FILE=str(envfile)):
            self.assertFalse(Bailian().catalog()["configured"])
            envfile.write_text("DASHSCOPE_API_KEY=" + self.secret)
            self.assertTrue(Bailian().catalog()["configured"])
            envfile.chmod(0o644)
            self.assertFalse(Bailian().catalog()["configured"])

    def test_question_only(self):
        for model in CHAT_MODELS:
            result = self.request(model=model)
            self.assertEqual(result.json()["answer"],"答复")
            self.assertNotIn("不可展示",result.text)
            args, kw = self.post.call_args
            self.assertEqual(args[-1],"https://llm-fixture.cn-beijing.maas.aliyuncs.com/compatible-mode/v1/chat/completions")
            self.assertEqual(kw["json"]["messages"],[{"role":"user","content":"测试"}])
            self.assertEqual(kw["json"]["model"],model)
            if model == "glm-5.4":
                self.assertNotIn("enable_thinking",kw["json"])
        self.assertEqual(self.post.call_count,4)

    def test_decision_is_not_chat(self):
        self.post.return_value = httpx.Response(200, json={"answers":{"check":{"type":"noul","noul":0.87}}})
        self.assertIn("87.0%",self.request(model=DECISION).json()["answer"])
        self.assertTrue(self.post.call_args.args[-1].endswith("/systemone"))
        self.assertNotIn("messages",self.post.call_args.kwargs["json"])
        self.post.return_value = httpx.Response(200, json={"answers":{"check":{"type":"noul","noul":1.2}}})
        self.assertEqual(self.request(model=DECISION).status_code,502)

    def test_no_retry_or_raw_errors(self):
        self.post.return_value = httpx.Response(403, text="AllocationQuota.FreeTierOnly "+self.secret)
        response = self.request()
        self.assertEqual(response.status_code,403)
        self.assertNotIn(self.secret,response.text)
        self.post.side_effect = httpx.ReadTimeout(self.secret)
        response = self.request()
        self.assertEqual(response.status_code,504)
        self.assertNotIn(self.secret,response.text)
        self.assertEqual(self.post.call_count,2)

    def test_one_reencoded_image(self):
        def send(data, confirm):
            return self.client.request("POST",self.path+"-image",data=dict(confirmed=confirm,question="标记"),
                                       files={"image":("ignored.png",data,"image/png")})
        self.assertEqual(send(b"not an image","true").status_code,422)
        self.assertEqual(send(EXAMPLE_IMAGE,"false").status_code,422)
        self.post.assert_not_called()
        self.assertEqual(send(EXAMPLE_IMAGE+b"private-metadata","true").status_code,200)
        body = self.post.call_args.kwargs["json"]
        self.assertEqual(body["model"],VISION)
        image, text = body["messages"][0]["content"]
        self.assertNotIn(b"private-metadata",base64.b64decode(image["image_url"]["url"].split(",")[1]))
        self.assertEqual(text["text"],"标记")

    def test_audio_requires_final_event(self):
        def send(pcm):
            return self.client.request("POST",self.path+"-audio",data={"confirmed":"true"},
                                       files={"audio":("input.pcm",pcm,"audio/pcm")})
        self.assertEqual(send(b"x").status_code,422)
        self.assertEqual(send(bytes(PCM_LIMIT+2)).status_code,422)
        self.connect.assert_not_called()
        ws = self.connect.return_value.__enter__.return_value
        def events(last):
            for event, sentence in [("task-started",{}),("result-generated",{"sentence_end":False,"text":"中间稿"}),
                                    ("result-generated",{"sentence_end":True,"text":"确认稿"}),(last,{})]:
                task = json.loads(ws.send.call_args_list[0].args[0])["header"]["task_id"]
                yield json.dumps({"header":{"event":event,"task_id":task},"payload":{"output":{"sentence":sentence}}})
        ws.recv.side_effect=events("task-finished")
        self.assertEqual(send(bytes(3200)).json(),{"model":SPEECH,"transcript":"确认稿"})
        ws.reset_mock()
        ws.recv.side_effect=events("task-failed")
        self.assertEqual(send(bytes(3200)).status_code,502)
