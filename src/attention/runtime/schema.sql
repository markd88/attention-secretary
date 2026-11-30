CREATE TABLE inbox_events (
 event_id TEXT PRIMARY KEY, source TEXT NOT NULL, source_key TEXT NOT NULL,
 kind TEXT NOT NULL, goal_id TEXT, run_id TEXT, sequence INTEGER,
 payload_json TEXT NOT NULL, created_at TEXT NOT NULL,
 actor_kind TEXT NOT NULL, actor_id TEXT NOT NULL, content_hash TEXT NOT NULL,
 state TEXT NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','claimed','processed','ignored')),
 claimed_by TEXT, processed_at TEXT,
 UNIQUE(source,source_key), UNIQUE(run_id,sequence)
);
CREATE INDEX inbox_pending ON inbox_events(state,goal_id,created_at);
CREATE TABLE goal_contracts (
 goal_id TEXT PRIMARY KEY, task_id TEXT NOT NULL, contract_json TEXT NOT NULL,
 state TEXT NOT NULL DEFAULT 'inactive' CHECK(state IN ('inactive','active','paused','closed')),
 fence INTEGER NOT NULL DEFAULT 1, source_task_fingerprint TEXT, created_at TEXT
);
CREATE TABLE checkpoints (goal_id TEXT PRIMARY KEY, checkpoint_json TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE task_pools (
 pool_id TEXT PRIMARY KEY, rule_json TEXT NOT NULL, approved_by TEXT NOT NULL,
 approved_at TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'active'
);
CREATE TABLE pool_members (
 pool_id TEXT NOT NULL, task_id TEXT NOT NULL, prior_constraints_ack INTEGER NOT NULL DEFAULT 0,
 PRIMARY KEY(pool_id,task_id)
);
CREATE TABLE task_grants (
 grant_id TEXT PRIMARY KEY, goal_id TEXT NOT NULL, pool_id TEXT, fence INTEGER NOT NULL,
 scope_json TEXT NOT NULL, issued_by TEXT NOT NULL, issued_at TEXT NOT NULL,
 expires_at TEXT, revoked_at TEXT
);
CREATE TABLE worker_profiles (
 profile_id TEXT PRIMARY KEY, engine TEXT NOT NULL, public_config_json TEXT NOT NULL,
 session_id TEXT, owned_workspace TEXT
);
CREATE TABLE runs (
 run_id TEXT PRIMARY KEY, goal_id TEXT NOT NULL, role TEXT NOT NULL CHECK(role IN ('main','worker')),
 worker_id TEXT, parent_run_id TEXT, grant_id TEXT NOT NULL, fence INTEGER NOT NULL,
 state TEXT NOT NULL, session_id TEXT, cwd TEXT, purpose TEXT, profile_id TEXT,
 input_event_ids_json TEXT, created_at TEXT, started_at TEXT, ended_at TEXT,
 pid INTEGER, pgid INTEGER, process_identity TEXT, lease_until TEXT,
 error_json TEXT, usage_json TEXT
);
CREATE INDEX active_runs ON runs(state,role,goal_id);
CREATE TABLE timers (
 timer_id TEXT PRIMARY KEY, goal_id TEXT NOT NULL, due_at TEXT NOT NULL, purpose TEXT NOT NULL,
 dedupe_key TEXT NOT NULL UNIQUE, recurrence_json TEXT, state TEXT NOT NULL DEFAULT 'pending',
 last_fired_at TEXT
);
CREATE INDEX due_timers ON timers(state,due_at);
CREATE TABLE decisions (
 decision_id TEXT PRIMARY KEY, goal_id TEXT NOT NULL, question TEXT NOT NULL,
 proposal_json TEXT NOT NULL, payload_hash TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'pending',
 answer_json TEXT, created_at TEXT NOT NULL, resolved_at TEXT, resolved_by TEXT
);
CREATE TABLE artifacts (
 artifact_id TEXT PRIMARY KEY, goal_id TEXT NOT NULL, run_id TEXT NOT NULL, path TEXT NOT NULL,
 sha256 TEXT NOT NULL, kind TEXT NOT NULL, source_refs_json TEXT NOT NULL,
 validation_json TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE sources (
 source_id TEXT PRIMARY KEY, goal_id TEXT NOT NULL, uri TEXT NOT NULL, path TEXT NOT NULL,
 sha256 TEXT NOT NULL, provenance_json TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE work_blocks (
 block_id TEXT PRIMARY KEY, goal_id TEXT NOT NULL, task_id TEXT NOT NULL,
 actor_kind TEXT NOT NULL CHECK(actor_kind IN ('human','agent')),
 start_at TEXT NOT NULL, end_at TEXT NOT NULL, basis_json TEXT NOT NULL, confidence TEXT NOT NULL
);
CREATE TABLE delivery_outbox (
 message_id TEXT PRIMARY KEY, goal_id TEXT NOT NULL, message_json TEXT NOT NULL,
 dedupe_key TEXT NOT NULL UNIQUE, state TEXT NOT NULL DEFAULT 'pending',
 created_at TEXT NOT NULL, delivered_at TEXT
);
CREATE TABLE settings (key TEXT PRIMARY KEY, value_json TEXT NOT NULL);
CREATE TABLE quota_ledger (
 quota_key TEXT PRIMARY KEY, starts_at TEXT NOT NULL, ends_at TEXT NOT NULL,
 timezone TEXT NOT NULL, used_runs INTEGER NOT NULL DEFAULT 0, extra_runs INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE quota_reservations (
 run_id TEXT PRIMARY KEY, quota_key TEXT NOT NULL, role TEXT NOT NULL, cwd TEXT,
 reserved_at TEXT NOT NULL, released_at TEXT
);
CREATE TABLE business_commands (
 command_id TEXT PRIMARY KEY, task_id TEXT NOT NULL, change_json TEXT NOT NULL,
 actor_json TEXT NOT NULL, patch_path TEXT, patch_sha TEXT, state TEXT NOT NULL DEFAULT 'pending',
 receipt_json TEXT, before_fields_json TEXT, after_fields_json TEXT, created_at TEXT NOT NULL
);
