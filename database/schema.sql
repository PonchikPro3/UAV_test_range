CREATE TABLE organization (
    organization_id TEXT PRIMARY KEY,
    name TEXT NOT NULL CHECK (length(trim(name)) > 0),
    tax_id TEXT NOT NULL UNIQUE
) STRICT;

CREATE TABLE user_account (
    user_id TEXT PRIMARY KEY,
    organization_id TEXT REFERENCES organization,
    login TEXT NOT NULL UNIQUE,
    role TEXT NOT NULL CHECK (role IN ('REQUESTER', 'OPERATOR', 'DISPATCHER', 'ENGINEER')),
    CHECK (role <> 'REQUESTER' OR organization_id IS NOT NULL)
) STRICT;

CREATE TABLE aircraft (
    aircraft_id TEXT PRIMARY KEY,
    organization_id TEXT NOT NULL REFERENCES organization,
    serial_no TEXT NOT NULL UNIQUE,
    model TEXT NOT NULL
) STRICT;

CREATE TABLE scenario (
    scenario_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    interference INTEGER NOT NULL CHECK (interference IN (0, 1)),
    height_max REAL NOT NULL CHECK (height_max >= 0),
    speed_max REAL NOT NULL CHECK (speed_max >= 0),
    battery_min REAL NOT NULL CHECK (battery_min BETWEEN 0 AND 100)
) STRICT;

CREATE TABLE application (
    application_id TEXT PRIMARY KEY,
    aircraft_id TEXT NOT NULL REFERENCES aircraft,
    requester_id TEXT NOT NULL REFERENCES user_account,
    scenario_id TEXT NOT NULL REFERENCES scenario,
    status TEXT NOT NULL CHECK (status IN ('SUBMITTED', 'SCHEDULED', 'COMPLETED'))
) STRICT;

CREATE TABLE checklist_requirement (
    scenario_id TEXT NOT NULL REFERENCES scenario,
    document_type TEXT NOT NULL,
    PRIMARY KEY (scenario_id, document_type)
) STRICT;

CREATE TABLE document_check (
    application_id TEXT NOT NULL REFERENCES application,
    document_type TEXT NOT NULL,
    approved_by TEXT NOT NULL REFERENCES user_account,
    approved INTEGER NOT NULL CHECK (approved IN (0, 1)),
    expires_at TEXT,
    file_uri TEXT NOT NULL CHECK (length(trim(file_uri)) > 0),
    CHECK (approved = 0 OR expires_at IS NOT NULL),
    PRIMARY KEY (application_id, document_type)
) STRICT;

CREATE TABLE zone (
    zone_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    x_min REAL NOT NULL,
    x_max REAL NOT NULL,
    y_min REAL NOT NULL,
    y_max REAL NOT NULL,
    CHECK (x_min < x_max AND y_min < y_max)
) STRICT;

CREATE TABLE zone_neighbor (
    zone_a TEXT NOT NULL REFERENCES zone,
    zone_b TEXT NOT NULL REFERENCES zone,
    CHECK (zone_a < zone_b),
    PRIMARY KEY (zone_a, zone_b)
) STRICT;

CREATE TABLE test_run (
    test_id TEXT PRIMARY KEY,
    application_id TEXT NOT NULL REFERENCES application,
    zone_id TEXT NOT NULL REFERENCES zone,
    scheduled_by TEXT NOT NULL REFERENCES user_account,
    start_at TEXT NOT NULL,
    end_at TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('PLANNED', 'APPROVED', 'RUNNING', 'CANCELLED', 'COMPLETED')),
    started_by TEXT REFERENCES user_account,
    started_at TEXT,
    CHECK ((status IN ('RUNNING', 'COMPLETED') AND started_by IS NOT NULL AND started_at IS NOT NULL)
        OR (status IN ('PLANNED', 'APPROVED', 'CANCELLED') AND started_by IS NULL AND started_at IS NULL)),
    CHECK (start_at < end_at)
) STRICT;

CREATE TABLE telemetry_sample (
    test_id TEXT NOT NULL REFERENCES test_run,
    seq_no INTEGER NOT NULL CHECK (seq_no > 0),
    record_no INTEGER NOT NULL CHECK (record_no > 1),
    time_s REAL NOT NULL CHECK (time_s >= 0),
    x_m REAL NOT NULL,
    y_m REAL NOT NULL,
    height_m REAL NOT NULL CHECK (height_m >= 0),
    speed_m_s REAL NOT NULL CHECK (speed_m_s >= 0),
    battery_pct REAL NOT NULL CHECK (battery_pct BETWEEN 0 AND 100),
    PRIMARY KEY (test_id, seq_no),
    UNIQUE (test_id, time_s)
) STRICT;

CREATE TABLE violation (
    violation_id INTEGER PRIMARY KEY,
    test_id TEXT NOT NULL,
    seq_no INTEGER NOT NULL,
    code TEXT NOT NULL CHECK (code IN ('OUTSIDE_ZONE', 'HEIGHT_LIMIT', 'SPEED_LIMIT', 'LOW_BATTERY')),
    actual_value REAL NOT NULL,
    limit_value REAL NOT NULL,
    UNIQUE (test_id, seq_no, code),
    FOREIGN KEY (test_id, seq_no) REFERENCES telemetry_sample ON DELETE CASCADE
) STRICT;

CREATE TABLE protocol (
    protocol_id INTEGER PRIMARY KEY,
    test_id TEXT NOT NULL UNIQUE REFERENCES test_run,
    uploaded_by TEXT NOT NULL REFERENCES user_account,
    approved_by TEXT REFERENCES user_account,
    result TEXT NOT NULL CHECK (result IN ('PASSED', 'FAILED')),
    status TEXT NOT NULL CHECK (status IN ('DRAFT', 'APPROVED')),
    telemetry_sha256 TEXT NOT NULL CHECK (length(telemetry_sha256) = 64 AND telemetry_sha256 NOT GLOB '*[^0-9a-f]*'),
    source_csv BLOB NOT NULL CHECK (length(source_csv) > 0),
    limits_json TEXT NOT NULL,
    method TEXT NOT NULL,
    generated_at TEXT NOT NULL,
    approved_at TEXT,
    CHECK ((status = 'DRAFT' AND approved_by IS NULL AND approved_at IS NULL)
        OR (status = 'APPROVED' AND approved_by IS NOT NULL AND approved_at IS NOT NULL))
) STRICT;

CREATE INDEX test_run_application ON test_run (application_id);
CREATE INDEX test_run_active_interval ON test_run (start_at, end_at)
    WHERE status IN ('PLANNED', 'APPROVED', 'RUNNING');

PRAGMA user_version = 1;
