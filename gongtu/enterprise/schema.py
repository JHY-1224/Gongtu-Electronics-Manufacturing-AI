"""Additive migrations for the enterprise modules."""

from .security import utcnow


MIGRATIONS = {
    1: """
        CREATE TABLE staff(
            username TEXT PRIMARY KEY, display_name TEXT NOT NULL, role TEXT NOT NULL,
            salt BLOB NOT NULL, password_hash BLOB NOT NULL, created_at TEXT NOT NULL
        );
        CREATE TABLE staff_sessions(
            token_hash TEXT PRIMARY KEY, username TEXT NOT NULL REFERENCES staff(username),
            expires_at REAL NOT NULL
        );
        CREATE TABLE enterprise_audit(
            sequence INTEGER PRIMARY KEY, actor TEXT NOT NULL, action TEXT NOT NULL,
            resource TEXT NOT NULL, detail TEXT NOT NULL, created_at TEXT NOT NULL
        );
        CREATE TABLE knowledge_documents(
            id TEXT PRIMARY KEY, space TEXT NOT NULL, title TEXT NOT NULL,
            owner TEXT NOT NULL REFERENCES staff(username), active_version INTEGER
        );
        CREATE TABLE knowledge_originals(
            sha256 TEXT PRIMARY KEY, original BLOB NOT NULL
        );
        CREATE TABLE knowledge_versions(
            document_id TEXT NOT NULL REFERENCES knowledge_documents(id), version INTEGER NOT NULL,
            sha256 TEXT NOT NULL REFERENCES knowledge_originals(sha256), filename TEXT NOT NULL,
            source_ref TEXT NOT NULL, metadata TEXT NOT NULL, processing TEXT NOT NULL,
            state TEXT NOT NULL, uploader TEXT NOT NULL REFERENCES staff(username),
            created_at TEXT NOT NULL, approved_by TEXT REFERENCES staff(username),
            PRIMARY KEY(document_id,version), UNIQUE(document_id,sha256)
        );
        CREATE TABLE knowledge_chunks(
            document_id TEXT NOT NULL, version INTEGER NOT NULL, ordinal INTEGER NOT NULL,
            locator TEXT NOT NULL, text TEXT NOT NULL, vector BLOB NOT NULL,
            PRIMARY KEY(document_id,version,ordinal),
            FOREIGN KEY(document_id,version) REFERENCES knowledge_versions(document_id,version)
        );
        CREATE INDEX knowledge_original_index ON knowledge_versions(sha256);
    """,
    2: """
        CREATE TABLE work_batches(
            id TEXT PRIMARY KEY, kind TEXT NOT NULL, title TEXT NOT NULL, owner TEXT NOT NULL REFERENCES staff(username),
            request_key TEXT NOT NULL, fingerprint TEXT NOT NULL, created_at TEXT NOT NULL,
            UNIQUE(owner,kind,request_key)
        );
        CREATE TABLE work_items(
            id TEXT PRIMARY KEY, batch_id TEXT NOT NULL REFERENCES work_batches(id),
            position INTEGER NOT NULL, body TEXT NOT NULL, state TEXT NOT NULL,
            attempts INTEGER NOT NULL, ready_at REAL NOT NULL, lease_until REAL, lease_token TEXT,
            result TEXT, error TEXT, updated_at TEXT NOT NULL, UNIQUE(batch_id,position)
        );
        CREATE INDEX work_items_claim ON work_items(state,ready_at);
        CREATE TABLE quality_imports(
            sha256 TEXT PRIMARY KEY, stage TEXT NOT NULL, source TEXT NOT NULL, filename TEXT NOT NULL,
            original BLOB NOT NULL, mapping TEXT NOT NULL, receipt TEXT NOT NULL, created_at TEXT NOT NULL
        );
    """,
    3: """
        CREATE TABLE equipment(
            id TEXT PRIMARY KEY, body TEXT NOT NULL, created_at TEXT NOT NULL
        );
        CREATE TABLE equipment_points(
            equipment_id TEXT NOT NULL REFERENCES equipment(id), point_id TEXT NOT NULL,
            body TEXT NOT NULL, PRIMARY KEY(equipment_id,point_id)
        );
        CREATE TABLE equipment_samples(
            source TEXT NOT NULL, event_id TEXT NOT NULL, equipment_id TEXT NOT NULL, point_id TEXT NOT NULL,
            occurred_at TEXT NOT NULL, body TEXT NOT NULL, created_at TEXT NOT NULL,
            PRIMARY KEY(source,event_id), FOREIGN KEY(equipment_id,point_id) REFERENCES equipment_points(equipment_id,point_id)
        );
        CREATE INDEX equipment_time ON equipment_samples(equipment_id,point_id,occurred_at);
        CREATE TABLE equipment_maintenance(
            equipment_id TEXT NOT NULL REFERENCES equipment(id), work_order TEXT NOT NULL,
            body TEXT NOT NULL, recorded_by TEXT NOT NULL REFERENCES staff(username), created_at TEXT NOT NULL,
            PRIMARY KEY(equipment_id,work_order)
        );
        CREATE TABLE equipment_limits(
            id TEXT NOT NULL, version INTEGER NOT NULL, equipment_id TEXT NOT NULL, point_id TEXT NOT NULL,
            body TEXT NOT NULL, created_at TEXT NOT NULL,
            PRIMARY KEY(id,version), FOREIGN KEY(equipment_id,point_id) REFERENCES equipment_points(equipment_id,point_id)
        );
        CREATE TABLE alarm_events(
            id TEXT PRIMARY KEY, source TEXT NOT NULL, alarm_id TEXT NOT NULL,
            equipment_id TEXT NOT NULL REFERENCES equipment(id), occurred_at TEXT NOT NULL,
            body TEXT NOT NULL, created_at TEXT NOT NULL, UNIQUE(source,alarm_id)
        );
        CREATE INDEX alarm_equipment_time ON alarm_events(equipment_id,occurred_at);
        CREATE TABLE alarm_actions(
            alarm_id TEXT NOT NULL REFERENCES alarm_events(id), revision INTEGER NOT NULL,
            body TEXT NOT NULL, actor TEXT NOT NULL REFERENCES staff(username), created_at TEXT NOT NULL,
            PRIMARY KEY(alarm_id,revision)
        );
        CREATE TABLE equipment_imports(
            sha256 TEXT NOT NULL, kind TEXT NOT NULL, source TEXT NOT NULL, filename TEXT NOT NULL,
            original BLOB NOT NULL, receipt TEXT NOT NULL, created_at TEXT NOT NULL, PRIMARY KEY(sha256,kind)
        );
    """,
    4: """
        CREATE TABLE diagnostic_reviews(
            batch_id TEXT NOT NULL REFERENCES work_batches(id), revision INTEGER NOT NULL,
            decision TEXT NOT NULL, note TEXT NOT NULL, actor TEXT NOT NULL REFERENCES staff(username),
            created_at TEXT NOT NULL, PRIMARY KEY(batch_id,revision)
        );
        CREATE TABLE quality_cases(
            id TEXT PRIMARY KEY, inspection_id TEXT NOT NULL UNIQUE REFERENCES inspections(id),
            evidence TEXT NOT NULL, closed_by TEXT NOT NULL REFERENCES staff(username), closed_at TEXT NOT NULL
        );
        CREATE TABLE learning_records(
            id TEXT PRIMARY KEY, source_kind TEXT NOT NULL, source_key TEXT NOT NULL,
            document_id TEXT NOT NULL REFERENCES knowledge_documents(id), document_version INTEGER NOT NULL,
            owner TEXT NOT NULL REFERENCES staff(username), body TEXT NOT NULL, created_at TEXT NOT NULL,
            UNIQUE(source_kind,source_key,document_id,document_version)
        );
        CREATE TABLE knowledge_regressions(
            id TEXT PRIMARY KEY, actor TEXT NOT NULL REFERENCES staff(username),
            body TEXT NOT NULL, created_at TEXT NOT NULL
        );
    """,
    5: """
        CREATE TABLE integration_commands(
            id TEXT PRIMARY KEY, owner TEXT NOT NULL REFERENCES staff(username), request_key TEXT NOT NULL,
            provider TEXT NOT NULL, operation TEXT NOT NULL, body TEXT NOT NULL, fingerprint TEXT NOT NULL,
            state TEXT NOT NULL, revision INTEGER NOT NULL, approved_by TEXT REFERENCES staff(username),
            receipt TEXT, created_at TEXT NOT NULL, UNIQUE(owner,request_key)
        );
        CREATE TABLE speech_originals(sha256 TEXT PRIMARY KEY, original BLOB NOT NULL);
        CREATE TABLE speech_records(
            id TEXT PRIMARY KEY, owner TEXT NOT NULL REFERENCES staff(username),
            sha256 TEXT NOT NULL REFERENCES speech_originals(sha256), filename TEXT NOT NULL, body TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE speech_confirmations(
            id TEXT PRIMARY KEY, record_id TEXT NOT NULL REFERENCES speech_records(id), text TEXT NOT NULL,
            created_at TEXT NOT NULL, UNIQUE(record_id,text)
        );
    """,
    6: """
        CREATE TABLE source_records(
            source TEXT NOT NULL, resource TEXT NOT NULL, record_id TEXT NOT NULL, body TEXT NOT NULL,
            original TEXT NOT NULL, fingerprint TEXT NOT NULL, event_time TEXT NOT NULL,
            PRIMARY KEY(source,resource,record_id)
        );
        CREATE INDEX source_records_window ON source_records(source,resource,event_time);
        CREATE TABLE source_checkpoints(
            source TEXT PRIMARY KEY, cursor INTEGER NOT NULL, revision TEXT NOT NULL, url TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE source_sync_runs(
            id TEXT PRIMARY KEY, source TEXT NOT NULL, actor TEXT NOT NULL REFERENCES staff(username),
            started_at TEXT NOT NULL, finished_at TEXT, receipt TEXT NOT NULL
        );
        CREATE TABLE source_rejected(
            source TEXT NOT NULL, cursor INTEGER NOT NULL, reason TEXT NOT NULL, original TEXT NOT NULL,
            received_at TEXT NOT NULL, PRIMARY KEY(source,cursor)
        );
        CREATE TABLE source_http_log(
            sequence INTEGER PRIMARY KEY, source TEXT NOT NULL, operation TEXT NOT NULL, status INTEGER,
            attempt INTEGER NOT NULL, elapsed_ms INTEGER NOT NULL, ok INTEGER NOT NULL, at TEXT NOT NULL
        );
        CREATE TABLE source_mapping_versions(
            source TEXT NOT NULL, version INTEGER NOT NULL, aliases TEXT NOT NULL,
            actor TEXT NOT NULL REFERENCES staff(username), created_at TEXT NOT NULL, PRIMARY KEY(source,version)
        );
        CREATE TABLE source_webhooks(
            source TEXT NOT NULL, delivery_id TEXT NOT NULL, fingerprint TEXT NOT NULL,
            body TEXT NOT NULL, received_at TEXT NOT NULL, PRIMARY KEY(source,delivery_id)
        );
    """,
    7: """
        CREATE TABLE diagnostic_query_runs(
            item_id TEXT PRIMARY KEY REFERENCES work_items(id), snapshot INTEGER NOT NULL
        );
        CREATE TABLE diagnostic_query_pages(
            item_id TEXT NOT NULL REFERENCES diagnostic_query_runs(item_id), page INTEGER NOT NULL,
            state TEXT NOT NULL, attempts INTEGER NOT NULL, coverage TEXT, payload TEXT, error TEXT,
            updated_at TEXT NOT NULL, PRIMARY KEY(item_id,page)
        );
    """,
    8: """
        ALTER TABLE source_records ADD COLUMN ingested_at TEXT;
        CREATE TABLE board_evidence_tasks(
            id TEXT PRIMARY KEY, work_order_id TEXT NOT NULL, product_sn TEXT NOT NULL, board_id TEXT NOT NULL,
            stage TEXT NOT NULL, note TEXT NOT NULL, snapshot INTEGER NOT NULL,
            actor TEXT NOT NULL REFERENCES staff(username), created_at TEXT NOT NULL,
            UNIQUE(work_order_id,product_sn,board_id,stage)
        );
        CREATE TABLE board_case_links(
            work_order_id TEXT NOT NULL, product_sn TEXT NOT NULL, board_id TEXT NOT NULL,
            case_source TEXT NOT NULL, case_id TEXT NOT NULL,
            actor TEXT NOT NULL REFERENCES staff(username), created_at TEXT NOT NULL,
            PRIMARY KEY(work_order_id,product_sn,board_id,case_source,case_id)
        );
        CREATE TABLE diagnostic_report_revisions(
            run_id TEXT PRIMARY KEY REFERENCES work_batches(id),
            root_run_id TEXT NOT NULL REFERENCES work_batches(id),
            parent_run_id TEXT NOT NULL UNIQUE REFERENCES work_batches(id),
            version INTEGER NOT NULL CHECK(version>=2),
            actor TEXT NOT NULL REFERENCES staff(username), evidence TEXT NOT NULL, created_at TEXT NOT NULL,
            UNIQUE(root_run_id,version)
        );
    """,
    9: """
        CREATE VIRTUAL TABLE knowledge_search USING fts5(
            document_id UNINDEXED, version UNINDEXED, ordinal UNINDEXED, terms
        );
        CREATE TABLE knowledge_parse_jobs(
            document_id TEXT NOT NULL, version INTEGER NOT NULL, batch_id TEXT NOT NULL UNIQUE REFERENCES work_batches(id),
            PRIMARY KEY(document_id,version),
            FOREIGN KEY(document_id,version) REFERENCES knowledge_versions(document_id,version)
        );
        CREATE TABLE industrial_image_originals(
            sha256 TEXT PRIMARY KEY, original BLOB NOT NULL, preview BLOB NOT NULL,
            mime TEXT NOT NULL, width INTEGER NOT NULL, height INTEGER NOT NULL, appearance BLOB NOT NULL
        );
        CREATE TABLE industrial_images(
            id TEXT PRIMARY KEY, image_id TEXT NOT NULL, source_system TEXT NOT NULL, source_record_id TEXT NOT NULL,
            sha256 TEXT NOT NULL REFERENCES industrial_image_originals(sha256), metadata TEXT NOT NULL,
            owner TEXT NOT NULL REFERENCES staff(username), job_id TEXT NOT NULL UNIQUE REFERENCES work_batches(id),
            created_at TEXT NOT NULL, UNIQUE(source_system,source_record_id,image_id)
        );
        CREATE INDEX industrial_images_sha ON industrial_images(sha256);
        CREATE TABLE industrial_image_batches(
            id TEXT PRIMARY KEY, owner TEXT NOT NULL REFERENCES staff(username), request_key TEXT NOT NULL,
            capture_day TEXT NOT NULL, title TEXT NOT NULL, manifest TEXT NOT NULL, created_at TEXT NOT NULL,
            UNIQUE(owner,request_key)
        );
        CREATE TABLE industrial_image_batch_entries(
            batch_id TEXT NOT NULL REFERENCES industrial_image_batches(id), position INTEGER NOT NULL,
            image_id TEXT NOT NULL REFERENCES industrial_images(id), PRIMARY KEY(batch_id,position)
        );
        CREATE TABLE industrial_image_reviews(
            image_id TEXT NOT NULL REFERENCES industrial_images(id), revision INTEGER NOT NULL,
            actor TEXT NOT NULL REFERENCES staff(username), decision TEXT NOT NULL, body TEXT NOT NULL,
            created_at TEXT NOT NULL, PRIMARY KEY(image_id,revision)
        );
        CREATE TABLE knowledge_visual_cases(
            image_id TEXT NOT NULL, review_revision INTEGER NOT NULL, document_id TEXT NOT NULL,
            version INTEGER NOT NULL, PRIMARY KEY(image_id,review_revision), UNIQUE(document_id,version),
            FOREIGN KEY(image_id,review_revision) REFERENCES industrial_image_reviews(image_id,revision),
            FOREIGN KEY(document_id,version) REFERENCES knowledge_versions(document_id,version)
        );
        CREATE TABLE knowledge_ingest_failures(
            sequence INTEGER PRIMARY KEY, item_id TEXT NOT NULL REFERENCES work_items(id),
            attempt INTEGER NOT NULL, message TEXT NOT NULL, created_at TEXT NOT NULL
        );
        CREATE INDEX knowledge_ingest_failure_items ON knowledge_ingest_failures(item_id);
    """,
    10: """
        CREATE TABLE decision_process_windows(
            scope_key TEXT NOT NULL, revision INTEGER NOT NULL, body TEXT NOT NULL,
            knowledge_id TEXT NOT NULL, knowledge_version INTEGER NOT NULL,
            reviewer TEXT NOT NULL REFERENCES staff(username), created_at TEXT NOT NULL,
            PRIMARY KEY(scope_key,revision),
            FOREIGN KEY(knowledge_id,knowledge_version) REFERENCES knowledge_versions(document_id,version)
        );
        CREATE TABLE decision_device_signals(
            id TEXT PRIMARY KEY, equipment_id TEXT NOT NULL, point_id TEXT NOT NULL, source TEXT NOT NULL,
            event_id TEXT NOT NULL, occurred_at TEXT NOT NULL, kind TEXT NOT NULL, body TEXT NOT NULL,
            digest TEXT NOT NULL, actor TEXT NOT NULL REFERENCES staff(username), created_at TEXT NOT NULL,
            UNIQUE(source,event_id),
            FOREIGN KEY(equipment_id,point_id) REFERENCES equipment_points(equipment_id,point_id)
        );
        CREATE INDEX decision_device_signal_time ON decision_device_signals(equipment_id,point_id,occurred_at);
    """,
    11: """
        CREATE TABLE board_evidence_rounds(
            task_id TEXT NOT NULL REFERENCES board_evidence_tasks(id), round INTEGER NOT NULL,
            revision INTEGER NOT NULL, snapshot INTEGER NOT NULL, state TEXT NOT NULL,
            assignee TEXT REFERENCES staff(username), reviewer TEXT REFERENCES staff(username),
            due_at TEXT, evidence TEXT NOT NULL DEFAULT '[]', PRIMARY KEY(task_id,round)
        );
        CREATE TABLE board_evidence_actions(
            task_id TEXT NOT NULL, round INTEGER NOT NULL, revision INTEGER NOT NULL,
            actor TEXT NOT NULL REFERENCES staff(username), request_key TEXT NOT NULL,
            body TEXT NOT NULL, receipt TEXT NOT NULL, created_at TEXT NOT NULL,
            PRIMARY KEY(task_id,revision), UNIQUE(task_id,actor,request_key),
            FOREIGN KEY(task_id,round) REFERENCES board_evidence_rounds(task_id,round)
        );
        INSERT INTO board_evidence_rounds(task_id,round,revision,snapshot,state)
            SELECT id,1,0,snapshot,'unassigned' FROM board_evidence_tasks;
    """,
}


def migrate(store):
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS enterprise_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)")
        applied = {row["version"] for row in db.execute("SELECT version FROM enterprise_migrations")}
        if applied - MIGRATIONS.keys():
            raise RuntimeError("企业数据库版本高于当前程序支持的版本")
        for version, script in MIGRATIONS.items():
            if version in applied:
                continue
            for statement in script.split(";"):
                if statement.strip():
                    db.execute(statement)
            if version == 9:
                from .knowledge import index_terms

                db.executemany(
                    "INSERT INTO knowledge_search VALUES(?,?,?,?)",
                    ((row["document_id"], row["version"], row["ordinal"], index_terms(row["title"] + "\n" + row["text"]))
                     for row in db.execute(
                         "SELECT c.*,d.title FROM knowledge_chunks c JOIN knowledge_documents d ON d.id=c.document_id")),
                )
            db.execute("INSERT INTO enterprise_migrations VALUES(?,?)", (version, utcnow()))
