"""Atomic, append-only inspection and review storage for the local workspace."""

import hashlib
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from .axi import AXI_METADATA, check_box
from .contracts import AOIEvidence, Inspection, Review
from .workflow import Conflict, FIRST_STATE, state_after, validate_transition


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Store:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS inspections (
                    id TEXT PRIMARY KEY, source TEXT NOT NULL, event_id TEXT NOT NULL,
                    body TEXT NOT NULL, evidence_hash TEXT, original BLOB, preview BLOB,
                    created_at TEXT NOT NULL,
                    UNIQUE(source, event_id)
                );
                CREATE TABLE IF NOT EXISTS reviews (
                    inspection_id TEXT NOT NULL REFERENCES inspections(id),
                    revision INTEGER NOT NULL, body TEXT NOT NULL, created_at TEXT NOT NULL,
                    PRIMARY KEY (inspection_id, revision)
                );
                CREATE TABLE IF NOT EXISTS spi_imports (
                    sha256 TEXT PRIMARY KEY, filename TEXT NOT NULL,
                    original BLOB NOT NULL, created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS spi_import_entries (
                    sha256 TEXT NOT NULL REFERENCES spi_imports(sha256),
                    inspection_id TEXT NOT NULL REFERENCES inspections(id),
                    position INTEGER NOT NULL,
                    PRIMARY KEY (sha256, inspection_id)
                );
                CREATE INDEX IF NOT EXISTS spi_import_entries_by_inspection
                    ON spi_import_entries(inspection_id);
                CREATE TABLE IF NOT EXISTS inspection_workflow (
                    inspection_id TEXT NOT NULL REFERENCES inspections(id),
                    revision INTEGER NOT NULL, step TEXT NOT NULL,
                    source TEXT, event_id TEXT, body TEXT NOT NULL, created_at TEXT NOT NULL,
                    PRIMARY KEY (inspection_id, revision),
                    UNIQUE (source, event_id)
                );
                CREATE TABLE IF NOT EXISTS axi_frames (
                    inspection_id TEXT PRIMARY KEY REFERENCES inspections(id),
                    target_id TEXT NOT NULL REFERENCES inspections(id),
                    image_sha256 TEXT NOT NULL UNIQUE, source TEXT NOT NULL,
                    image_id TEXT NOT NULL, body TEXT NOT NULL,
                    UNIQUE (source, image_id)
                );
                CREATE INDEX IF NOT EXISTS axi_frames_by_target ON axi_frames(target_id);
                CREATE TABLE IF NOT EXISTS axi_locations (
                    id TEXT PRIMARY KEY, inspection_id TEXT NOT NULL REFERENCES axi_frames(inspection_id),
                    body TEXT NOT NULL, created_at TEXT NOT NULL,
                    UNIQUE (inspection_id, body)
                );
                CREATE TABLE IF NOT EXISTS axi_reviews (
                    location_id TEXT NOT NULL REFERENCES axi_locations(id),
                    revision INTEGER NOT NULL, body TEXT NOT NULL, created_at TEXT NOT NULL,
                    PRIMARY KEY (location_id, revision)
                );
            """)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            with db:
                yield db
        finally:
            db.close()

    def register(self, entry: Inspection, original: bytes | None, preview: bytes | None):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            return self._register(db, entry, original, preview)

    def _register(self, db, entry, original=None, preview=None):
        body = json.dumps(entry.model_dump(mode="json"), ensure_ascii=False, sort_keys=True)
        digest = hashlib.sha256(original).hexdigest() if original else None
        found = db.execute(
            "SELECT id, body, evidence_hash FROM inspections WHERE source=? AND event_id=?",
            (entry.source, entry.event_id),
        ).fetchone()
        if found:
            if Inspection.model_validate_json(found["body"]) != entry or found["evidence_hash"] != digest:
                raise Conflict(f"来源 {entry.source}、事件 {entry.event_id} 已有不同的记录，请核对原始导出")
            return found["id"], False
        matched = db.execute(
            "SELECT body FROM inspection_workflow WHERE source=? AND event_id=?",
            (entry.source, entry.event_id),
        ).fetchone()
        if matched:
            self._match_aoi(AOIEvidence.model_validate({
                key: value for key, value in json.loads(matched["body"]).items() if key in AOIEvidence.model_fields
            }), entry)
        ident = uuid4().hex
        db.execute(
            "INSERT INTO inspections VALUES(?,?,?,?,?,?,?,?)",
            (ident, entry.source, entry.event_id, body, digest, original, preview, now()),
        )
        return ident, True

    @staticmethod
    def _match_aoi(action, entry):
        fields = ("board_id", "lot", "side", "location", "machine_result")
        if (entry.stage != "AOI" or any(getattr(entry, key) != getattr(action, key) for key in fields)
                or (entry.inspected_at is not None and entry.inspected_at != action.observed_at)):
            raise Conflict("同一来源与事件号的独立检测记录与本次 AOI 证据不一致")

    def import_spi(self, original: bytes, filename: str, entries: list[Inspection]):
        digest = hashlib.sha256(original).hexdigest()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            inserted = db.execute(
                "INSERT INTO spi_imports VALUES(?,?,?,?) ON CONFLICT(sha256) DO NOTHING",
                (digest, filename, original, now()),
            )
            replayed = inserted.rowcount == 0
            ids, created = [], 0
            if replayed:
                stored = db.execute(
                    "SELECT e.inspection_id,i.body FROM spi_import_entries e JOIN inspections i ON i.id=e.inspection_id "
                    "WHERE e.sha256=? ORDER BY e.position", (digest,)
                ).fetchall()
                expected = {(entry.source, entry.event_id): entry for entry in entries}
                prior = [Inspection.model_validate_json(row["body"]) for row in stored]
                if len(prior) != len(expected) or any(expected.get((row.source, row.event_id)) != row for row in prior):
                    raise Conflict("该 SPI 原件已有其他映射或元数据")
                ids = [row["inspection_id"] for row in stored]
            else:
                for position, entry in enumerate(entries):
                    ident, is_new = self._register(db, entry)
                    ids.append(ident)
                    created += is_new
                    db.execute("INSERT INTO spi_import_entries VALUES(?,?,?)", (digest, ident, position))
        return {
            "sha256": digest, "inspection_ids": ids, "created": created,
            "existing": len(ids) - created, "replayed": replayed,
        }

    def spi_original(self, digest):
        with self.connect() as db:
            row = db.execute("SELECT original FROM spi_imports WHERE sha256=?", (digest,)).fetchone()
            if not row:
                raise KeyError(digest)
            return row["original"]

    def append_workflow(self, ident, step, action):
        body = action.model_dump(mode="json")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            record = db.execute("SELECT body FROM inspections WHERE id=?", (ident,)).fetchone()
            if not record:
                raise KeyError(ident)
            if not db.execute("SELECT 1 FROM spi_import_entries WHERE inspection_id=?", (ident,)).fetchone():
                raise Conflict("闭环须从具备板号、点位、配方和时间的 SPI 导入记录发起")
            latest = self._latest_workflow(db, ident)
            current = latest["revision"] if latest else 0
            if action.expected_revision < current:
                prior = db.execute(
                    "SELECT step, body FROM inspection_workflow WHERE inspection_id=? AND revision=?",
                    (ident, action.expected_revision + 1),
                ).fetchone()
                if prior["step"] == step and type(action).model_validate_json(prior["body"]) == action:
                    return False
            if action.expected_revision != current:
                raise Conflict("闭环版本已更新，请刷新后核对当前证据")
            previous = json.loads(latest["body"]) if latest else None
            validate_transition(step, action, json.loads(record["body"]), latest["step"] if latest else None, previous)
            source = event_id = None
            if isinstance(action, AOIEvidence):
                source, event_id = action.source, action.event_id
                if db.execute("SELECT 1 FROM inspection_workflow WHERE source=? AND event_id=?",
                              (source, event_id)).fetchone():
                    raise Conflict("该 AOI 来源与事件号已用于一条闭环证据，请提供独立设备事件")
                aoi = db.execute(
                    "SELECT body FROM inspections WHERE source=? AND event_id=?", (source, event_id)
                ).fetchone()
                if aoi:
                    self._match_aoi(action, Inspection.model_validate_json(aoi["body"]))
            db.execute(
                "INSERT INTO inspection_workflow VALUES(?,?,?,?,?,?,?)",
                (ident, current + 1, step, source, event_id, json.dumps(body, ensure_ascii=False), now()),
            )
            return True

    @staticmethod
    def _latest_workflow(db, ident):
        return db.execute(
            "SELECT revision, step, body FROM inspection_workflow WHERE inspection_id=? ORDER BY revision DESC LIMIT 1",
            (ident,),
        ).fetchone()

    def _workflow_state(self, db, ident):
        if not db.execute("SELECT 1 FROM spi_import_entries WHERE inspection_id=?", (ident,)).fetchone():
            return None
        row = self._latest_workflow(db, ident)
        return {
            "revision": row["revision"] if row else 0,
            "state": state_after(row["step"], json.loads(row["body"])) if row else FIRST_STATE,
        }

    def add_review(self, ident: str, review: Review):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            record = db.execute("SELECT body FROM inspections WHERE id=?", (ident,)).fetchone()
            if not record:
                raise KeyError(ident)
            if db.execute("SELECT 1 FROM axi_frames WHERE inspection_id=?", (ident,)).fetchone():
                raise Conflict("该 AXI 图像须使用整图复判或定位框复判入口")
            item = json.loads(record["body"])
            keys = ("board_id", "event_id", "side", "location")
            if any(item[key] != getattr(review, key) for key in keys):
                raise Conflict("复判的板号、检测事件、板面或位号与原检测事件不一致")
            body = review.model_dump(mode="json", exclude={"expected_revision"})
            self._append_inspection_review(db, ident, review.expected_revision, body)

    @staticmethod
    def _append_inspection_review(db, ident, expected, body, *, replay=False):
        revision = db.execute(
            "SELECT MAX(revision) FROM reviews WHERE inspection_id=?", (ident,)
        ).fetchone()[0] or 0
        if replay and expected < revision:
            prior = db.execute(
                "SELECT body FROM reviews WHERE inspection_id=? AND revision=?", (ident, expected + 1)
            ).fetchone()
            if prior and json.loads(prior["body"]) == body:
                return False
        if revision != expected:
            raise Conflict("当前复判版本已更新，请刷新记录核对后重试")
        db.execute(
            "INSERT INTO reviews VALUES(?,?,?,?)",
            (ident, revision + 1, json.dumps(body, ensure_ascii=False), now()),
        )
        return True

    def add_axi_frame_review(self, ident, review):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._axi_identity(db, ident, review)
            event = db.execute("SELECT event_id FROM inspections WHERE id=?", (ident,)).fetchone()
            body = review.model_dump(mode="json", exclude={"expected_revision"})
            body.update(scope="image", event_id=event["event_id"])
            return self._append_inspection_review(db, ident, review.expected_revision, body, replay=True)

    def register_axi(self, target, capture, original, preview, image_meta):
        digest = hashlib.sha256(original).hexdigest()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            anchor = db.execute("SELECT body FROM inspections WHERE id=?", (target,)).fetchone()
            if not anchor:
                raise KeyError(target)
            point = json.loads(anchor["body"])
            keys = ("board_id", "side", "location")
            if any(point[key] != getattr(capture, key) for key in keys):
                raise Conflict("AXI 的板号、板面或位号与台账记录不一致")
            if capture.lot is not None and capture.lot != point.get("lot"):
                raise Conflict("AXI 的批次与台账记录不一致")
            if db.execute("SELECT 1 FROM axi_frames WHERE inspection_id=?", (target,)).fetchone():
                raise Conflict("请将其他视图关联到同一个原台账点位")
            entry = Inspection.model_validate(capture.model_dump(include=set(Inspection.model_fields)))
            inherited = {key: point.get(key) for key in ("lot", "product_sn", "work_order")}
            if any(inherited[key] and getattr(capture, key) and inherited[key] != getattr(capture, key) for key in inherited):
                raise Conflict("AXI 产品追溯字段与关联的点位不一致")
            entry = entry.model_copy(update={key: getattr(capture, key) or original_value
                                            for key, original_value in inherited.items()})
            details = {key: getattr(capture, key) for key in AXI_METADATA} | image_meta
            details["coordinate_system"] = "pixels_xyxy"
            existing = db.execute(
                "SELECT inspection_id, target_id, body FROM axi_frames "
                "WHERE image_sha256=? OR (source=? AND image_id=?)",
                (digest, capture.source, capture.image_id),
            ).fetchall()
            ident, created = self._register(db, entry, original, preview)
            if not created:
                if len(existing) == 1 and existing[0]["inspection_id"] == ident and (
                    existing[0]["target_id"], json.loads(existing[0]["body"])
                ) == (target, details):
                    return ident, False
                raise Conflict("该 AXI 事件已存在，原件及点位绑定保持独立")
            if existing:
                raise Conflict("原图 SHA-256 或同来源图号已归档，请核对原检测事件")
            db.execute(
                "INSERT INTO axi_frames VALUES(?,?,?,?,?,?)",
                (ident, target, digest, capture.source, capture.image_id, json.dumps(details, ensure_ascii=False)),
            )
            return ident, True

    @staticmethod
    def _axi_identity(db, ident, identity=None):
        frame = db.execute(
            "SELECT a.body AS image, a.image_sha256, i.body FROM axi_frames a "
            "JOIN inspections i ON i.id=a.inspection_id WHERE a.inspection_id=?", (ident,)
        ).fetchone()
        if not frame:
            raise KeyError(ident)
        point = json.loads(frame["body"])
        if identity and (identity.image_sha256 != frame["image_sha256"] or any(
            getattr(identity, key) != point[key] for key in ("board_id", "side", "location")
        )):
            raise Conflict("板号、板面、位号或原图指纹与 AXI 记录不一致")
        return json.loads(frame["image"])

    def axi_image(self, ident, identity=None, *, original=False):
        column = "original" if original else "preview"
        with self.connect() as db:
            meta = self._axi_identity(db, ident, identity)
            return db.execute(f"SELECT {column} FROM inspections WHERE id=?", (ident,)).fetchone()[0], meta

    def add_axi_locations(self, ident, identity, locations):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            return self._add_axi_locations(db, ident, identity, locations)

    def _add_axi_locations(self, db, ident, identity, locations):
        meta = self._axi_identity(db, ident, identity)
        ids, created = [], 0
        for item in locations:
            check_box(item["box"], meta["width"], meta["height"])
            body = json.dumps(item, ensure_ascii=False, sort_keys=True)
            cached = db.execute(
                "SELECT id FROM axi_locations WHERE inspection_id=? AND body=?", (ident, body)
            ).fetchone()
            if cached:
                ids.append(cached["id"])
                continue
            location_id = uuid4().hex
            db.execute("INSERT INTO axi_locations VALUES(?,?,?,?)", (location_id, ident, body, now()))
            ids.append(location_id)
            created += 1
        return ids, created

    def add_axi_review(self, ident, location_id, review):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._axi_identity(db, ident, review)
            if not db.execute(
                "SELECT 1 FROM axi_locations WHERE inspection_id=? AND id=?", (ident, location_id)
            ).fetchone():
                raise KeyError(location_id)
            recent = db.execute(
                "SELECT MAX(revision) FROM axi_reviews WHERE location_id=?", (location_id,)
            ).fetchone()[0] or 0
            body = json.dumps(review.model_dump(mode="json", exclude={"expected_revision"}), ensure_ascii=False)
            if review.expected_revision < recent:
                old = db.execute(
                    "SELECT body FROM axi_reviews WHERE location_id=? AND revision=?",
                    (location_id, review.expected_revision + 1),
                ).fetchone()
                if old and old["body"] == body:
                    return False
            if review.expected_revision != recent:
                raise Conflict("该定位框的复判版本已更新，请重新核对")
            db.execute("INSERT INTO axi_reviews VALUES(?,?,?,?)", (location_id, recent + 1, body, now()))
            return True

    @staticmethod
    def _axi_summary(db, ident):
        frame = db.execute("SELECT target_id, body FROM axi_frames WHERE inspection_id=?", (ident,)).fetchone()
        if not frame:
            return None
        counts = db.execute(
            "SELECT COUNT(*) AS locations, COUNT(CASE WHEN EXISTS "
            "(SELECT 1 FROM axi_reviews r WHERE r.location_id=l.id) THEN 1 END) AS reviewed "
            "FROM axi_locations l WHERE inspection_id=?", (ident,)
        ).fetchone()
        return {
            **json.loads(frame["body"]), "target_id": frame["target_id"],
            "candidate_count": counts["locations"], "reviewed_count": counts["reviewed"],
            "original_url": f"/api/inspections/{ident}/axi/original",
        }

    @staticmethod
    def _axi_details(db, data):
        if data["axi"]:
            candidates = []
            for candidate in db.execute(
                "SELECT id, body, created_at FROM axi_locations WHERE inspection_id=? ORDER BY rowid", (data["id"],)
            ):
                history = [
                    {"revision": note["revision"], **json.loads(note["body"]), "created_at": note["created_at"]}
                    for note in db.execute(
                        "SELECT revision, body, created_at FROM axi_reviews WHERE location_id=? ORDER BY revision",
                        (candidate["id"],),
                    )
                ]
                candidates.append({
                    "id": candidate["id"], **json.loads(candidate["body"]), "created_at": candidate["created_at"],
                    "review": history[-1] if history else None, "review_history": history,
                })
            data["axi"]["candidates"] = candidates
        data["axi_links"] = [
            {"id": row["inspection_id"], "image_id": row["image_id"], "event_id": row["event_id"],
             "view": json.loads(row["body"])["view"]}
            for row in db.execute(
                "SELECT a.inspection_id, a.image_id, a.body, i.event_id FROM axi_frames a "
                "JOIN inspections i ON i.id=a.inspection_id WHERE a.target_id=? ORDER BY a.rowid", (data["id"],)
            )
        ]

    def _record(self, db, row):
        inspection = Inspection.model_validate_json(row["body"])
        item = inspection.model_dump(mode="json")
        measurement = inspection.measurement
        latest = db.execute(
            "SELECT revision, body, created_at FROM reviews WHERE inspection_id=? "
            "ORDER BY revision DESC LIMIT 1", (row["id"],)
        ).fetchone()
        review = (
            {"revision": latest["revision"], **json.loads(latest["body"]), "created_at": latest["created_at"]}
            if latest else None
        )
        return {
            "id": row["id"], **item, "created_at": row["created_at"],
            "evidence_sha256": row["evidence_hash"],
            "image_url": f"/api/inspections/{row['id']}/image" if row["evidence_hash"] else None,
            "measurement_result": measurement.evaluate() if measurement else "not_measured",
            "measurement_checks": inspection.measurement_checks(),
            "review": review, "workflow": self._workflow_state(db, row["id"]),
            "axi": self._axi_summary(db, row["id"]),
        }

    def get(self, ident):
        with self.connect() as db:
            db.execute("BEGIN")
            row = db.execute(
                "SELECT id, body, created_at, evidence_hash FROM inspections WHERE id=?", (ident,)
            ).fetchone()
            if not row:
                raise KeyError(ident)
            data = self._record(db, row)
            reviews = db.execute(
                "SELECT revision, body, created_at FROM reviews WHERE inspection_id=? ORDER BY revision",
                (ident,),
            )
            data["review_history"] = [
                {"revision": r["revision"], **json.loads(r["body"]), "created_at": r["created_at"]}
                for r in reviews
            ]
            if data["workflow"]:
                data["workflow"]["history"] = [
                    {"revision": item["revision"], "step": item["step"], "created_at": item["created_at"],
                     "aoi_inspection_id": item["aoi_inspection_id"],
                     **{k: v for k, v in json.loads(item["body"]).items() if k != "expected_revision"}}
                    for item in db.execute(
                        "SELECT w.revision, w.step, w.body, w.created_at, a.id AS aoi_inspection_id "
                        "FROM inspection_workflow w LEFT JOIN inspections a "
                        "ON w.source=a.source AND w.event_id=a.event_id WHERE w.inspection_id=? "
                        "ORDER BY w.revision", (ident,)
                    )
                ]
                data["spi_imports"] = [dict(row) for row in db.execute(
                    "SELECT i.sha256, i.filename, i.created_at FROM spi_imports i "
                    "JOIN spi_import_entries e USING (sha256) WHERE e.inspection_id=? "
                    "ORDER BY i.created_at, i.rowid", (ident,)
                )]
            self._axi_details(db, data)
            return data

    def list(self, stage=None, board=None, side=None, location=None):
        clauses, filters = [], []
        if stage:
            clauses.append("json_extract(body, '$.stage')=?")
            filters.append(stage)
        if board:
            clauses.append("json_extract(body, '$.board_id')=?")
            filters.append(board)
        if side:
            clauses.append("json_extract(body, '$.side')=?")
            filters.append(side)
        if location:
            clauses.append("json_extract(body, '$.location')=?")
            filters.append(location)
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        with self.connect() as db:
            rows = db.execute(
                "SELECT id, body, created_at, evidence_hash FROM inspections" +
                where + " ORDER BY created_at DESC, rowid DESC LIMIT 100", filters
            )
            return [self._record(db, row) for row in rows]

    def image(self, ident):
        with self.connect() as db:
            row = db.execute("SELECT preview FROM inspections WHERE id=?", (ident,)).fetchone()
            return row["preview"] if row else None
