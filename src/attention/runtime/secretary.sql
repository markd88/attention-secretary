CREATE TABLE business_records (
 id TEXT PRIMARY KEY,
 collection TEXT NOT NULL,
 body_json TEXT NOT NULL,
 revision INTEGER NOT NULL DEFAULT 1,
 archived INTEGER NOT NULL DEFAULT 0,
 created_at TEXT NOT NULL,
 updated_at TEXT NOT NULL
);
CREATE INDEX business_collection ON business_records(collection,archived,updated_at);
CREATE TABLE business_events (
 event_id TEXT PRIMARY KEY,
 record_id TEXT NOT NULL,
 kind TEXT NOT NULL,
 body_json TEXT NOT NULL,
 actor_json TEXT NOT NULL,
 source_refs_json TEXT NOT NULL,
 revision INTEGER NOT NULL,
 created_at TEXT NOT NULL
);
CREATE INDEX business_history ON business_events(record_id,revision);
CREATE TABLE business_metadata (key TEXT PRIMARY KEY,value_json TEXT NOT NULL);
CREATE TABLE business_imports (
 source_hash TEXT PRIMARY KEY, source_path TEXT NOT NULL,
 original_text TEXT NOT NULL, imported_at TEXT NOT NULL, record_count INTEGER NOT NULL
);
CREATE TABLE business_receipts (
 command_id TEXT PRIMARY KEY, change_hash TEXT NOT NULL, receipt_json TEXT NOT NULL
);
CREATE VIRTUAL TABLE business_search USING fts5(
 id UNINDEXED, title, content, tokenize='unicode61'
);
CREATE TABLE secretary_sessions (
 secretary_id TEXT PRIMARY KEY, engine TEXT NOT NULL,
 session_id TEXT, generation INTEGER NOT NULL DEFAULT 1,
 summary_json TEXT NOT NULL DEFAULT '{}', updated_at TEXT NOT NULL
);
CREATE TABLE secretary_projections (
 name TEXT PRIMARY KEY, body_json TEXT NOT NULL,
 basis_cursor INTEGER NOT NULL, version INTEGER NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE executions (
 execution_id TEXT PRIMARY KEY, item_id TEXT NOT NULL REFERENCES business_records(id),
 tool TEXT NOT NULL, mode TEXT NOT NULL CHECK(mode IN ('managed','external')),
 handoff_json TEXT NOT NULL, locator_json TEXT NOT NULL DEFAULT '{}',
 capabilities_json TEXT NOT NULL DEFAULT '{}',
 goal_id TEXT, worker_id TEXT, state TEXT NOT NULL DEFAULT 'registered',
 last_sequence INTEGER NOT NULL DEFAULT 0, last_report_at TEXT,
 summary TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE INDEX item_executions ON executions(item_id,updated_at);
CREATE TABLE execution_reports (
 report_id TEXT PRIMARY KEY, execution_id TEXT NOT NULL REFERENCES executions(execution_id),
 event_key TEXT NOT NULL, content_hash TEXT NOT NULL, sequence INTEGER NOT NULL,
 kind TEXT NOT NULL, body_json TEXT NOT NULL, occurred_at TEXT NOT NULL, received_at TEXT NOT NULL,
 UNIQUE(execution_id,event_key), UNIQUE(execution_id,sequence)
);
CREATE TABLE execution_tokens (
 token_hash TEXT PRIMARY KEY, execution_id TEXT NOT NULL REFERENCES executions(execution_id),
 expires_at TEXT NOT NULL, revoked_at TEXT, created_at TEXT NOT NULL
);
CREATE TABLE session_leases (
 session_key TEXT PRIMARY KEY, owner TEXT NOT NULL,
 expires_at TEXT NOT NULL, process_identity TEXT, pid INTEGER
);
CREATE TABLE channel_messages (
 event_id TEXT PRIMARY KEY REFERENCES inbox_events(event_id),
 channel TEXT NOT NULL, account_id TEXT NOT NULL,
 thread_id TEXT NOT NULL, sender_id TEXT NOT NULL, item_id TEXT
);
CREATE TABLE secretary_decisions (
 decision_id TEXT PRIMARY KEY REFERENCES decisions(decision_id),
 item_id TEXT REFERENCES business_records(id), action TEXT NOT NULL,
 version INTEGER NOT NULL DEFAULT 1
);
