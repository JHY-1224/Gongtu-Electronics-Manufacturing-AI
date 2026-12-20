"""Application client for the pinned private GPU service. No network fallback."""
import base64
import json
import os
import subprocess
import tempfile
from pathlib import Path

import httpx

from .asr_context import normalize_terms
from .asr_identifiers import correct_identifiers
from .media import AUDIO_SUFFIXES
from .runtime import ROOT, RuntimeFailure

RELEASE = "06e099faa3dd622eabbe24b6fdbb6f89fd9dcb4b98857328743a74d6254666d3"
MODELS = {
    "text": ("Qwen3.5-9B · v13 LoRA", "v13-5f1adb0d3e79"),
    "vision": ("Qwen3-VL-8B · 主辅 LoRA", "v7-fb86822da26f-6cabc105b402"),
    "speech": ("Qwen3-ASR-1.7B · v8", "v8-7278e1e70fe2"),
    "tts": ("Qwen3-TTS-1.7B · Serena", "v8-0c0e3051f131"),
}
OFFLINE = "工途微调服务未连接，请检查私有推理服务和隧道。内容未转发至阿里云。"


class SealedRuntime:
    def __init__(self):
        self.port = int(os.getenv("GONGTU_INFERENCE_PORT", "55389"))
        self.token_file = os.getenv("GONGTU_INFERENCE_TOKEN_FILE")

    def _request(self, role=None, job=None):
        try:
            if not self.token_file:
                raise RuntimeFailure(503, OFFLINE)
            token = Path(self.token_file).read_text().strip()
            if len(token) < 32 or not token.isascii():
                raise RuntimeFailure(503, OFFLINE)
            with httpx.Client(base_url=f"http://127.0.0.1:{self.port}", trust_env=False, follow_redirects=False,
                              headers={"Authorization": "Bearer " + token},
                              timeout=httpx.Timeout(255 if role else 3, connect=2)) as client:
                response = client.post("/infer/" + role, json=job) if role else client.get("/status")
            if response.status_code == 429:
                raise RuntimeFailure(429, "工途微调服务正在处理另一项请求，请稍后再试。")
            if response.status_code == 422:
                message = "未识别到有效语音，请检查录音是否清晰且不超过 60 秒。" if role == "speech" else "输入过长、无效或生成未完整结束，请缩短内容后重试。"
                raise RuntimeFailure(422, message)
            if response.status_code == 503:
                raise RuntimeFailure(503, "工途推理组件加载或运行失败，请检查 GPU 服务。")
            response.raise_for_status()
            data = response.json()
            if not isinstance(data, dict) or data.get("release") != RELEASE:
                raise RuntimeFailure(503, "推理服务与应用封板版本不匹配，已停止使用。")
            return data
        except (OSError, ValueError, httpx.HTTPError) as exc:
            raise RuntimeFailure(503, OFFLINE) from exc

    def status(self):
        try:
            data = self._request()
        except RuntimeFailure:
            data = {}
        models = {
            key: {"id": name, "revision": revision, "available": bool(data) and key not in data.get("errors", []),
                  "resident": key in data.get("resident", [])}
            for key, (name, revision) in MODELS.items()
        }
        return {"execution": "private_gpu", "adapter": "工途微调服务", "models": models,
                "release": data.get("release"), "busy": bool(data.get("busy")), "speech_busy": bool(data.get("busy"))}

    def _infer(self, role, **job):
        result = self._request(role, job)
        name, revision = MODELS[role]
        return dict(result, model=name, revision=revision, mode=role)

    def ask(self, system, prompt, frame, *, question=None, review_transcript=None, reference=None):
        if frame is not None:
            result = self._infer("vision", system=system, prompt=prompt, image=base64.b64encode(frame).decode(),
                                 reference=base64.b64encode(reference).decode() if reference else None)
        else:
            result = self._infer("text", system=system, prompt=prompt, question=question, review=review_transcript)
        if not result.get("answer"):
            raise RuntimeFailure(502, "工途模型未返回可显示的答复")
        return result

    def ask_background(self, system, prompt, frame):
        return self.ask(system, prompt, frame)

    def transcribe(self, audio, suffix):
        result = self._infer("speech", audio=base64.b64encode(audio).decode(), suffix=suffix)
        if not result.get("transcript"):
            raise RuntimeFailure(422, "无法识别录音，请重新录制")
        if result.get("auxiliary_error") and suffix in AUDIO_SUFFIXES:
            self._crosscheck(result, audio, suffix)
        return result

    @staticmethod
    def _crosscheck(result, audio, suffix):
        # Only unresolved identifiers need independent offline audio evidence.
        home = Path(os.getenv("GONGTU_ASR_HOME", Path.home() / "Documents/Codex/Tools/qwen-transcribe"))
        engine = Path(os.getenv("GONGTU_ASR_SCRIPT", Path.home() / ".codex/skills/qwen-transcribe/scripts/transcribe.py"))
        python = home / "venv/bin/python"
        if not python.is_file() or not engine.is_file():
            return
        env = {key: os.environ[key] for key in ("HOME", "PATH", "LANG", "TMPDIR") if key in os.environ}
        env.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", QWEN_TRANSCRIBE_HOME=str(home))
        try:
            with tempfile.TemporaryDirectory() as tmp:
                source = Path(tmp) / ("input" + suffix)
                source.write_bytes(audio)
                output = subprocess.run(
                    [python, "-B", "-m", "gongtu.speech_worker", source, tmp, engine, "--auxiliary-only"],
                    env=env, cwd=ROOT, check=True, timeout=100, capture_output=True,
                )
                evidence = json.loads(output.stdout)
                if not evidence.get("text") or not evidence.get("revision"):
                    return
            draft, terms = normalize_terms(result["model_transcript"])
            text, edits, suggestions = correct_identifiers(draft, result.get("retry_transcript", ""), evidence["text"])
            result.update(transcript=text, term_corrections=terms+edits, identifier_suggestions=suggestions,
                          auxiliary_error=False, auxiliary_model="whisper-turbo", auxiliary_revision=evidence["revision"],
                          auxiliary_transcript=evidence["text"])
        except (subprocess.SubprocessError, OSError, ValueError, KeyError):
            return

    def synthesize(self, text):
        result = self._infer("tts", text=text)
        try:
            wav = base64.b64decode(result["audio"], validate=True)
        except (KeyError, TypeError, ValueError):
            wav = b""
        if len(wav) <= 44 or wav[:4] != b"RIFF" or wav[8:12] != b"WAVE":
            raise RuntimeFailure(502, "语音合成结果无效")
        return wav
