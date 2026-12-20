"""Private, single-GPU inference gateway. Bind only to the loopback interface."""
import atexit
import hmac
import json
import os
import select
import subprocess
import sys
import threading
from pathlib import Path
from time import monotonic

from fastapi import FastAPI, HTTPException, Request

from scripts.verify_sealed_models import verify

ROLES = ("text", "vision", "speech", "tts")
ROOT = Path(__file__).resolve().parents[1]
WORKERS = {}
ERRORS = set()
SLOT = threading.Lock()
API = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)


def stop(role):
    child = WORKERS.pop(role, None)
    if child:
        try:
            child.stdin.close()
        except BrokenPipeError:
            pass
        try:
            child.wait(timeout=6)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()
        child.stdout.close()


@atexit.register
def shutdown():
    for role in list(WORKERS):
        stop(role)


def start(role):
    # Keep text resident. Do not load both the vision stack and audio stacks on a single GPU.
    if role == "vision":
        stop("tts")
        stop("speech")
    if role in ("speech", "tts"):
        stop("vision")
    if role in WORKERS and WORKERS[role].poll() is not None:
        stop(role)
    if role not in WORKERS:
        env = {k: os.environ[k] for k in (
            "PATH", "HOME", "LD_LIBRARY_PATH", "CUDA_VISIBLE_DEVICES", "LANG", "TMPDIR"
        ) if k in os.environ}
        env.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", TOKENIZERS_PARALLELISM="false",
                   PYTHONUNBUFFERED="1", HF_HUB_DISABLE_TELEMETRY="1")
        WORKERS[role] = subprocess.Popen(
            [API.state.executables[role], "-B", "-m", "scripts.sealed_worker", role, API.state.bundle],
            cwd=ROOT, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        )
    return WORKERS[role]


def authorize(request):
    if not hmac.compare_digest(request.headers.get("authorization", "").encode(), API.state.authorization):
        raise HTTPException(401)


@API.get("/status")
def status(request: Request):
    authorize(request)
    return {"release": API.state.release, "busy": SLOT.locked(),
            "errors": sorted(ERRORS.copy()), "resident": [r for r, p in WORKERS.copy().items() if p.poll() is None]}


@API.post("/infer/{role}")
def infer(role: str, job: dict, request: Request):
    authorize(request)
    if role not in ROLES:
        raise HTTPException(404)
    if not SLOT.acquire(blocking=False):
        raise HTTPException(429)
    started = monotonic()
    try:
        worker = start(role)
        worker.stdin.write(json.dumps(job).encode() + b"\n")
        worker.stdin.flush()
        if not select.select([worker.stdout], [], [], 240)[0]:
            raise TimeoutError
        response = json.loads(worker.stdout.readline())
        if response.get("invalid"):
            raise HTTPException(422)
        if "result" not in response:
            raise ValueError
        ERRORS.discard(role)
        return {"release": API.state.release, "elapsed_ms": round((monotonic()-started)*1000), **response["result"]}
    except (OSError, ValueError, subprocess.SubprocessError):
        ERRORS.add(role)
        stop(role)
        raise HTTPException(503) from None
    finally:
        SLOT.release()


if __name__ == "__main__":
    import uvicorn

    os.umask(0o077)
    secret = Path(os.environ["GONGTU_INFERENCE_TOKEN_FILE"]).read_text().strip()
    if len(secret) < 32 or not secret.isascii():
        raise ValueError("缺少内部通信凭据")
    API.state.authorization = b"Bearer " + secret.encode()
    API.state.bundle = Path(os.environ["GONGTU_BUNDLE"]).resolve()
    API.state.executables = {r: Path(os.environ["GONGTU_" + r.upper() + "_PYTHON"]).absolute() for r in ROLES}
    if not all(os.access(p, os.X_OK) for p in API.state.executables.values()):
        raise ValueError("推理环境不完整")
    API.state.release = verify(API.state.bundle)
    print("Verified", API.state.release, flush=True)
    uvicorn.run(API, host="127.0.0.1", port=int(os.getenv("GONGTU_GATEWAY_PORT", "59389")), access_log=False, limit_concurrency=12)
