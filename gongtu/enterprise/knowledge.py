"""Versioned, human-published knowledge and local vector retrieval."""

import hashlib
import heapq
import json
import math
import re
import struct
from contextlib import nullcontext
from datetime import date
from pathlib import Path
from typing import Literal
from uuid import uuid4

from fastapi import HTTPException

from ..contracts import Contract, EventTime, Identity, Remark
from ..workflow import Conflict
from .files import IMAGE
from .security import REVIEW, audit, utcnow
from .source_adapters import utc

Space = Literal["pcba", "quality", "electrical", "faults", "vision", "procedures"]
SPACES = {
    "pcba": "PCBA 制造工艺知识库", "quality": "电子制造质量与缺陷知识库", "electrical": "电气设备知识库",
    "faults": "报警与故障案例库", "vision": "工业视觉案例库", "procedures": "企业制度与运维知识库",
}
VECTOR = struct.Struct("<256f")
CHUNK = 520


class KnowledgeInput(Contract):
    space: Space
    title: Identity
    source_ref: Remark
    kind: Literal["document", "inspection_report", "maintenance_order", "experience", "visual_case", "alarm_card"] = "document"
    device_ref: Identity | None = None
    process_ref: Identity | None = None
    inspection_id: Identity | None = None
    document_id: Identity | None = None
    source_version: Identity | None = None
    published_date: date | None = None
    acquired_date: date | None = None
    license: Remark | None = None
    factory_id: Identity | None = None
    line_id: Identity | None = None
    product_sn: Identity | None = None
    equipment_model: Identity | None = None
    manufacturer: Identity | None = None
    product_model: Identity | None = None
    recipe_revision: Identity | None = None
    visibility: Literal["shared", "restricted"] = "shared"
    source_system: Identity | None = None
    capture_time: EventTime | None = None
    alarm_code: Identity | None = None


class Decision(Contract):
    action: Literal["approve", "reject", "publish", "retire", "rollback"]
    expected_active: int | None
    reason: Remark


def features(text):
    terms = set()
    for token in re.findall(r"[\u3400-\u9fff]+|[a-z0-9][a-z0-9_-]*", text.casefold()):
        if "\u3400" <= token[0] <= "\u9fff":
            terms.update(token)
            terms.update(token[i:i + 2] for i in range(len(token) - 1))
        else:
            terms.add(token)
    return terms


def embedding(terms):
    slots = [0.0] * 256
    for token in terms:
        key = hashlib.blake2s(token.encode("utf-8"), digest_size=2).digest()
        slots[key[0]] += 1 if key[1] & 1 else -1
    length = math.sqrt(sum(count * count for count in slots)) or 1
    return [value / length for value in slots]


def index_terms(text):
    return " ".join(sorted(features(text)))


def elevated(actor, document):
    return actor["role"] in REVIEW or actor["username"] == document["owner"]


class Knowledge:
    def __init__(self, store):
        self.store = store

    def upload(self, actor, item, filename, raw, segments, processing, connection=None):
        digest = hashlib.sha256(raw).hexdigest()
        with (self.store.connect() if connection is None else nullcontext(connection)) as db:
            if connection is None:
                db.execute("BEGIN IMMEDIATE")
            document_id = item.document_id
            if document_id:
                document = self._document(db, document_id)
                if not elevated(actor, document):
                    raise HTTPException(403, "只能维护有权限的知识条目")
                if (document["title"], document["space"]) != (item.title, item.space):
                    raise Conflict("后续版本须沿用当前知识条目的标题和空间")
                last = db.execute("SELECT metadata FROM knowledge_versions WHERE document_id=? ORDER BY version DESC LIMIT 1",
                                  (document_id,)).fetchone()
                if last and {json.loads(last["metadata"])["kind"], item.kind} & {"experience", "visual_case", "alarm_card"}:
                    if json.loads(last["metadata"])["kind"] != item.kind:
                        raise Conflict("保留该知识条目的原证据类型，请在相应入口建立版本")
            else:
                prior_document = db.execute(
                    "SELECT d.id,v.version FROM knowledge_documents d JOIN knowledge_versions v ON v.document_id=d.id "
                    "WHERE space=? AND title=? AND owner=? AND sha256=?",
                    (item.space, item.title, actor["username"], digest),
                ).fetchone()
                if prior_document:
                    self._same_version(db, prior_document["id"], prior_document["version"], item)
                    return prior_document["id"], prior_document["version"], False
                document_id = uuid4().hex
                db.execute("INSERT INTO knowledge_documents VALUES(?,?,?,?,NULL)",
                           (document_id, item.space, item.title, actor["username"]))
            prior = db.execute("SELECT version FROM knowledge_versions WHERE document_id=? AND sha256=?",
                               (document_id, digest)).fetchone()
            if prior:
                self._same_version(db, document_id, prior["version"], item)
                return document_id, prior["version"], False
            version = db.execute("SELECT coalesce(max(version),0)+1 FROM knowledge_versions WHERE document_id=?",
                                 (document_id,)).fetchone()[0]
            db.execute("INSERT INTO knowledge_originals VALUES(?,?) ON CONFLICT DO NOTHING", (digest, raw))
            db.execute("INSERT INTO knowledge_versions VALUES(?,?,?,?,?,?,?,?,?,?,NULL)", (
                document_id, version, digest, filename, item.source_ref,
                json.dumps(self.metadata(item), ensure_ascii=False), json.dumps(processing, ensure_ascii=False),
                "draft", actor["username"], utcnow(),
            ))
            self.add_chunks(db, document_id, version, item.title, segments)
            audit(db, actor["username"], "knowledge.uploaded", document_id,
                  {"version": version, "sha256": digest, "processing": processing["status"]})
            return document_id, version, True

    @staticmethod
    def metadata(item):
        base = {"kind", "device_ref", "process_ref", "inspection_id"}
        extra = item.model_dump(mode="json", exclude_none=True, exclude_defaults=True,
                                exclude=base | {"space", "title", "source_ref", "document_id", "capture_time"})
        if item.capture_time:
            extra["capture_time"] = utc(item.capture_time)
        return item.model_dump(include=base) | extra

    @staticmethod
    def add_chunks(db, ident, version, title, segments):
        chunks = ((f"{locator} · {index // CHUNK + 1}", text[index:index + CHUNK])
                  for locator, text in segments for index in range(0, len(text), CHUNK))
        for ordinal, (locator, part) in enumerate(chunks, 1):
            terms = features(title + "\n" + part)
            db.execute("INSERT INTO knowledge_chunks VALUES(?,?,?,?,?,?)",
                       (ident, version, ordinal, locator, part, VECTOR.pack(*embedding(terms))))
            db.execute("INSERT INTO knowledge_search VALUES(?,?,?,?)",
                       (ident, version, ordinal, " ".join(sorted(terms))))

    def _same_version(self, db, ident, version, item):
        row = self._version(db, ident, version)
        if row["source_ref"] != item.source_ref or json.loads(row["metadata"]) != self.metadata(item):
            raise Conflict("相同原件已归档，来源或关联元数据不同")

    @staticmethod
    def _document(db, document_id):
        row = db.execute("SELECT * FROM knowledge_documents WHERE id=?", (document_id,)).fetchone()
        if not row:
            raise KeyError(document_id)
        return row

    @staticmethod
    def _version(db, document_id, version):
        row = db.execute("SELECT * FROM knowledge_versions WHERE document_id=? AND version=?",
                         (document_id, version)).fetchone()
        if not row:
            raise KeyError(document_id)
        return row

    @staticmethod
    def _visible_version(actor, document, row):
        if not elevated(actor, document) and (
            document["active_version"] != row["version"] or json.loads(row["metadata"]).get("visibility") == "restricted"
        ):
            raise KeyError(document["id"])

    def details(self, actor, document_id, version=None):
        with self.store.connect() as db:
            db.execute("BEGIN")
            doc = self._document(db, document_id)
            if not elevated(actor, doc):
                visible = self._version(db, document_id, doc["active_version"])
                self._visible_version(actor, doc, visible)
                if not self.release_evidence(db, visible):
                    raise KeyError(document_id)
            versions = []
            for row in db.execute(
                "SELECT * FROM knowledge_versions WHERE document_id=? ORDER BY version DESC", (document_id,)
            ):
                if row["version"] == doc["active_version"] or elevated(actor, doc):
                    value = dict(row)
                    value["metadata"] = json.loads(row["metadata"])
                    value["processing"] = json.loads(row["processing"])
                    job = db.execute(
                        "SELECT p.batch_id,i.state,i.attempts,i.error FROM knowledge_parse_jobs p "
                        "JOIN work_items i ON i.batch_id=p.batch_id "
                        "WHERE p.document_id=? AND p.version=?", (document_id, row["version"]),
                    ).fetchone()
                    if job:
                        value["processing"]["job"] = dict(job)
                    versions.append(value)
            result = dict(doc) | {"versions": versions}
            if version is not None:
                self._visible_version(actor, doc, self._version(db, document_id, version))
                result["chunks"] = [dict(row) for row in db.execute(
                    "SELECT ordinal,locator,text FROM knowledge_chunks WHERE document_id=? AND version=? ORDER BY ordinal",
                    (document_id, version),
                )]
            return result

    def list(self, actor, space=None):
        with self.store.connect() as db:
            return [dict(row) for row in db.execute(
                "SELECT d.*, (SELECT max(v.version) FROM knowledge_versions v WHERE v.document_id=d.id "
                "AND (v.version=d.active_version OR d.owner=? OR ?)) AS latest_visible "
                "FROM knowledge_documents d LEFT JOIN knowledge_versions active ON active.document_id=d.id "
                "AND active.version=d.active_version WHERE (? IS NULL OR d.space=?) "
                "AND ((d.active_version IS NOT NULL AND coalesce(json_extract(active.metadata,'$.visibility'),'shared')='shared') "
                "OR d.owner=? OR ?) ORDER BY d.rowid DESC LIMIT 150",
                (actor["username"], actor["role"] in REVIEW, space, space, actor["username"], actor["role"] in REVIEW),
            )]

    def original(self, actor, document_id, version):
        with self.store.connect() as db:
            db.execute("BEGIN")
            document = self._document(db, document_id)
            row = self._version(db, document_id, version)
            self._visible_version(actor, document, row)
            if not elevated(actor, document) and not self.release_evidence(db, row):
                raise KeyError(document_id)
            return db.execute("SELECT original FROM knowledge_originals WHERE sha256=?", (row["sha256"],)).fetchone()[0]

    @staticmethod
    def _image_reviewed(db, row):
        linked = json.loads(row["metadata"])["inspection_id"]
        if not linked:
            return False
        point = db.execute("SELECT evidence_hash FROM inspections WHERE id=?", (linked,)).fetchone()
        if not point or point["evidence_hash"] != row["sha256"]:
            return False
        decisions = ("confirmed_defect", "false_call")
        review = db.execute(
            "SELECT json_extract(body,'$.decision') FROM reviews WHERE inspection_id=? ORDER BY revision DESC LIMIT 1",
            (linked,),
        ).fetchone()
        if review and review[0] in decisions:
            return True
        return bool(db.execute(
            "SELECT 1 FROM axi_locations l JOIN axi_reviews r ON r.location_id=l.id WHERE l.inspection_id=? "
            "AND r.revision=(SELECT max(revision) FROM axi_reviews WHERE location_id=l.id) "
            "AND json_extract(r.body,'$.decision') IN (?,?)", (linked, *decisions),
        ).fetchone())

    @classmethod
    def release_evidence(cls, db, row):
        meta = json.loads(row["metadata"])
        if meta.get("kind") == "visual_case":
            return bool(db.execute(
                "SELECT 1 FROM knowledge_visual_cases c JOIN industrial_image_reviews r "
                "ON r.image_id=c.image_id AND r.revision=c.review_revision "
                "WHERE c.document_id=? AND c.version=? AND r.decision='confirmed' "
                "AND r.revision=(SELECT max(revision) FROM industrial_image_reviews WHERE image_id=c.image_id)",
                (row["document_id"], row["version"]),
            ).fetchone())
        return Path(row["filename"]).suffix.lower() not in IMAGE or cls._image_reviewed(db, row)

    def decide(self, actor, ident, version, decision):
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            doc = self._document(db, ident)
            row = self._version(db, ident, version)
            active = doc["active_version"]
            if active != decision.expected_active:
                raise Conflict("当前发布版本已变化，请刷新后操作")
            if actor["username"] == row["uploader"]:
                raise HTTPException(403, "由其他专业人员审核和发布此版本")
            action = decision.action
            valid = {"approve": "draft", "reject": "draft", "publish": "approved",
                     "retire": "published", "rollback": "retired"}
            if row["state"] != valid[action] or (action == "retire" and active != version):
                raise Conflict("当前知识版本状态不允许此操作")
            if action in {"approve", "publish", "rollback"}:
                if json.loads(row["processing"])["status"] != "ready":
                    raise Conflict("该版本还没有可审查的提取文本")
                if not self.release_evidence(db, row):
                    raise Conflict("图像须关联相同原件且已有明确人工复判的检测记录")
            if action == "approve":
                db.execute("UPDATE knowledge_versions SET state='approved',approved_by=? "
                           "WHERE document_id=? AND version=?", (actor["username"], ident, version))
            elif action == "reject":
                db.execute("UPDATE knowledge_versions SET state='rejected' WHERE document_id=? AND version=?", (ident, version))
            elif action == "retire":
                db.execute("UPDATE knowledge_versions SET state='retired' WHERE document_id=? AND version=?", (ident, version))
                db.execute("UPDATE knowledge_documents SET active_version=NULL WHERE id=?", (ident,))
            else:
                db.execute("UPDATE knowledge_versions SET state='retired' WHERE document_id=? AND version=?", (ident, active))
                db.execute("UPDATE knowledge_versions SET state='published' WHERE document_id=? AND version=?", (ident, version))
                db.execute("UPDATE knowledge_documents SET active_version=? WHERE id=?", (version, ident))
            audit(db, actor["username"], "knowledge." + action, ident,
                  {"version": version, "previous_active": active, "reason": decision.reason})

    def search(self, question, space=None, limit=6, *, actor=None, mode="hybrid", filters=None):
        terms = features(question)
        if not terms:
            return []
        vector = embedding(terms)
        filters = filters or {}
        args = [space, space, actor["username"] if actor else None, bool(actor and actor["role"] in REVIEW)]
        conditions = [
            "v.state='published'", "(? IS NULL OR d.space=?)",
            "(coalesce(json_extract(v.metadata,'$.visibility'),'shared')='shared' OR d.owner=? OR ?)",
        ]
        for key in ("device_ref", "process_ref", "factory_id", "line_id", "product_sn", "equipment_model", "manufacturer", "source_system",
                    "source_version", "alarm_code", "kind"):
            if filters.get(key) is not None:
                conditions.append("json_extract(v.metadata,?)=?")
                args.extend(("$." + key, filters[key]))
        for key, column in (("source_ref", "v.source_ref"), ("version", "v.version")):
            if filters.get(key) is not None:
                conditions.append(column + "=?")
                args.append(filters[key])
        for key, operator in (("since", ">="), ("until", "<=")):
            if filters.get(key):
                conditions.append("coalesce(json_extract(v.metadata,'$.capture_time'),v.created_at)" + operator + "?")
                args.append(utc(filters[key]))
        columns = ("SELECT d.id,d.title,d.space,c.locator,c.text,c.vector,v.version,v.source_ref,v.filename,v.metadata,"
                   "v.sha256,v.document_id")
        tables = (" FROM knowledge_documents d JOIN knowledge_versions v ON v.document_id=d.id AND v.version=d.active_version "
                  "JOIN knowledge_chunks c ON c.document_id=d.id AND c.version=v.version")
        where = " WHERE " + " AND ".join(conditions)
        phrase = " OR ".join('"' + term + '"' for term in sorted(terms)[:128])
        with self.store.connect() as db:
            db.execute("BEGIN")
            if mode in {"hybrid", "full_text"}:
                rows = db.execute(
                    columns + tables + " JOIN knowledge_search ON knowledge_search.document_id=c.document_id "
                    "AND knowledge_search.version=c.version AND knowledge_search.ordinal=c.ordinal" + where +
                    " AND knowledge_search MATCH ? ORDER BY bm25(knowledge_search),d.id,c.ordinal LIMIT ?",
                    (*args, phrase, max(120, limit * 20)),
                )
            else:
                rows = db.execute(columns + tables + where + " ORDER BY d.id,c.ordinal", args)

            def ranked():
                for position, row in enumerate(rows, 1):
                    if not self.release_evidence(db, row):
                        continue
                    if mode == "keyword" and not terms.intersection(features(row["title"] + "\n" + row["text"])):
                        continue
                    cosine = sum(left * right for left, right in zip(vector, VECTOR.unpack(row["vector"])))
                    if mode == "full_text":
                        score = 1 / position
                    elif mode == "hybrid":
                        score = max(0, cosine) * 0.75 + 0.25 / position
                    else:
                        score = cosine
                    if score > 0:
                        item = {key: row[key] for key in ("id", "title", "space", "locator", "text", "version", "source_ref")}
                        yield item | {"score": round(score, 4), "retrieval_mode": mode, "original_sha256": row["sha256"],
                                      "metadata": json.loads(row["metadata"]),
                                      "original_url": f"/api/platform/knowledge/{row['id']}/versions/{row['version']}/original"}
            return heapq.nlargest(limit, ranked(), key=lambda row: row["score"])
