"""SQLite connection, schema, and synthetic patient seed data."""

import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS patients (
    patient_id   TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    note         TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS documents (
    document_id        TEXT PRIMARY KEY,
    patient_id         TEXT NOT NULL REFERENCES patients(patient_id),
    original_filename  TEXT NOT NULL,   -- shown to users only, never used as a path
    stored_filename    TEXT NOT NULL UNIQUE,
    file_type          TEXT NOT NULL CHECK (file_type IN ('text', 'pdf', 'unsupported')),
    file_size_bytes    INTEGER NOT NULL,
    sha256             TEXT NOT NULL,
    source             TEXT NOT NULL,
    source_type        TEXT NOT NULL
                       CHECK (source_type IN ('patient_provided_list', 'outside_record',
                                              'practice_existing_list')),
    submitted_at       TEXT NOT NULL,   -- UTC ISO-8601
    submitted_by       TEXT NOT NULL,
    document_date      TEXT,            -- optional YYYY-MM-DD
    processing_status  TEXT NOT NULL
                       CHECK (processing_status IN ('awaiting_extraction', 'not_processed')),
    status_reason      TEXT,
    replacement_needed INTEGER NOT NULL DEFAULT 0,
    page_count         INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_documents_patient ON documents(patient_id);

-- Extracted text, one row per page, so later medication extraction can cite
-- "document X, page N". Plain-text files are stored as page 1.
CREATE TABLE IF NOT EXISTS document_pages (
    document_id TEXT NOT NULL REFERENCES documents(document_id),
    page_number INTEGER NOT NULL,
    text        TEXT NOT NULL,
    PRIMARY KEY (document_id, page_number)
);

-- One row per extraction attempt, including failures (NFR10, error table).
CREATE TABLE IF NOT EXISTS extraction_runs (
    run_id         TEXT PRIMARY KEY,
    document_id    TEXT NOT NULL REFERENCES documents(document_id),
    patient_id     TEXT NOT NULL REFERENCES patients(patient_id),
    method         TEXT NOT NULL CHECK (method IN ('ollama', 'rule_based')),
    model          TEXT,
    prompt_version TEXT,
    requested_by   TEXT NOT NULL,
    started_at     TEXT NOT NULL,
    finished_at    TEXT NOT NULL,
    status         TEXT NOT NULL CHECK (status IN ('succeeded', 'failed')),
    error          TEXT,
    entry_count    INTEGER NOT NULL DEFAULT 0,
    warnings       TEXT NOT NULL DEFAULT '[]'  -- JSON list, e.g. instruction-like lines
);

-- At most one successful extraction per document, so clicking "Extract"
-- again or a Streamlit rerun cannot create duplicate entries.
CREATE UNIQUE INDEX IF NOT EXISTS idx_one_successful_run_per_document
    ON extraction_runs(document_id) WHERE status = 'succeeded';

-- Medication Fact Store. Extracted values are never overwritten; the
-- reviewer's confirmed (possibly corrected) values go in the final_* columns.
CREATE TABLE IF NOT EXISTS medication_entries (
    entry_id          TEXT PRIMARY KEY,
    run_id            TEXT NOT NULL REFERENCES extraction_runs(run_id),
    document_id       TEXT NOT NULL REFERENCES documents(document_id),
    patient_id        TEXT NOT NULL REFERENCES patients(patient_id),
    name              TEXT,
    dose              TEXT,
    frequency         TEXT,
    reported_status   TEXT,
    supporting_quote  TEXT,
    page_number       INTEGER,
    missing_fields    TEXT NOT NULL,   -- JSON list
    validation_issues TEXT NOT NULL,   -- JSON list
    review_status     TEXT NOT NULL DEFAULT 'unreviewed'
                      CHECK (review_status IN ('unreviewed', 'accepted', 'rejected')),
    final_name        TEXT,
    final_dose        TEXT,
    final_frequency   TEXT,
    final_status      TEXT,
    corrected         INTEGER NOT NULL DEFAULT 0,
    reviewed_by       TEXT,
    reviewed_at       TEXT,
    review_note       TEXT,
    created_at        TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_entries_patient ON medication_entries(patient_id);

CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    username   TEXT NOT NULL,
    role       TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);
"""

# Clearly fictional patients. No real patient data is used anywhere.
SYNTHETIC_PATIENTS = [
    ("DEMO-001", "Synthetic Patient A", "Fictional test patient"),
    ("DEMO-002", "Synthetic Patient B", "Fictional test patient"),
    ("DEMO-003", "Synthetic Patient C", "Fictional test patient"),
]


def connect(db_path):
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(conn):
    with conn:
        conn.executescript(SCHEMA)
        conn.executemany(
            "INSERT OR IGNORE INTO patients (patient_id, display_name, note) VALUES (?, ?, ?)",
            SYNTHETIC_PATIENTS,
        )
