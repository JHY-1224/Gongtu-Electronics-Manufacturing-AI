"""Run the pinned text, vision and ASR runtimes through a single local inference slot."""

import json
import logging
import os
import signal
import subprocess
import sys
import tempfile
from pathlib import Path
from threading import Lock
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = Path(os.getenv("GONGTU_RUNTIME_DIR", ROOT / ".runtime")).expanduser().resolve()
LOGGER = logging.getLogger(__name__)


class RuntimeFailure(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


class LocalRuntime:
    def __init__(self):
        self.pins = json.loads((ROOT / "platform/model-pins.json").read_text())
        self.weights = Path(os.getenv("GONGTU_MODEL_ROOT", ROOT / ".runtime/models")).expanduser().resolve()
        self.asr_home = Path(os.getenv(
            "GONGTU_ASR_HOME", Path.home() / "Documents/Codex/Tools/qwen-transcribe"
        )).expanduser().resolve()
        self.asr_script = Path(os.getenv(
            "GONGTU_ASR_SCRIPT", Path.home() / ".codex/skills/qwen-transcribe/scripts/transcribe.py"
        )).expanduser().resolve()
        self.temp_dir = RUNTIME / "tmp"
        self.temp_dir.mkdir(parents=True, exist_ok=True)
        self.slot = Lock()
        self.speech_slot = Lock()
        self._admission = Lock()
        self._foreground_waiter = Lock()
        self._background_running = False

    def _available(self, name):
        folder = self.weights / name
        return all(
            (path := folder / f["name"]).is_file() and path.stat().st_size == f["bytes"]
            for f in self.pins[name]["files"]
        )

    def _asr(self):
        if not self.asr_script.is_file() or not (self.asr_home / "venv/bin/python").is_file():
            return None
        try:
            model = json.loads((self.asr_home / "models.json").read_text())["qwen-asr"]
            if all(
                (path := Path(model["path"]) / f["name"]).is_file()
                and path.stat().st_size == f["bytes"] for f in model["files"]
            ):
                return model
        except (OSError, ValueError, KeyError, TypeError):
            return None
        return None

    def status(self):
        asr = self._asr()
        info = {
            mode: {"id": pin["repo"], "revision": pin["revision"], "available": self._available(mode)}
            for mode, pin in self.pins.items()
        }
        info["speech"] = {
            "id": asr["repo"] if asr else "Qwen3-ASR-1.7B 8-bit",
            "revision": asr["revision"] if asr else None,
            "available": asr is not None,
        }
        return {"models": info, "busy": self.slot.locked(), "speech_busy": self.speech_slot.locked(),
                "execution": "local", "adapter": None}

    def _enter_model(self, background, interactive):
        with self._admission:
            if not self._foreground_waiter.locked() and self.slot.acquire(blocking=False):
                self._background_running = background
                return
            wait = interactive and self._background_running and self._foreground_waiter.acquire(blocking=False)
        if wait:
            try:
                if self.slot.acquire(timeout=30):
                    return
            finally:
                self._foreground_waiter.release()
        raise RuntimeFailure(429, "本机模型正在处理另一条请求，请稍后重试")

    def _execute(self, args, payload, additions=None, *, speech=False, background=False, interactive=False):
        slot = self.speech_slot if speech else self.slot
        if speech:
            if not slot.acquire(blocking=False):
                raise RuntimeFailure(429, "本机模型正在处理另一条请求，请稍后重试")
        else:
            self._enter_model(background, interactive)
        env = {
            **os.environ, "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1",
            "HF_HUB_DISABLE_TELEMETRY": "1", "PYTHONDONTWRITEBYTECODE": "1",
            "TOKENIZERS_PARALLELISM": "false",
            **(additions or {}),
        }
        start = perf_counter()
        try:
            with subprocess.Popen(
                args, cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
                env=env, start_new_session=True,
            ) as worker:
                try:
                    stdout, stderr = worker.communicate(
                        input=json.dumps(payload, ensure_ascii=False), timeout=180
                    )
                except subprocess.TimeoutExpired as exc:
                    try:
                        os.killpg(worker.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    worker.communicate()
                    raise RuntimeFailure(504, "本机推理超时，请缩短输入后重试") from exc
            if worker.returncode:
                LOGGER.warning("Local inference failed (%s): %s", worker.returncode, stderr[-1500:])
                raise RuntimeFailure(503, "本机模型执行失败，请检查权重、依赖或 Metal 访问状态")
            try:
                result = json.loads(stdout)
            except ValueError as exc:
                raise RuntimeFailure(502, "模型响应格式异常") from exc
            return {**result, "elapsed_ms": round((perf_counter() - start) * 1000)}
        except OSError as exc:
            raise RuntimeFailure(503, "无法启动本机模型进程") from exc
        finally:
            if speech:
                slot.release()
            else:
                with self._admission:
                    self._background_running = False
                    slot.release()

    def ask(self, system, prompt, frame, *, background=False, interactive=False):
        mode = "vision" if frame else "text"
        if not self._available(mode):
            raise RuntimeFailure(503, f"{'视觉' if frame else '文本'}基座文件尚未准备完成")
        identity = self.pins[mode]
        with tempfile.TemporaryDirectory(dir=self.temp_dir) as temp:
            job = {"system": system, "prompt": prompt}
            if frame:
                photo = Path(temp) / "image.png"
                photo.write_bytes(frame)
                job["image"] = str(photo)
            result = self._execute(
                [sys.executable, "-B", "-m", "gongtu.model_worker", mode, str(self.weights / mode)], job,
                background=background, interactive=interactive,
            )
        if not result.get("answer"):
            raise RuntimeFailure(502, "模型未返回可显示的答复")
        return {**result, "model": identity["repo"], "revision": identity["revision"], "mode": mode}

    def ask_background(self, system, prompt, frame):
        return self.ask(system, prompt, frame, background=True)

    def transcribe(self, audio, suffix):
        model = self._asr()
        if not model:
            raise RuntimeFailure(503, "本机 Qwen3-ASR 运行环境或模型文件不可用")
        with tempfile.TemporaryDirectory(dir=self.temp_dir) as temp:
            source = Path(temp) / ("upload" + suffix)
            source.write_bytes(audio)
            result = self._execute(
                [str(self.asr_home / "venv/bin/python"), "-B", "-m", "gongtu.speech_worker",
                 str(source), temp, str(self.asr_script)],
                {}, {"QWEN_TRANSCRIBE_HOME": str(self.asr_home)}, speech=True,
            )
        if result.get("invalid_audio"):
            raise RuntimeFailure(422, "音频无效、无法解码，或超过 60 秒")
        if not result.get("transcript"):
            raise RuntimeFailure(422, "未识别到可用语音，请回听后重试")
        return {**result, "model": model["repo"], "revision": model["revision"]}
