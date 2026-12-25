-- Opcare DAQ central database, SQLite 3.35+ (development, tests, single-site demo). Same tables as postgres.sql.
PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;

CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS sites (site_id TEXT PRIMARY KEY, name TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sources (
    source_id TEXT PRIMARY KEY, site_id TEXT NOT NULL REFERENCES sites(site_id), type TEXT NOT NULL,
    name TEXT NOT NULL, enabled INTEGER NOT NULL, revision INTEGER NOT NULL, config TEXT NOT NULL,
    updated_ms INTEGER NOT NULL, updated_by TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS source_status (
    source_id TEXT PRIMARY KEY, state TEXT NOT NULL, ts_ms INTEGER NOT NULL, body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS tags (
    tag_id TEXT PRIMARY KEY, source_id TEXT NOT NULL, site_id TEXT NOT NULL, data_type TEXT NOT NULL,
    unit TEXT, name TEXT);
CREATE INDEX IF NOT EXISTS tags_source ON tags (source_id);
CREATE TABLE IF NOT EXISTS latest (
    tag_id TEXT PRIMARY KEY, v TEXT, q INTEGER NOT NULL, ts_ms INTEGER NOT NULL, rx_ms INTEGER NOT NULL, flags TEXT);
CREATE TABLE IF NOT EXISTS readings (
    tag_id TEXT NOT NULL, ts_ms INTEGER NOT NULL, v_num REAL, v_text TEXT, q INTEGER NOT NULL,
    PRIMARY KEY (tag_id, ts_ms)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS events (
    event_id TEXT PRIMARY KEY, src TEXT NOT NULL, type TEXT NOT NULL, severity TEXT NOT NULL,
    ts_ms INTEGER NOT NULL, message TEXT NOT NULL, body TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS events_ts ON events (ts_ms DESC);
CREATE TABLE IF NOT EXISTS ingest_seq (
    src TEXT PRIMARY KEY, boot TEXT NOT NULL, seq INTEGER NOT NULL, gaps INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts_ms INTEGER NOT NULL, username TEXT NOT NULL,
    action TEXT NOT NULL, target TEXT NOT NULL, detail TEXT);
CREATE TABLE IF NOT EXISTS users (
    username TEXT PRIMARY KEY, name TEXT NOT NULL, email TEXT, role TEXT NOT NULL, password_hash TEXT NOT NULL,
    active INTEGER NOT NULL, must_change INTEGER NOT NULL, created_ms INTEGER NOT NULL, updated_ms INTEGER NOT NULL,
    last_login_ms INTEGER);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY, username TEXT NOT NULL, created_ms INTEGER NOT NULL, expires_ms INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS sessions_user ON sessions (username);
CREATE TABLE IF NOT EXISTS assets (
    asset_id TEXT PRIMARY KEY, parent_id TEXT, kind TEXT NOT NULL, name TEXT NOT NULL, description TEXT,
    attrs TEXT, sort INTEGER NOT NULL DEFAULT 0, template TEXT, updated_ms INTEGER NOT NULL, updated_by TEXT NOT NULL,
    name_ar TEXT);
CREATE INDEX IF NOT EXISTS assets_parent ON assets (parent_id);
CREATE TABLE IF NOT EXISTS asset_tags (
    asset_id TEXT NOT NULL, role TEXT NOT NULL, tag_id TEXT NOT NULL UNIQUE, PRIMARY KEY (asset_id, role));

-- asset templates (roadmap 1.2): custom templates; the built-in industry packs ship as files (daq_platform/packs)
CREATE TABLE IF NOT EXISTS asset_templates (
    template_id TEXT PRIMARY KEY, doc TEXT NOT NULL, updated_ms INTEGER NOT NULL, updated_by TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS assets_template ON assets (template);

-- alarms (roadmap 2.1, ISA-18.2): rules, the current state of each alarm, and the journal of every change
CREATE TABLE IF NOT EXISTS alarm_rules (rule_id TEXT PRIMARY KEY, doc TEXT NOT NULL, updated_ms INTEGER NOT NULL, updated_by TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS alarm_state (alarm_id TEXT PRIMARY KEY, doc TEXT NOT NULL, updated_ms INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS alarm_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts_ms INTEGER NOT NULL, alarm_id TEXT NOT NULL, rule_id TEXT NOT NULL, tag_id TEXT NOT NULL,
    asset_id TEXT, priority TEXT NOT NULL, event TEXT NOT NULL, username TEXT, value TEXT, message TEXT, comment TEXT);
CREATE INDEX IF NOT EXISTS alarm_events_ts ON alarm_events (ts_ms);
CREATE INDEX IF NOT EXISTS alarm_events_alarm ON alarm_events (alarm_id, ts_ms);


-- history rollups (roadmap 1.3): Good numeric values per tag and hour / local day; kept as values arrive
CREATE TABLE IF NOT EXISTS rollup_1h (
    tag_id TEXT NOT NULL, bucket_ms INTEGER NOT NULL, n INTEGER NOT NULL, sum REAL NOT NULL, min REAL NOT NULL, max REAL NOT NULL,
    first_ts INTEGER NOT NULL, first_v REAL NOT NULL, last_ts INTEGER NOT NULL, last_v REAL NOT NULL,
    PRIMARY KEY (tag_id, bucket_ms)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS rollup_1d (
    tag_id TEXT NOT NULL, bucket_ms INTEGER NOT NULL, n INTEGER NOT NULL, sum REAL NOT NULL, min REAL NOT NULL, max REAL NOT NULL,
    first_ts INTEGER NOT NULL, first_v REAL NOT NULL, last_ts INTEGER NOT NULL, last_v REAL NOT NULL,
    PRIMARY KEY (tag_id, bucket_ms)) WITHOUT ROWID;
-- calculated tags (roadmap 1.3)
CREATE TABLE IF NOT EXISTS calcs (
    tag_id TEXT PRIMARY KEY, doc TEXT NOT NULL, updated_ms INTEGER NOT NULL, updated_by TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_ms INTEGER NOT NULL, updated_by TEXT NOT NULL);

-- notifications (roadmap 2.2): people, rotas, policies, channels; open escalations ("pages"); every message sent
CREATE TABLE IF NOT EXISTS notify_docs (kind TEXT NOT NULL, id TEXT NOT NULL, doc TEXT NOT NULL, updated_ms INTEGER NOT NULL, updated_by TEXT NOT NULL,
    PRIMARY KEY (kind, id));
CREATE TABLE IF NOT EXISTS notify_pages (page_id TEXT PRIMARY KEY, alarm_id TEXT NOT NULL, policy_id TEXT NOT NULL, state TEXT NOT NULL,
    doc TEXT NOT NULL, created_ms INTEGER NOT NULL, updated_ms INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS notify_pages_state ON notify_pages (state, created_ms);
CREATE TABLE IF NOT EXISTS notify_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts_ms INTEGER NOT NULL, page_id TEXT, alarm_id TEXT, person_id TEXT, channel TEXT NOT NULL,
    address TEXT NOT NULL, kind TEXT NOT NULL, status TEXT NOT NULL, attempts INTEGER NOT NULL, latency_ms INTEGER, provider_ref TEXT,
    error TEXT, text TEXT, updated_ms INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS notify_log_ts ON notify_log (ts_ms);
CREATE INDEX IF NOT EXISTS notify_log_ref ON notify_log (provider_ref);

-- screens (roadmap 2.3): HMI graphics and dashboards; the last 30 saved versions of each
CREATE TABLE IF NOT EXISTS screens (screen_id TEXT PRIMARY KEY, doc TEXT NOT NULL, updated_ms INTEGER NOT NULL, updated_by TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS screen_versions (screen_id TEXT NOT NULL, version INTEGER NOT NULL, doc TEXT NOT NULL, saved_ms INTEGER NOT NULL,
    saved_by TEXT NOT NULL, PRIMARY KEY (screen_id, version));

-- reports (roadmap 2.4): definitions; every report made (the figures as computed, so a sent report can be shown again)
CREATE TABLE IF NOT EXISTS report_defs (report_id TEXT PRIMARY KEY, doc TEXT NOT NULL, updated_ms INTEGER NOT NULL, updated_by TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS report_runs (run_id TEXT PRIMARY KEY, report_id TEXT NOT NULL, from_ms INTEGER NOT NULL, to_ms INTEGER NOT NULL,
    created_ms INTEGER NOT NULL, trigger TEXT NOT NULL, doc TEXT NOT NULL, delivery TEXT);
CREATE INDEX IF NOT EXISTS report_runs_report ON report_runs (report_id, to_ms);

-- field work (roadmap 2.4, technician app): work orders with their history and photos; meter rounds; push subscriptions
CREATE TABLE IF NOT EXISTS work_orders (wo_id INTEGER PRIMARY KEY AUTOINCREMENT, state TEXT NOT NULL, asset_id TEXT, alarm_id TEXT,
    doc TEXT NOT NULL, created_ms INTEGER NOT NULL, updated_ms INTEGER NOT NULL, closed_ms INTEGER);
CREATE INDEX IF NOT EXISTS work_orders_state ON work_orders (state, updated_ms);
CREATE INDEX IF NOT EXISTS work_orders_created ON work_orders (created_ms);
CREATE INDEX IF NOT EXISTS work_orders_asset ON work_orders (asset_id, wo_id);
CREATE TABLE IF NOT EXISTS work_order_photos (photo_id TEXT PRIMARY KEY, wo_id INTEGER NOT NULL, mime TEXT NOT NULL, data BLOB NOT NULL,
    created_ms INTEGER NOT NULL, created_by TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS work_order_photos_wo ON work_order_photos (wo_id);
CREATE TABLE IF NOT EXISTS meter_rounds (round_id TEXT PRIMARY KEY, doc TEXT NOT NULL, updated_ms INTEGER NOT NULL, updated_by TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS manual_readings (id INTEGER PRIMARY KEY AUTOINCREMENT, round_id TEXT, tag_id TEXT NOT NULL, ts_ms INTEGER NOT NULL,
    value REAL NOT NULL, username TEXT NOT NULL, note TEXT, client_id TEXT UNIQUE);
CREATE INDEX IF NOT EXISTS manual_readings_ts ON manual_readings (ts_ms);
CREATE TABLE IF NOT EXISTS push_subscriptions (endpoint TEXT PRIMARY KEY, username TEXT NOT NULL, doc TEXT NOT NULL, created_ms INTEGER NOT NULL);

-- pilot monitoring (roadmap Gate 2): one row per minute the platform was running; use per person and day
CREATE TABLE IF NOT EXISTS uptime_minutes (minute_ms INTEGER PRIMARY KEY, sources_total INTEGER NOT NULL, sources_up INTEGER NOT NULL,
    values_n INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS usage_daily (day TEXT NOT NULL, username TEXT NOT NULL, requests INTEGER NOT NULL, actions INTEGER NOT NULL,
    first_ms INTEGER NOT NULL, last_ms INTEGER NOT NULL, PRIMARY KEY (day, username));

-- energy model (roadmap 3.1): meters, tariffs and utility bills, one document each
CREATE TABLE IF NOT EXISTS energy_docs (kind TEXT NOT NULL, doc_id TEXT NOT NULL, doc TEXT NOT NULL, updated_ms INTEGER NOT NULL,
    updated_by TEXT NOT NULL, PRIMARY KEY (kind, doc_id));

-- report acceptance (roadmap Gate 3): a customer accepts or rejects a report sent, from a link
CREATE TABLE IF NOT EXISTS report_acceptance (request_id TEXT PRIMARY KEY, run_id TEXT NOT NULL, report_id TEXT NOT NULL, created_ms INTEGER NOT NULL,
    doc TEXT NOT NULL);

-- maintenance (roadmap 4.1): plans and, per plan and asset, when it was last done
CREATE TABLE IF NOT EXISTS maintenance_docs (kind TEXT NOT NULL, doc_id TEXT NOT NULL, doc TEXT NOT NULL, updated_ms INTEGER NOT NULL,
    updated_by TEXT NOT NULL, PRIMARY KEY (kind, doc_id));

-- production (roadmap 4.2): lines, stop reasons coded, logbook entries and sign-offs
CREATE TABLE IF NOT EXISTS production_docs (kind TEXT NOT NULL, doc_id TEXT NOT NULL, doc TEXT NOT NULL, updated_ms INTEGER NOT NULL,
    updated_by TEXT NOT NULL, PRIMARY KEY (kind, doc_id));

-- command service (roadmap 5.2): commands and control grants
CREATE TABLE IF NOT EXISTS command_docs (kind TEXT NOT NULL, doc_id TEXT NOT NULL, doc TEXT NOT NULL, updated_ms INTEGER NOT NULL,
    updated_by TEXT NOT NULL, PRIMARY KEY (kind, doc_id));

-- site acceptance test (roadmap Gate 5): SAT documents and their PDF files (issued, signed)
CREATE TABLE IF NOT EXISTS sat_docs (sat_id TEXT PRIMARY KEY, doc TEXT NOT NULL, updated_ms INTEGER NOT NULL, updated_by TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sat_files (sat_id TEXT NOT NULL, name TEXT NOT NULL, data BLOB NOT NULL, sha256 TEXT NOT NULL,
    created_ms INTEGER NOT NULL, PRIMARY KEY (sat_id, name));

-- anomaly detection and forecasting (roadmap 6.1): insights, forecasts, backtest reports
CREATE TABLE IF NOT EXISTS analytics_docs (kind TEXT NOT NULL, doc_id TEXT NOT NULL, doc TEXT NOT NULL, updated_ms INTEGER NOT NULL,
    updated_by TEXT NOT NULL, PRIMARY KEY (kind, doc_id));

-- tenants and roles per asset (roadmap 7.1): who belongs to which customer, with which roles where
CREATE TABLE IF NOT EXISTS tenants (tenant_id TEXT PRIMARY KEY, doc TEXT NOT NULL, updated_ms INTEGER NOT NULL, updated_by TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS user_access (username TEXT PRIMARY KEY, tenant TEXT NOT NULL, assignments TEXT NOT NULL, source TEXT NOT NULL,
    external_id TEXT, updated_ms INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS user_access_ext ON user_access (source, external_id);
CREATE INDEX IF NOT EXISTS tags_site ON tags (site_id);

-- partners, training and certificates (roadmap 7.3): small documents by kind (partner, licence request, exam attempt,
-- certificate, signing key), each with an owner (a partner id or a user name) for listing
CREATE TABLE IF NOT EXISTS records (kind TEXT NOT NULL, rec_id TEXT NOT NULL, owner TEXT, doc TEXT NOT NULL, created_ms INTEGER NOT NULL,
    updated_ms INTEGER NOT NULL, PRIMARY KEY (kind, rec_id));
CREATE INDEX IF NOT EXISTS records_owner ON records (kind, owner);
