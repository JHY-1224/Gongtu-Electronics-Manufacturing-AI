"""Explicit, single-turn text references. Never called by the local inference path."""

import base64
import json
import os
import re
import time
from contextlib import contextmanager
from pathlib import Path
from threading import Lock
from typing import Annotated
from uuid import uuid4

import httpx
from fastapi import Form, HTTPException, Request, UploadFile
from pydantic import Field, StrictBool
from websockets.exceptions import WebSocketException
from websockets.sync.client import connect

from .contracts import Contract
from .media import MAX_IMAGE_BYTES, normalize_image

CHAT_MODELS = {
    "glm-5.4": "GLM 5.4",
    "kimi-k3.1-pro": "Kimi K3.1 Pro",
    "deepseek-v4.1-flash-1214": "DeepSeek V4.1 Flash",
    "qwen4-35b-a3b": "千问 4 35B A3B",
}
DECISION = "decision-model"
VISION = "qwen4-35b-a3b"
SPEECH = "paraformer-realtime-v2"
PCM_RATE = 16000
PCM_LIMIT = 60 * 2 * PCM_RATE
MODELS = {**CHAT_MODELS, DECISION: "Decision Model"}


class CloudQuestion(Contract):
    model: str
    question: Annotated[str, Field(min_length=1, max_length=2000)]
    confirmed: StrictBool


def _credential():
    # An explicitly configured file takes precedence. Do not load it into os.environ.
    source = os.getenv("GONGTU_BAILIAN_ENV_FILE")
    if not source:
        return os.getenv("DASHSCOPE_API_KEY", "").strip()
    path = Path(source)
    try:
        if not path.is_file() or path.is_symlink() or path.stat().st_mode & 0o077:
            return ""
        allowed = {"ASSISTANT_TEXT_API_KEY", "ASSISTANT_TEXT_MODEL_BASE_URL", "DASHSCOPE_API_KEY"}
        settings = {}
        for line in path.read_text(encoding="utf-8").splitlines():
            name, sep, value = line.partition("=")
            if sep and name.strip() in allowed:
                settings[name.strip()] = value.strip().strip("\"'")
        if "DASHSCOPE_API_KEY" in settings:
            return settings["DASHSCOPE_API_KEY"]
        if settings.get("ASSISTANT_TEXT_MODEL_BASE_URL", "").rstrip("/") == "https://dashscope.aliyuncs.com/compatible-mode/v1":
            return settings.get("ASSISTANT_TEXT_API_KEY", "")
    except (OSError, UnicodeError):
        pass
    return ""


def _payload(model, question, image=None):
    if model == DECISION:
        return "systemone", {"model": model, "state": question, "questions": {
            "check": {"type": "noul", "instructions": "根据给出的陈述或是非题，判断其结论是否成立。"}
        }}
    options = {"enable_thinking": False}
    if model == "glm-5.4":
        options = {"reasoning_effort": "low"}
    elif model == "deepseek-v4.1-flash-1214":
        options = {}  # Use this version's own reasoning defaults.
    content = question
    if image is not None:
        content = [
            {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(image).decode("ascii")}},
            {"type": "text", "text": question},
        ]
    return "chat/completions", {
        "model": model, "stream": False, "max_tokens": 1024, **options,
        "messages": [{"role": "user", "content": content}],
    }


def _answer(data, model):
    if model == DECISION:
        result = data["answers"]["check"]
        probability = result["noul"]
        if (result.get("type") != "noul" or type(probability) not in (float, int)
                or not 0 <= probability <= 1):
            raise ValueError
        return f"模型给出“是”的概率为 {probability:.1%}。仅作判断参考，不作为放行依据。", "stop"
    choice = data["choices"][0]
    answer = choice["message"]["content"]
    finish = choice["finish_reason"]
    if not isinstance(answer, str) or not answer.strip() or finish not in ("stop", "length"):
        raise ValueError
    return answer.strip(), finish


class Bailian:
    def __init__(self):
        workspace = os.getenv("GONGTU_BAILIAN_WORKSPACE", "").strip()
        self.host = ""
        self._key = ""
        self._lock = Lock()
        if re.fullmatch(r"llm-[a-z0-9-]{1,55}", workspace):
            self.host = f"{workspace}.cn-beijing.maas.aliyuncs.com"
            key = _credential()
            if key and key.isascii() and key.isprintable() and " " not in key:
                self._key = key

    def catalog(self):
        return {"configured": bool(self._key), "vision": VISION, "speech": SPEECH, "models": [
            {"id": code, "name": name, "kind": "decision" if code == DECISION else "chat"}
            for code, name in MODELS.items()
        ]}

    @contextmanager
    def _call(self):
        if not self._key:
            raise HTTPException(503, "百炼连接未配置，请使用项目模型。")
        if not self._lock.acquire(blocking=False):
            raise HTTPException(429, "已有云端请求正在运行，请稍后再试。")
        try:
            yield {"Authorization": "Bearer " + self._key}
        except (httpx.TimeoutException, TimeoutError):
            raise HTTPException(504, "百炼响应超时，未自动重试。") from None
        except (httpx.HTTPError, WebSocketException, OSError, ValueError, TypeError, KeyError, IndexError, AttributeError):
            raise HTTPException(502, "未能获取有效的百炼答复，未自动重试。") from None
        finally:
            self._lock.release()

    def reference(self, body, image=None):
        if body.model not in MODELS or not body.confirmed or (image is not None and body.model != VISION):
            raise HTTPException(422, "请选择支持的模型，并确认本次云端发送。")
        with self._call() as headers:
            path, payload = _payload(body.model, body.question, image)
            url = f"https://{self.host}/compatible-mode/v1/{path}"
            with httpx.Client(trust_env=False, follow_redirects=False, timeout=httpx.Timeout(60, connect=20)) as client:
                response = client.post(url, json=payload, headers=headers)
            if response.status_code != 200:
                if response.status_code == 403 and b"AllocationQuota.FreeTierOnly" in response.content:
                    raise HTTPException(403, "该模型免费额度已用尽，已停止调用。")
                if response.status_code in (401, 403):
                    raise HTTPException(403, "百炼鉴权失败或该模型未获授权，请检查工作空间及额度。")
                if response.status_code == 429:
                    raise HTTPException(429, "百炼请求受限，请稍后再试。")
                raise HTTPException(502, "百炼暂时无法回答，请检查模型可用性或改用项目模型。")
            answer, finish = _answer(response.json(), body.model)
            if self._key in answer:
                raise ValueError
            return {"model": body.model, "answer": answer, "finish_reason": finish, "answer_source": "bailian"}

    def transcribe(self, pcm):
        if not 0 < len(pcm) <= PCM_LIMIT or len(pcm) % 2:
            raise HTTPException(422, "请使用 60 秒内的单声道 16 kHz PCM16 录音。")
        url = f"wss://{self.host}/api-ws/v1/inference"
        with self._call() as headers, connect(url, additional_headers=headers, proxy=None, open_timeout=15,
                                               close_timeout=3, max_queue=1024, max_size=262144) as ws:
            task = str(uuid4())

            def send(action, **fields):
                ws.send(json.dumps({"header": {"action": action, "task_id": task, "streaming": "duplex"},
                                    "payload": {"input": {}, **fields}}))

            def receive(deadline):
                event = json.loads(ws.recv(timeout=max(0, deadline - time.monotonic())))
                header = event["header"]
                if header["task_id"] != task or header["event"] == "task-failed":
                    raise ValueError
                return header["event"], event["payload"]

            send("run-task", task_group="audio", task="asr", function="recognition", model=SPEECH,
                 parameters={"format": "pcm", "sample_rate": PCM_RATE})
            if receive(time.monotonic() + 15)[0] != "task-started":
                raise ValueError
            # Pace 100 ms frames. Read only final sentences and require task-finished.
            start = time.monotonic()
            for offset in range(0, len(pcm), 3200):
                time.sleep(max(0, start + offset / (2 * PCM_RATE) - time.monotonic()))
                ws.send(pcm[offset:offset + 3200])
            send("finish-task")
            sentences = []
            deadline = time.monotonic() + 25
            while True:
                event, payload = receive(deadline)
                if event == "task-finished":
                    break
                if event == "result-generated":
                    sentence = payload["output"]["sentence"]
                    if sentence.get("sentence_end") is True:
                        sentences.append(sentence["text"])
            text = "".join(sentences).strip()
            if not text or self._key in text:
                raise ValueError
            return {"transcript": text, "model": SPEECH}


def attach_bailian(app, access):
    service = Bailian()

    @app.get("/api/platform/bailian")
    def catalog():
        return service.catalog()

    @app.post("/api/assistant/reference")
    def reference(request: Request, body: CloudQuestion):
        access.require(request)
        return service.reference(body)

    @app.post("/api/assistant/reference-image")
    def image_reference(request: Request, image: UploadFile, question: Annotated[str, Form(min_length=1, max_length=2000)],
                        confirmed: Annotated[str, Form()]):
        access.require(request)
        if confirmed != "true" or not question.strip():
            raise HTTPException(422, "请确认本次图片和问题。")
        raw = image.file.read(MAX_IMAGE_BYTES + 1)
        if len(raw) > MAX_IMAGE_BYTES:
            raise HTTPException(413, "图片超过 8 MB。")
        return service.reference(CloudQuestion(model=VISION, question=question, confirmed=True), normalize_image(raw))

    @app.post("/api/assistant/reference-audio")
    def audio_reference(request: Request, audio: UploadFile, confirmed: Annotated[str, Form()]):
        access.require(request)
        if confirmed != "true" or audio.content_type != "audio/pcm":
            raise HTTPException(422, "请确认本次 PCM 语音转写。")
        return service.transcribe(audio.file.read(PCM_LIMIT + 1))
