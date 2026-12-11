"""Exercise existing HTTP contracts in an isolated in-process workbench."""

import argparse
import io
import json
import os
import tempfile
import wave
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image


def empty_wav():
    output = io.BytesIO()
    with wave.open(output, "wb") as stream:
        stream.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        stream.writeframes(b"\0" * 3200)
    return output.getvalue()


def main(with_tts=False):
    with tempfile.TemporaryDirectory(prefix="gongtu-080-routes-") as folder:
        os.environ.update(GONGTU_RUNTIME_DIR=folder, GONGTU_WORKER="0", GONGTU_REQUIRE_LOGIN="1",
                          GONGTU_MODEL_ROOT=str(Path(folder) / "empty-models"),
                          GONGTU_ASR_HOME=str(Path(folder) / "empty-asr"))
        from gongtu.app import create_app
        from gongtu.enterprise.security import Access
        from gongtu.runtime import LocalRuntime
        from gongtu.store import Store

        class RecordingRuntime(LocalRuntime):
            def __init__(self):
                super().__init__()
                self.calls = []
                self.inject_status = True

            def _available(self, role):
                return self.inject_status

            def _asr(self):
                return ({"repo": "demo-asr", "revision": "fixture", "path": "/internal"}
                        if self.inject_status else None)

            def _execute(self, args, payload, additions=None, *, speech=False, background=False, interactive=False):
                if speech:
                    self.calls.append("asr")
                    assert args[3] == "gongtu.speech_worker"
                    assert Path(args[4]).is_relative_to(self.temp_dir)
                    return {"transcript": "现场确认后提交", "elapsed_ms": 0.0}
                role = args[4]
                self.calls.append(role)
                assert "secret" not in payload and "server_path" not in payload
                if role == "vision":
                    assert Path(payload["image"]).is_relative_to(self.temp_dir)
                else:
                    assert "image" not in payload
                return {"answer": "仅用于固定路由验收", "elapsed_ms": 0.0}

        runtime = RecordingRuntime()
        store = Store(Path(folder) / "isolated.sqlite3")
        app = create_app(runtime=runtime, store=store)
        base = "http://127.0.0.1"
        with TestClient(app, base_url=base) as session:
            ask = "/api/assistant/ask"
            asr = "/api/assistant/transcribe"
            assert session.post(ask, data={"question": "test"}).status_code == 401
            Access(store).create_user("readiness-op", "Local check", "operator", "Isolated-test-080-Long")
            session.post("/api/platform/session",
                         json={"username": "readiness-op", "password": "Isolated-test-080-Long"}).raise_for_status()
            text = session.post(ask, data={"question": "SPI 证据", "server_path": "/nonexistent/sentinel",
                                           "secret": "unused-fixture"}).raise_for_status().json()
            assert text["mode"] == "text" and runtime.calls == ["text"]
            png = io.BytesIO()
            Image.new("RGB", (48, 48), (24, 92, 75)).save(png, format="PNG")
            picture = {"image": ("fixture.png", png.getvalue(), "image/png")}
            visual = session.post(ask, data={"question": "图片", "server_path": "/nonexistent/sentinel"},
                                  files=picture).raise_for_status().json()
            assert visual["mode"] == "vision" and runtime.calls == ["text", "vision", "text"]
            assert [stage["stage"] for stage in visual["model_stages"]] == ["vision", "text"]
            audio = {"audio": ("fixture.wav", empty_wav(), "audio/wav")}
            speech = session.post(asr, files=audio).raise_for_status().json()
            assert not speech["human_verified"] and runtime.calls[-1] == "asr"
            session.post(ask, data={"input_source": "speech", "question": speech["transcript"],
                                    "speech_record_id": speech["speech_record_id"]}).raise_for_status()
            assert runtime.calls == ["text", "vision", "text", "asr", "text"]
            health = session.get("/api/status").raise_for_status().json()
            assert set(health["models"]) == {"text", "vision", "speech"}
            tts_cap = session.get("/api/platform/speech/capabilities").raise_for_status().json()
            spec = session.get("/openapi.json").raise_for_status().json()
            assert "/api/platform/tts" in spec["paths"]
            tts_receipt = {"separate_route": True, "capabilities": tts_cap}
            if with_tts:
                answer = session.post("/api/platform/tts", json={"text": "工艺核验。"}).raise_for_status()
                assert answer.headers["content-type"] == "audio/wav"
                with wave.open(io.BytesIO(answer.content), "rb") as voice:
                    tts_receipt.update(wav_frames=voice.getnframes(), sample_rate=voice.getframerate())
                    assert voice.getnframes() > 0
            runtime.inject_status = False
            failures = [session.post(ask, data={"question": "文本"}),
                        session.post(ask, data={"question": "视觉"}, files=picture), session.post(asr, files=audio)]
            assert [item.status_code for item in failures] == [503, 503, 503]
            assert runtime.calls == ["text", "vision", "text", "asr", "text"]
            return {
                "model_calls": runtime.calls, "tts": tts_receipt,
                "errors_503": [item.json()["detail"] for item in failures],
                "route_checks_passed": ["anonymous_rejected", "text_route", "vision_route", "ASR_then_confirmed_text",
                                       "internal_paths_server_owned", "independent_model_health", "TTS_route",
                                       "three_explicit_errors_with_no_fallback"],
                "vision_then_text_chain": True, "backend": "instrumented local runtime, no generation",
                "app_contract_version": spec["info"]["version"],
            }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--with-tts", action="store_true", help="also verify the Mac system WAV")
    print(json.dumps(main(parser.parse_args().with_tts), ensure_ascii=False, indent=2))
