"""Incremental import of source evidence into a separate namespace."""

import hashlib
import hmac
import json
import time
from uuid import uuid4

from fastapi import HTTPException
from pydantic import ValidationError

from ..mock.fixtures import DEMO
from ..runtime import RuntimeFailure
from ..workflow import Conflict
from .queue import encoded
from .security import audit, utcnow
from .source_adapters import EquipmentAdapter, InspectionAdapter, MESAdapter, RESOURCES, utc


class Sources:
    def __init__(self, store, configs, client_factory=None):
        self.store, self.configs, self.client_factory = store, configs, client_factory

    def adapter(self, source):
        config = self.configs.get(source)
        if config is None:
            raise HTTPException(503, "该演示上游尚未配置")
        cls = MESAdapter if source == "mes" else EquipmentAdapter
        extra = {"client_factory": self.client_factory} if self.client_factory else {}
        return cls(config, lambda *entry: self.log(source, *entry), **extra)

    def log(self, source, operation, status, attempt, elapsed, ok):
        with self.store.connect() as db:
            db.execute("INSERT INTO source_http_log (source,operation,status,attempt,elapsed_ms,ok,at) VALUES(?,?,?,?,?,?,?)",
                       (source, operation, status, attempt, elapsed, ok, utcnow()))

    def logs(self):
        with self.store.connect() as db:
            return [dict(row) for row in db.execute("SELECT * FROM source_http_log ORDER BY sequence DESC LIMIT 100")]

    def runs(self):
        with self.store.connect() as db:
            return [dict(row) | {"receipt": json.loads(row["receipt"])} for row in db.execute(
                "SELECT * FROM source_sync_runs ORDER BY started_at DESC LIMIT 100"
            )]

    def status(self):
        with self.store.connect() as db:
            state = []
            for source in RESOURCES:
                config = self.configs.get(source)
                checkpoint = db.execute("SELECT * FROM source_checkpoints WHERE source=?", (source,)).fetchone()
                call = db.execute("SELECT status,ok,at FROM source_http_log WHERE source=? ORDER BY sequence DESC LIMIT 1",
                                  (source,)).fetchone()
                count = db.execute("SELECT count(*) FROM source_records WHERE source=?", (source,)).fetchone()[0]
                failures = db.execute("SELECT count(*) FROM source_rejected WHERE source=?", (source,)).fetchone()[0]
                last_sync = db.execute(
                    "SELECT finished_at,json_extract(receipt,'$.state') AS state FROM source_sync_runs "
                    "WHERE source=? AND finished_at IS NOT NULL ORDER BY finished_at DESC LIMIT 1", (source,)
                ).fetchone()
                failed_runs = db.execute(
                    "SELECT count(*) FROM source_sync_runs WHERE source=? AND json_extract(receipt,'$.state')='failed'",
                    (source,)
                ).fetchone()[0]
                samples = {row["quality"]: row["total"] for row in db.execute(
                    "SELECT json_extract(body,'$.fields.quality_code') AS quality,count(*) AS total "
                    "FROM source_records WHERE source=? AND resource='measurements' GROUP BY quality", (source,))}
                state.append(dict(DEMO, source=source, url=config.url if config else None,
                                  state="not_configured" if not config else (
                                      ("online" if call["ok"] else "error") if call else "configured"),
                                  last_call=dict(call) if call else None, checkpoint=dict(checkpoint) if checkpoint else None,
                                  records=count, rejected=failures, failed_runs=failed_runs, sample_quality=samples,
                                  last_sync=dict(last_sync) if last_sync else None,
                                  can_replay=bool(config and config.replay_token),
                                  signed_webhooks=bool(config and config.webhook_secret)))
            return state

    def mapping(self, db, source):
        row = db.execute("SELECT version,aliases FROM source_mapping_versions WHERE source=? ORDER BY version DESC LIMIT 1",
                         (source,)).fetchone()
        return {"version": row["version"], "aliases": json.loads(row["aliases"])} if row else {"version": 0, "aliases": {}}

    def mappings(self):
        with self.store.connect() as db:
            return {source: self.mapping(db, source) for source in RESOURCES}

    def configure_mapping(self, actor, source, expected, aliases):
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            current = self.mapping(db, source)
            if expected != current["version"]:
                raise Conflict("映射版本已变化")
            if aliases == current["aliases"]:
                return current
            if db.execute("SELECT 1 FROM source_checkpoints WHERE source=?", (source,)).fetchone():
                raise Conflict("该源已有同步进度，请在新工作区验证映射变更")
            version = expected + 1
            db.execute("INSERT INTO source_mapping_versions VALUES(?,?,?,?,?)",
                       (source, version, encoded(aliases), actor, utcnow()))
            audit(db, actor, "source.mapping_saved", source, {"version": version})
            return {"version": version, "aliases": aliases}

    def rejects(self):
        with self.store.connect() as db:
            return [dict(row) for row in db.execute(
                "SELECT source,cursor,reason,received_at FROM source_rejected ORDER BY received_at DESC LIMIT 100"
            )]

    def sync(self, actor, source, as_of=None):
        adapter = self.adapter(source)
        run = uuid4().hex
        totals = {"id": run, "source": source, "as_of": utc(as_of) if as_of else None, "inserted": 0,
                  "duplicate": 0, "rejected": 0, "late": 0, "state": "running", **DEMO}
        with self.store.connect() as db:
            checkpoint = db.execute("SELECT * FROM source_checkpoints WHERE source=?", (source,)).fetchone()
            db.execute("INSERT INTO source_sync_runs VALUES(?,?,?,?,NULL,?)",
                       (run, source, actor, utcnow(), encoded(totals)))
        cursor = checkpoint["cursor"] if checkpoint else 0
        totals["cursor"] = cursor
        try:
            if checkpoint and checkpoint["url"] != adapter.config.url:
                raise Conflict("连接地址已变更，请使用独立演示工作区隔离既有同步进度")
            for _ in range(50):
                feed = adapter.feed(cursor, as_of)
                counts = self.save_page(source, adapter, cursor, feed)
                for key, number in counts.items():
                    totals[key] += number
                cursor = feed["next_cursor"]
                totals["cursor"] = cursor
                if not feed["has_more"]:
                    break
            totals["state"] = "more_available" if feed["has_more"] else ("completed_with_rejections" if totals["rejected"] else "completed")
        except (RuntimeFailure, Conflict) as error:
            totals.update(state="failed", error=str(error))
            raise
        except Exception:
            totals.update(state="failed", error="同步处理中断，请查看本机服务日志")
            raise
        finally:
            with self.store.connect() as db:
                db.execute("UPDATE source_sync_runs SET finished_at=?,receipt=? WHERE id=?", (utcnow(), encoded(totals), run))
                audit(db, actor, "source.synced", run, totals)
        return totals

    def save_page(self, source, adapter, cursor, feed):
        counts = {"inserted": 0, "duplicate": 0, "rejected": 0, "late": 0}
        revision = feed["dataset_revision"]
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            saved = db.execute("SELECT * FROM source_checkpoints WHERE source=?", (source,)).fetchone()
            if saved:
                if (saved["revision"], saved["url"]) != (revision, adapter.config.url):
                    raise Conflict("源数据版本或连接地址已变更，请在独立工作区重新同步")
                if saved["cursor"] != cursor:
                    raise Conflict("同步游标已由另一任务推进，请刷新后重试")
            aliases = self.mapping(db, source)["aliases"]
            for item in feed["records"]:
                seq = item["cursor"]
                wire = {key: value for key, value in item.items() if key != "cursor"}
                raw = encoded(wire)
                try:
                    row = adapter.normalize(source, wire, seq, revision, aliases)
                    full = row.model_dump(mode="json")
                    full.update(event_time=utc(row.event_time), source_time=utc(row.source_time))
                    identity = {key: value for key, value in full.items() if key not in {"source_time", "source_cursor"}}
                    if row.resource == "measurements":
                        identity["fields"] = {key: value for key, value in row.fields.items() if key != "late"}
                    digest = hashlib.sha256(encoded(identity).encode()).hexdigest()
                    prior = db.execute("SELECT fingerprint FROM source_records WHERE source=? AND resource=? AND record_id=?",
                                       (source, row.resource, row.source_record_id)).fetchone()
                    if prior:
                        if prior["fingerprint"] != digest:
                            raise ValueError("同源编号含不同业务事实")
                        counts["duplicate"] += 1
                        continue
                    db.execute(
                        "INSERT INTO source_records(source,resource,record_id,body,original,fingerprint,event_time,ingested_at) "
                        "VALUES(?,?,?,?,?,?,?,?)",
                        (source, row.resource, row.source_record_id, encoded(full), raw, digest, full["event_time"], utcnow()),
                    )
                    counts["inserted"] += 1
                    counts["late"] += int(bool(row.fields.get("late")))
                except ValidationError:
                    self.reject(db, source, seq, "业务字段或来源结构校验失败", raw)
                    counts["rejected"] += 1
                except (TypeError, ValueError) as error:
                    self.reject(db, source, seq, str(error)[:300], raw)
                    counts["rejected"] += 1
            if feed["records"]:
                db.execute("INSERT INTO source_checkpoints VALUES(?,?,?,?,?) ON CONFLICT(source) DO UPDATE SET "
                           "cursor=excluded.cursor,updated_at=excluded.updated_at",
                           (source, feed["next_cursor"], revision, adapter.config.url, utcnow()))
        return counts

    @staticmethod
    def reject(db, source, seq, reason, raw):
        db.execute("INSERT INTO source_rejected VALUES(?,?,?,?,?)", (source, seq, reason, raw, utcnow()))

    @staticmethod
    def rows(db, source, resource, *, since=None, until=None, snapshot=None, **criteria):
        args = [source, resource]
        sql = "SELECT body FROM source_records WHERE source=? AND resource=?"
        for key, value in criteria.items():
            sql += " AND json_extract(body,?)=?"
            args.extend((f"$.fields.{key}", value))
        if snapshot is not None:
            sql += " AND rowid<=?"
            args.append(snapshot)
        if since:
            sql += " AND event_time>=?"
            args.append(utc(since))
        if until:
            sql += " AND event_time<=?"
            args.append(utc(until))
        sql += " ORDER BY event_time,record_id LIMIT 1001"
        rows = [json.loads(row["body"]) for row in db.execute(sql, args)]
        if len(rows) > 1000:
            raise HTTPException(422, "证据窗口超过 1000 条，请缩小查询条件")
        return rows

    def raw(self, source, resource, ident):
        with self.store.connect() as db:
            row = db.execute("SELECT original FROM source_records WHERE source=? AND resource=? AND record_id=?",
                             (source, resource, ident)).fetchone()
        if not row:
            raise KeyError(ident)
        return json.loads(row["original"])

    def image(self, stage, ident):
        with self.store.connect() as db:
            saved = db.execute(
                "SELECT body FROM source_records WHERE source='mes' AND resource=? AND record_id=?",
                ("inspections/" + stage, ident),
            ).fetchone()
        if not saved:
            raise HTTPException(404, "指定工序的检测记录尚未同步或不存在")
        image = json.loads(saved["body"])["fields"].get("image")
        if not image:
            raise HTTPException(404, "检测记录未关联上游原图")
        return InspectionAdapter.fetch(self.adapter("mes"), image)

    def webhook(self, source, timestamp, signature, raw, payload):
        config = self.configs.get(source)
        if not config or not config.webhook_secret:
            raise HTTPException(503, "该来源未配置签名通知")
        if not timestamp.isascii() or not timestamp.isdecimal() or len(timestamp) > 12 or abs(time.time() - int(timestamp)) > 300:
            raise HTTPException(401, "通知签名时间无效")
        expected = hmac.digest(config.webhook_secret.encode(), timestamp.encode() + b"." + raw, "sha256").hex()
        if not hmac.compare_digest(("sha256=" + expected).encode(), signature.encode()):
            raise HTTPException(401, "通知签名不匹配")
        try:
            body = payload.model_validate_json(raw)
        except ValidationError as exc:
            raise HTTPException(422, "通知字段不符合合同") from exc
        digest = hashlib.sha256(raw).hexdigest()
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            saved = db.execute("SELECT fingerprint FROM source_webhooks WHERE source=? AND delivery_id=?",
                               (source, body.delivery_id)).fetchone()
            if saved and saved["fingerprint"] != digest:
                raise Conflict("同一通知号已收到不同内容")
            if not saved:
                db.execute("INSERT INTO source_webhooks VALUES(?,?,?,?,?)",
                           (source, body.delivery_id, digest, raw.decode("utf-8"), utcnow()))
        return dict(DEMO, delivery_id=body.delivery_id, replayed=bool(saved), status="pending_sync")
