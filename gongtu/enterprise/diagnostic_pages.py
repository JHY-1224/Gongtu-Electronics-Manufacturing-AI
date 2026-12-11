"""Resume diagnosis queries at the last committed page under the existing task lease."""

import json
import time

from fastapi import HTTPException

from ..runtime import RuntimeFailure
from ..workflow import Conflict
from .security import utcnow

PAGE_SIZE = 25


class DiagnosticPages:
    def __init__(self, store, job):
        self.store, self.job = store, job
        self.item = job["id"]
        with store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self.check_lease(db)
            db.execute("INSERT OR IGNORE INTO diagnostic_query_runs VALUES(?,?)",
                       (self.item, db.execute("SELECT coalesce(max(rowid),0) FROM source_records").fetchone()[0]))
            self.snapshot = db.execute("SELECT snapshot FROM diagnostic_query_runs WHERE item_id=?",
                                       (self.item,)).fetchone()[0]

    def check_lease(self, db):
        if not db.execute(
            "SELECT 1 FROM work_items WHERE id=? AND state='running' AND lease_token=? AND lease_until>?",
            (self.item, self.job["lease_token"], time.time()),
        ).fetchone():
            raise Conflict("诊断任务已失去执行租约")

    def pages(self, load):
        page = 1
        while True:
            result = self.page(page, load)
            yield result
            if not result["has_more"]:
                return
            page += 1

    def page(self, page, load):
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self.check_lease(db)
            saved = db.execute("SELECT state,payload FROM diagnostic_query_pages WHERE item_id=? AND page=?",
                               (self.item, page)).fetchone()
            if saved and saved["state"] == "succeeded":
                return json.loads(saved["payload"])
            db.execute(
                "INSERT INTO diagnostic_query_pages VALUES(?,?,'running',1,NULL,NULL,NULL,?) "
                "ON CONFLICT(item_id,page) DO UPDATE SET state='running',attempts=attempts+1,updated_at=excluded.updated_at",
                (self.item, page, utcnow()),
            )
        try:
            result = load(page, self.snapshot)
        except Exception as error:
            with self.store.connect() as db:
                db.execute("BEGIN IMMEDIATE")
                self.check_lease(db)
                detail = error.detail if isinstance(error, HTTPException) else (
                    str(error) if isinstance(error, (RuntimeFailure, Conflict)) else "分批查询失败")
                db.execute(
                    "UPDATE diagnostic_query_pages SET state='failed',error=?,updated_at=? WHERE item_id=? AND page=?",
                    (str(detail)[:500], utcnow(), self.item, page),
                )
            raise
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self.check_lease(db)
            db.execute(
                "UPDATE diagnostic_query_pages SET state='succeeded',coverage=?,payload=?,updated_at=? WHERE item_id=? AND page=?",
                (json.dumps(result["coverage"], ensure_ascii=False), json.dumps(result, ensure_ascii=False), utcnow(), self.item, page),
            )
        return result


def read_pages(db, item_id):
    return [
        dict(row) | {"coverage": json.loads(row["coverage"]) if row["coverage"] else []}
        for row in db.execute(
            "SELECT page,state,attempts,coverage,error,updated_at FROM diagnostic_query_pages WHERE item_id=? ORDER BY page",
            (item_id,),
        )
    ]
