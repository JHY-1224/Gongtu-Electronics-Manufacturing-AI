"""Enterprise HTTP routes mounted alongside the existing assistant and ledger."""

import json
import csv
import zipfile
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, File, Form, HTTPException, Query, Request, Response, UploadFile
from pydantic import Field, ValidationError
from starlette.concurrency import run_in_threadpool

from ..axi import AXIImageIdentity
from ..contracts import Contract, Identity, Remark
from ..runtime import RuntimeFailure
from .decision_api import attach_decision
from .diagnostics import DiagnosticInput, DiagnosticReview
from .files import FORMATS, FileIssue, extract_document, table_rows
from .equipment import Operations
from .integrations import attach_integrations
from .knowledge import SPACES, Decision, KnowledgeInput, Space
from .knowledge_center import attach_center
from .learning import attach_learning
from .operations_api import attach_operations
from .quality import QualityMap, defect_trend, ingest, normalize_rows, trend
from .security import COOKIE, REVIEW, SESSION_SECONDS, WRITE, SignIn, audit
from .source_api import attach_sources
from .speech import attach_speech


def parse_contract(model, data):
    try:
        return model.model_validate_json(data)
    except ValidationError as error:
        errors = [f"{'.'.join(map(str, e['loc']))} {e['msg']}".strip() for e in error.errors()]
        raise HTTPException(422, {"errors": errors}) from error


def filename_of(file):
    return (file.filename or "").replace(chr(92), "/").rsplit("/", 1)[-1][:200]


class VisualItem(Contract):
    inspection_id: Identity
    identity: AXIImageIdentity


class VisualBatch(Contract):
    title: Identity
    request_key: Identity
    items: list[VisualItem] = Field(min_length=1, max_length=250)


class RevokeSessions(Contract):
    note: Remark


def attach(app, store, runtime, access, knowledge, queue, diagnostics, speech_archive, read_upload, require_login, sources, scenarios,
           documents, industrial_images, decision):
    api = APIRouter(prefix="/api/platform")
    attach_center(api, access, knowledge, queue, documents, industrial_images, sources, read_upload, parse_contract, filename_of)
    attach_decision(api, access, decision)

    @api.get("/session")
    def session(request: Request):
        return {"actor": access.current(request), "protected_workspace": require_login}

    @api.post("/session")
    async def login(request: Request, response: Response):
        if int(request.headers["content-length"]) > 4096:
            raise HTTPException(413, "登录请求过长")
        try:
            credentials = SignIn.model_validate(await request.json())
        except (ValueError, TypeError) as error:
            raise HTTPException(422, "用户名或口令格式无效") from error
        token = await run_in_threadpool(access.login, credentials)
        response.set_cookie(COOKIE, token, max_age=SESSION_SECONDS, httponly=True,
                            secure=request.url.scheme == "https", samesite="strict")
        return {"authenticated": True}

    @api.post("/session/logout")
    def logout(request: Request, response: Response):
        access.logout(request)
        response.delete_cookie(COOKIE, httponly=True, samesite="strict")
        return {"authenticated": False}

    @api.get("/audit")
    def audit_log(request: Request, before: int | None = None):
        access.require(request, ("admin",))
        with store.connect() as db:
            rows = db.execute(
                "SELECT * FROM enterprise_audit WHERE (? IS NULL OR sequence<?) ORDER BY sequence DESC LIMIT 100",
                (before, before),
            )
            return {"records": [dict(row) | {"detail": json.loads(row["detail"])} for row in rows]}

    @api.get("/staff")
    def staff_list(request: Request):
        access.require(request, ("admin",))
        with store.connect() as db:
            return {"staff": [dict(row) for row in db.execute(
                "SELECT username,display_name,role,created_at FROM staff ORDER BY username LIMIT 250"
            )]}

    @api.post("/staff/{username}/revoke-sessions")
    def revoke_staff_sessions(request: Request, username: str, body: RevokeSessions):
        actor = access.require(request, ("admin",))
        with store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM staff WHERE username=?", (username,)).fetchone():
                raise KeyError(username)
            count = db.execute("DELETE FROM staff_sessions WHERE username=?", (username,)).rowcount
            audit(db, actor["username"], "staff.sessions_revoked", username, {"count": count, "note": body.note})
            return {"revoked": count}

    @api.get("/knowledge")
    def catalog(request: Request, space: Space | None = None):
        actor = access.require(request)
        return {"spaces": SPACES, "documents": knowledge.list(actor, space)}

    @api.post("/knowledge", status_code=201)
    def upload_knowledge(
        request: Request, response: Response,
        metadata: Annotated[str, Form(max_length=5000)], file: Annotated[UploadFile, File()],
    ):
        actor = access.require(request, WRITE)
        item = parse_contract(KnowledgeInput, metadata)
        if item.kind in {"experience", "visual_case", "alarm_card"}:
            raise HTTPException(422, "该条目须从受审核的原业务证据生成")
        filename = filename_of(file)
        suffix = Path(filename).suffix.lower()
        if suffix not in FORMATS:
            raise HTTPException(422, "支持 PDF、DOCX、XLSX、CSV、TXT、Markdown、JSON、静态图片和短音频")
        raw = read_upload(file, 8 * 1024**2)
        try:
            parts, processing = extract_document(raw, suffix, runtime)
        except RuntimeFailure as error:
            parts, processing = [], {"status": "failed", "message": str(error)}
        except FileIssue as error:
            parts, processing = [], {"status": "failed", "message": str(error)}
        except Exception:
            parts, processing = [], {"status": "failed", "message": "解析失败，请检查文件格式或提交可审稿"}
        ident, version, created = knowledge.upload(actor, item, filename, raw, parts, processing)
        if not created:
            response.status_code = 200
        return knowledge.details(actor, ident, version)

    @api.get("/knowledge/{ident}")
    def document(request: Request, ident: str):
        return knowledge.details(access.require(request), ident)

    @api.get("/knowledge/{ident}/versions/{version}")
    def version_document(request: Request, ident: str, version: int):
        return knowledge.details(access.require(request), ident, version)

    @api.get("/knowledge/{ident}/versions/{version}/original")
    def original(request: Request, ident: str, version: int):
        raw = knowledge.original(access.require(request), ident, version)
        return Response(raw, media_type="application/octet-stream",
                        headers={"Content-Disposition": f'attachment; filename="knowledge-{ident}-{version}"'})

    @api.post("/knowledge/{ident}/versions/{version}/decision")
    def decide(request: Request, ident: str, version: int, body: Decision):
        actor = access.require(request, REVIEW)
        knowledge.decide(actor, ident, version, body)
        return knowledge.details(actor, ident, version)

    @api.post("/quality/imports", status_code=201)
    def quality_import(
        request: Request, response: Response, mapping: Annotated[str, Form(max_length=9000)],
        file: Annotated[UploadFile, File()],
    ):
        actor = access.require(request, WRITE)
        config = parse_contract(QualityMap, mapping)
        raw = read_upload(file, 2 * 1024**2)
        name = filename_of(file)
        try:
            entries = normalize_rows(table_rows(raw, Path(name).suffix.lower()), config)
        except FileIssue as error:
            raise HTTPException(422, str(error)) from error
        except (ValueError, OSError, csv.Error, zipfile.BadZipFile) as error:
            raise HTTPException(422, "表格或 JSON 文件无法解析") from error
        receipt = ingest(store, actor, config, raw, name, entries)
        if receipt["replayed"]:
            response.status_code = 200
        return receipt

    @api.get("/quality/imports/{sha256}")
    def imported_original(request: Request, sha256: str):
        access.require(request)
        with store.connect() as db:
            row = db.execute("SELECT original,sha256 FROM quality_imports WHERE sha256=?", (sha256,)).fetchone()
            if not row:
                raise KeyError(sha256)
            return Response(row["original"], media_type="application/octet-stream",
                            headers={"Content-Disposition": f'attachment; filename="export-{row["sha256"]}"'})

    @api.get("/quality/trend")
    def quality_trend(request: Request, days: Annotated[int, Query(ge=1, le=90)] = 14):
        access.require(request)
        return {"days": days, "time_basis": "created_at_utc", "daily": trend(store, days),
                "defect_boxes": defect_trend(store, days)}

    @api.post("/visual-batches", status_code=202)
    def visual_batch(request: Request, response: Response, body: VisualBatch):
        actor = access.require(request, WRITE)
        unique = {item.inspection_id: item for item in body.items}
        if len(unique) != len(body.items):
            raise HTTPException(422, "一个批次内同一原图只能提交一次")
        ident, created = queue.enqueue(actor, "axi", body.title, body.request_key,
                                      [item.model_dump(mode="json") for item in body.items])
        if not created:
            response.status_code = 200
        return queue.get(actor, ident)

    @api.get("/tasks")
    def tasks(request: Request, kind: Literal["axi", "diagnostic", "knowledge_document", "knowledge_image"] | None = None):
        return {"batches": queue.list(access.require(request), kind)}

    @api.post("/diagnostics", status_code=202)
    def enqueue_diagnostic(request: Request, response: Response, body: DiagnosticInput):
        actor = access.require(request, WRITE)
        task = body.model_dump(mode="json")
        diagnostics.alarm_context(task)
        ident, created = queue.enqueue(actor, "diagnostic", body.question[:100], body.request_key,
                                      [task])
        if not created:
            response.status_code = 200
        return queue.get(actor, ident)

    @api.post("/diagnostics/{ident}/reviews", status_code=201)
    def diagnostic_review(request: Request, ident: str, body: DiagnosticReview):
        actor = access.require(request, REVIEW)
        diagnostics.review(queue, actor, ident, body)
        return queue.get(actor, ident)

    @api.get("/tasks/{ident}")
    def task_batch(request: Request, ident: str):
        return queue.get(access.require(request), ident)

    @api.post("/tasks/{ident}/retry", status_code=202)
    def retry_task(request: Request, ident: str):
        actor = access.require(request, WRITE)
        return {"requeued": queue.retry(actor, ident), "batch": queue.get(actor, ident)}

    attach_operations(api, store, access, Operations(store), read_upload)
    attach_learning(api, store, access, knowledge, scenarios.traces)
    attach_sources(api, access, sources, queue, scenarios)
    attach_integrations(api, store, access)
    attach_speech(api, access, speech_archive, runtime)
    app.include_router(api)
