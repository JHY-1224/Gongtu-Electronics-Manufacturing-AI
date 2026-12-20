"""Authorized audio retention and on-device speech playback."""

import hashlib
import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated
from uuid import uuid4

from fastapi import HTTPException, Request, Response
from pydantic import StringConstraints

from ..contracts import Contract
from ..runtime import RuntimeFailure
from ..speech_reading import prepare_spoken_answer
from .security import REVIEW, audit, utcnow


class SpeechText(Contract):
    text: Annotated[str, StringConstraints(min_length=1, max_length=1600)]


class SpeechArchive:
    def __init__(self, store):
        self.store = store

    def save(self, owner, filename, raw, result):
        digest = hashlib.sha256(raw).hexdigest()
        ident = uuid4().hex
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT INTO speech_originals VALUES(?,?) ON CONFLICT DO NOTHING", (digest, raw))
            db.execute("INSERT INTO speech_records VALUES(?,?,?,?,?,?)",
                       (ident, owner, digest, filename, json.dumps(result, ensure_ascii=False), utcnow()))
            audit(db, owner, "speech.transcribed", ident, {"sha256": digest, "model": result.get("model")})
        return ident

    @staticmethod
    def _record(db, actor, ident):
        row = db.execute("SELECT * FROM speech_records WHERE id=?", (ident,)).fetchone()
        if not row or (row["owner"] != actor["username"] and actor["role"] not in REVIEW):
            raise KeyError(ident)
        return row

    def confirm(self, actor, ident, text):
        text = text.strip()
        if not text:
            raise HTTPException(422, "确认稿不能为空")
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = self._record(db, actor, ident)
            if row["owner"] != actor["username"]:
                raise HTTPException(403, "语音稿由其提交人确认")
            result = db.execute("INSERT INTO speech_confirmations VALUES(?,?,?,?) ON CONFLICT DO NOTHING",
                                (uuid4().hex, ident, text, utcnow()))
            if result.rowcount:
                audit(db, actor["username"], "speech.confirmed", ident)

    def details(self, actor, ident):
        with self.store.connect() as db:
            record = self._record(db, actor, ident)
            confirmed = [dict(row) for row in db.execute("SELECT text,created_at FROM speech_confirmations "
                                                         "WHERE record_id=? ORDER BY created_at", (ident,))]
            return dict(record) | {"body": json.loads(record["body"]), "confirmations": confirmed}

    def original(self, actor, ident):
        with self.store.connect() as db:
            record = self._record(db, actor, ident)
            return db.execute("SELECT original FROM speech_originals WHERE sha256=?", (record["sha256"],)).fetchone()[0]


def speak(text):
    if sys.platform != "darwin":
        raise RuntimeFailure(503, "当前环境未配置 TTS")
    try:
        with TemporaryDirectory(prefix="gongtu-tts-") as location:
            temp = Path(location)
            script, aiff, wave = temp / "text.txt", temp / "speech.aiff", temp / "speech.wav"
            script.write_text(text, encoding="utf-8")
            subprocess.run(["/usr/bin/say", "-v", "Tingting", "-f", str(script), "-o", str(aiff)],
                           check=True, capture_output=True, timeout=35)
            subprocess.run(["/usr/bin/afconvert", "-f", "WAVE", "-d", "LEI16", str(aiff), str(wave)],
                           check=True, capture_output=True, timeout=10)
            return wave.read_bytes()
    except (OSError, subprocess.SubprocessError) as error:
        raise RuntimeFailure(503, "本机中文 TTS 语音或转换组件不可用") from error


def attach_speech(api, access, archive, runtime=None):
    synthesize = getattr(runtime, "synthesize", None)

    @api.get("/speech/capabilities")
    def capabilities(request: Request):
        access.require(request)
        return {"short_recording": True, "confirmable_transcript": True,
                "os_tts": not synthesize and sys.platform == "darwin",
                "project_tts": bool(synthesize and runtime.status()["models"]["tts"]["available"]),
                "streaming_mode": "reserved"}

    @api.get("/speech/{ident}")
    def record(request: Request, ident: str):
        return archive.details(access.require(request), ident)

    @api.get("/speech/{ident}/original")
    def original(request: Request, ident: str):
        data = archive.original(access.require(request), ident)
        return Response(data, media_type="application/octet-stream",
                        headers={"Content-Disposition": f'attachment; filename="audio-{ident}"'})

    @api.post("/tts")
    def tts(request: Request, body: SpeechText):
        access.require(request)
        spoken = prepare_spoken_answer(body.text)
        if not spoken:
            raise HTTPException(422, "没有可播报的正文")
        if synthesize:
            return Response(synthesize(spoken), media_type="audio/wav",
                            headers={"X-Gongtu-Voice": "Qwen3-TTS-Serena-v8", "Cache-Control": "no-store"})
        return Response(speak(spoken), media_type="audio/wav")
