"""Durable batches and leased per-item work, with transactional results."""

import hashlib
import json
import logging
import time
from threading import Event, Thread
from uuid import uuid4

from fastapi import HTTPException

from ..axi import AXIImageIdentity, GROUNDING_PROMPT, GROUNDING_SYSTEM, InvalidBox, model_locations
from ..runtime import RuntimeFailure
from ..workflow import Conflict
from . import DIAGNOSTIC_LIMIT_HINT
from .diagnostic_pages import read_pages
from .security import REVIEW, audit, utcnow

LEASE_SECONDS = 240
MAX_ATTEMPTS = 3
LOG = logging.getLogger(__name__)
KNOWLEDGE_JOBS = ("knowledge_document", "knowledge_image")


def encoded(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True)


class Queue:
    def __init__(self, store):
        self.store = store

    def enqueue(self, actor, kind, title, request_key, items):
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            return self.enqueue_in(db, actor["username"], kind, title, request_key, items)

    def enqueue_in(self, db, owner, kind, title, request_key, items):
        fingerprint = hashlib.sha256(encoded({"title": title, "items": items}).encode("utf-8")).hexdigest()
        saved = db.execute("SELECT id,fingerprint FROM work_batches WHERE owner=? AND kind=? AND request_key=?",
                           (owner, kind, request_key)).fetchone()
        if saved:
            if saved["fingerprint"] != fingerprint:
                raise Conflict("请求号已绑定不同批次")
            return saved["id"], False
        if kind == "axi":
            for item in items:
                self.store._axi_identity(db, item["inspection_id"], AXIImageIdentity.model_validate(item["identity"]))
        batch_id = uuid4().hex
        db.execute("INSERT INTO work_batches VALUES(?,?,?,?,?,?,?)",
                   (batch_id, kind, title, owner, request_key, fingerprint, utcnow()))
        db.executemany(
            "INSERT INTO work_items VALUES(?,?,?,?,'queued',0,0,NULL,NULL,NULL,NULL,?)",
            ((uuid4().hex, batch_id, i, encoded(item), utcnow()) for i, item in enumerate(items, 1)),
        )
        audit(db, owner, "queue.enqueued", batch_id, {"kind": kind, "items": len(items)})
        return batch_id, True

    @staticmethod
    def _batch(db, actor, batch_id):
        batch = db.execute("SELECT * FROM work_batches WHERE id=?", (batch_id,)).fetchone()
        if not batch or (batch["owner"] != actor["username"] and actor["role"] not in REVIEW):
            raise KeyError(batch_id)
        return dict(batch)

    def list(self, actor, kind=None):
        with self.store.connect() as db:
            return [dict(row) for row in db.execute(
                "SELECT b.id,b.kind,b.title,b.owner,b.created_at,count(i.id) AS total,"
                "sum(i.state='succeeded') AS succeeded,sum(i.state='failed') AS failed,"
                "sum(i.state='running') AS running FROM work_batches b JOIN work_items i ON i.batch_id=b.id "
                "WHERE (b.owner=? OR ?) AND (? IS NULL OR b.kind=?) GROUP BY b.id ORDER BY b.created_at DESC LIMIT 100",
                (actor["username"], actor["role"] in REVIEW, kind, kind),
            )]

    def get(self, actor, batch_id):
        with self.store.connect() as db:
            db.execute("BEGIN")
            batch = self._batch(db, actor, batch_id)
            items = []
            for item in db.execute(
                "SELECT id,position,body,state,attempts,result,error,updated_at FROM work_items "
                "WHERE batch_id=? ORDER BY position", (batch_id,)
            ):
                value = dict(item)
                value["body"] = json.loads(value["body"])
                value["result"] = json.loads(value["result"]) if value["result"] else None
                if batch["kind"] in KNOWLEDGE_JOBS:
                    value["failures"] = [dict(row) for row in db.execute(
                        "SELECT attempt,message,created_at FROM knowledge_ingest_failures WHERE item_id=? ORDER BY sequence",
                        (value["id"],),
                    )]
                if batch["kind"] == "axi":
                    frame = db.execute(
                        "SELECT revision, json_extract(body,'$.decision') AS decision FROM reviews "
                        "WHERE inspection_id=? AND json_extract(body,'$.scope')='image' ORDER BY revision DESC LIMIT 1",
                        (value["body"]["inspection_id"],),
                    ).fetchone()
                    value["image_review"] = dict(frame) if frame else None
                if batch["kind"] == "axi" and value["result"]:
                    reviews = []
                    for ident in value["result"]["location_ids"]:
                        row = db.execute("SELECT revision,json_extract(body,'$.decision') AS decision FROM axi_reviews "
                                         "WHERE location_id=? ORDER BY revision DESC LIMIT 1", (ident,)).fetchone()
                        reviews.append({"location_id": ident, **(dict(row) if row else {"decision": None})})
                    value["result"]["human_reviews"] = reviews
                items.append(value)
            batch["items"] = items
            if batch["kind"] == "diagnostic":
                if items[0]["body"].get("scenario") == "joint":
                    batch["report_revision"] = self.report_revision(db, batch_id)
                batch["query_batches"] = read_pages(db, items[0]["id"])
                history = [dict(row) for row in db.execute(
                    "SELECT revision,decision,note,actor,created_at FROM diagnostic_reviews "
                    "WHERE batch_id=? ORDER BY revision", (batch_id,)
                )]
                batch["review_history"] = history
                if result := items[0]["result"]:
                    if (result.get("model_run") or {}).get("finish_reason") == "length":
                        result["possible_causes"] = []
                        if DIAGNOSTIC_LIMIT_HINT not in result["missing_information"]:
                            result["missing_information"].append(DIAGNOSTIC_LIMIT_HINT)
                    if history:
                        result["human_review_status"] = history[-1]["decision"]
            return batch

    @staticmethod
    def report_revision(db, batch_id):
        row = db.execute("SELECT * FROM diagnostic_report_revisions WHERE run_id=?", (batch_id,)).fetchone()
        root = row["root_run_id"] if row else batch_id
        children = [dict(item) for item in db.execute(
            "SELECT run_id,parent_run_id,version,actor,created_at FROM diagnostic_report_revisions "
            "WHERE root_run_id=? ORDER BY version", (root,),
        )]
        return {
            "run_id": batch_id, "root_run_id": root, "version": row["version"] if row else 1,
            "parent_run_id": row["parent_run_id"] if row else None, "evidence": json.loads(row["evidence"]) if row else [],
            "next_run_id": next((item["run_id"] for item in children if item["parent_run_id"] == batch_id), None),
            "history": [{"run_id": root, "version": 1}, *children],
        }

    def claim(self, clock=None):
        clock = time.time() if clock is None else clock
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "INSERT INTO knowledge_ingest_failures(item_id,attempt,message,created_at) "
                "SELECT i.id,i.attempts,'工作进程租约到期',? FROM work_items i JOIN work_batches b ON b.id=i.batch_id "
                "WHERE i.state='running' AND i.lease_until<=? AND b.kind IN ('knowledge_document','knowledge_image')",
                (utcnow(), clock),
            )
            db.execute(
                "UPDATE work_items SET state=CASE WHEN attempts>=? THEN 'failed' ELSE 'queued' END,"
                "error='工作进程租约到期',lease_token=NULL,lease_until=NULL,updated_at=? "
                "WHERE state='running' AND lease_until<=?", (MAX_ATTEMPTS, utcnow(), clock),
            )
            token = uuid4().hex
            row = db.execute(
                "UPDATE work_items SET state='running',attempts=attempts+1,lease_token=?,lease_until=?,updated_at=? "
                "WHERE id=(SELECT i.id FROM work_items i JOIN work_batches b ON b.id=i.batch_id "
                "WHERE i.state='queued' AND i.ready_at<=? "
                "ORDER BY b.kind IN ('knowledge_document','knowledge_image'),i.ready_at,b.created_at,i.position LIMIT 1) "
                "RETURNING *", (token, clock + LEASE_SECONDS, utcnow(), clock),
            ).fetchone()
            if not row:
                return None
            kind = db.execute("SELECT kind,owner FROM work_batches WHERE id=?", (row["batch_id"],)).fetchone()
            return dict(row) | dict(kind) | {"body": json.loads(row["body"])}

    def complete(self, job, persist):
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM work_items WHERE id=? AND lease_token=? AND state='running' AND lease_until>?",
                              (job["id"], job["lease_token"], time.time())).fetchone():
                return False
            result = persist(db)
            db.execute("UPDATE work_items SET state='succeeded',result=?,error=NULL,lease_token=NULL,"
                       "lease_until=NULL,updated_at=? WHERE id=?", (encoded(result), utcnow(), job["id"]))
            return True

    def fail(self, job, error, *, busy=False, terminal=False):
        attempt = job["attempts"]
        with self.store.connect() as db:
            updated = db.execute(
                "UPDATE work_items SET state=?,attempts=?,ready_at=?,error=?,lease_token=NULL,lease_until=NULL,updated_at=? "
                "WHERE id=? AND lease_token=?",
                ("queued" if not terminal and (busy or attempt < MAX_ATTEMPTS) else "failed", attempt - int(busy),
                 time.time() + (2 if busy else 2**attempt), error, utcnow(), job["id"], job["lease_token"]),
            )
            if updated.rowcount and not busy and job["kind"] in KNOWLEDGE_JOBS:
                db.execute("INSERT INTO knowledge_ingest_failures(item_id,attempt,message,created_at) VALUES(?,?,?,?)",
                           (job["id"], attempt, error, utcnow()))

    def retry(self, actor, batch_id):
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._batch(db, actor, batch_id)
            changed = db.execute("UPDATE work_items SET state='queued',attempts=0,ready_at=0,error=NULL,updated_at=? "
                                 "WHERE batch_id=? AND state='failed'", (utcnow(), batch_id)).rowcount
            if changed:
                audit(db, actor["username"], "queue.retry", batch_id, {"items": changed})
            return changed


class Worker:
    def __init__(self, queue, runtime, handlers=None):
        self.queue, self.runtime = queue, runtime
        self.handlers = {"axi": self.visual, **(handlers or {})}
        self.stop = Event()
        self.thread = Thread(target=self.run, name="gongtu-work-queue", daemon=True)

    def visual(self, job):
        item = job["body"]
        ident = item["inspection_id"]
        identity = AXIImageIdentity.model_validate(item["identity"])
        frame, meta = self.queue.store.axi_image(ident, identity)
        answer = self.runtime.ask(GROUNDING_SYSTEM, GROUNDING_PROMPT, frame)
        locations = model_locations(answer, meta["width"], meta["height"])

        def commit(db):
            ids, created = self.queue.store._add_axi_locations(db, ident, identity, locations)
            return {
                "image_sha256": identity.image_sha256, "inspection_id": ident, "location_ids": ids,
                "created": created, "model": answer["model"], "model_revision": answer["revision"],
                "elapsed_ms": answer["elapsed_ms"], "finish_reason": answer.get("finish_reason"),
            }
        return commit

    def run_one(self):
        job = self.queue.claim()
        if not job:
            return False
        try:
            self.queue.complete(job, self.handlers[job["kind"]](job))
        except RuntimeFailure as error:
            terminal = job["kind"] in ("diagnostic", *KNOWLEDGE_JOBS) and 400 <= error.status < 500 and error.status not in {408, 429}
            self.queue.fail(job, str(error), busy=error.status == 429, terminal=terminal)
        except HTTPException as error:
            terminal = job["kind"] in ("diagnostic", *KNOWLEDGE_JOBS) and 400 <= error.status_code < 500 and error.status_code not in {408, 429}
            self.queue.fail(job, str(error.detail), terminal=terminal)
        except (InvalidBox, Conflict) as error:
            self.queue.fail(job, str(error))
        except Exception:
            LOG.exception("Work item %s failed", job["id"])
            self.queue.fail(job, "执行失败，需核对运行日志")
        return True

    def run(self):
        while not self.stop.is_set():
            try:
                if self.run_one():
                    continue
            except Exception:
                LOG.exception("Work queue claim failed")
            self.stop.wait(0.7)
