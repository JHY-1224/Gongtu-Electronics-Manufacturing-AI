"""Document extraction and image recognition handlers for the persistent work queue."""

import json
from pathlib import Path

from fastapi import HTTPException

from ..runtime import RuntimeFailure
from .files import FileIssue, extract_document
from .queue import encoded
from .security import audit


class DocumentIngest:
    def __init__(self, knowledge, queue, runtime):
        self.knowledge, self.queue, self.runtime = knowledge, queue, runtime
        self.store = queue.store

    def submit(self, actor, metadata, filename, raw):
        if metadata.kind not in {"document", "inspection_report", "maintenance_order"}:
            raise HTTPException(422, "请使用经过来源验证的知识候选入口")
        if not all((metadata.source_version, metadata.published_date, metadata.acquired_date, metadata.license)):
            raise HTTPException(422, "需填写来源版本、发布日期、获取日期和许可证")
        if metadata.published_date > metadata.acquired_date:
            raise HTTPException(422, "获取日期须晚于或等于资料发布日期")
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            ident, version, created = self.knowledge.upload(
                actor, metadata, filename, raw, [], {"status": "queued"}, connection=db,
            )
            if created:
                job, _ = self.queue.enqueue_in(db, actor["username"], "knowledge_document", metadata.title,
                                               f"{ident}-{version}", [{"document_id": ident, "version": version}])
                db.execute("INSERT INTO knowledge_parse_jobs VALUES(?,?,?)", (ident, version, job))
        return self.knowledge.details(actor, ident, version), created

    def run(self, job):
        ident, version = job["body"]["document_id"], job["body"]["version"]
        with self.store.connect() as db:
            row = db.execute(
                "SELECT d.title,v.filename,v.sha256,v.state,o.original FROM knowledge_versions v "
                "JOIN knowledge_documents d ON d.id=v.document_id JOIN knowledge_originals o ON o.sha256=v.sha256 "
                "WHERE v.document_id=? AND v.version=?", (ident, version),
            ).fetchone()
        if not row or row["state"] != "draft":
            raise HTTPException(409, "当前文档版本不能继续解析")
        try:
            segments, processing = extract_document(row["original"], Path(row["filename"]).suffix.lower(), self.runtime,
                                                   background=True)
        except RuntimeFailure:
            raise
        except (ValueError, OSError, LookupError) as error:
            message = str(error) if isinstance(error, FileIssue) else "文档格式或编码无效"
            raise HTTPException(422, message) from error

        def commit(db):
            saved = self.knowledge._version(db, ident, version)
            if saved["state"] != "draft" or json.loads(saved["processing"])["status"] != "queued":
                raise HTTPException(409, "当前文档版本不能提交解析结果")
            self.knowledge.add_chunks(db, ident, version, row["title"], segments)
            db.execute("UPDATE knowledge_versions SET processing=? WHERE document_id=? AND version=?",
                       (encoded(processing), ident, version))
            audit(db, job["owner"], "knowledge.parsed", ident, {"version": version, "method": processing["method"]})
            return processing | {"document_id": ident, "version": version, "sha256": row["sha256"]}
        return commit
