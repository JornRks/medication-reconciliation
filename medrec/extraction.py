"""AI Extraction step: run an extractor on a stored document and save the results.

Two extractors are available:
- "ollama":     the local model in ollama_extractor.py
- "rule_based": the original extractor.py (reads "Medication:/Dose:/..." lines)

Every attempt is recorded in extraction_runs, including failures. Entries are
saved as unreviewed in medication_entries. A document can have only one
successful extraction, so repeated clicks or reruns cannot create duplicates.
"""

import json
import sqlite3
import uuid
from datetime import datetime, timezone

import requests

from extractor import extract_medication
from medrec import auth, intake
from medrec.evidence import build_entry, find_instruction_like_lines
from ollama_extractor import (
    DEFAULT_MODEL,
    DEFAULT_OLLAMA_URL,
    PROMPT_VERSION,
    ExtractionError,
    extract_medications_with_ollama,
)

METHODS = {
    "ollama": "Local model (Ollama)",
    "rule_based": "Rule-based (extractor.py)",
}
EXTRACT_ROLES = ("staff", "psychiatrist")


class AlreadyExtracted(ValueError):
    """The document already has a successful extraction run."""


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _pages(document):
    return [(page["page_number"], page["text"]) for page in document["pages"]]


def extract_with_rules(document):
    """Run the original rule-based extractor once per "Medication:" block.

    extractor.py handles one medication per text, so each page is split into
    blocks that start at a "Medication: <name>" line and end at a blank line
    or the next medication. The block text is the supporting quote.
    """
    entries = []
    for page_number, text in _pages(document):
        blocks, current = [], None
        for line in text.splitlines():
            label, _, value = line.partition(":")
            if label.strip() == "Medication" and value.strip():
                current = [line]
                blocks.append(current)
            elif not line.strip():
                current = None
            elif current is not None:
                current.append(line)

        for block in blocks:
            quote = "\n".join(block)
            found = extract_medication(
                {
                    "document_id": document["document_id"],
                    "source_filename": document["original_filename"],
                    "original_text": quote,
                }
            )
            values = {
                "name": found["name"],
                "dose": found["dose"],
                "frequency": found["frequency"],
                "status": found["reported_status"],
            }
            entries.append(
                build_entry(values, quote, document, _pages(document), method="rule_based")
            )
    return entries


def successful_run(conn, document_id):
    row = conn.execute(
        "SELECT * FROM extraction_runs WHERE document_id = ? AND status = 'succeeded'",
        (document_id,),
    ).fetchone()
    return _run_dict(row) if row else None


def _run_dict(row):
    run = dict(row)
    run["warnings"] = json.loads(run["warnings"])
    return run


def run_extraction(
    conn,
    token,
    document_id,
    patient_id,
    *,
    method,
    ollama_model=DEFAULT_MODEL,
    ollama_url=DEFAULT_OLLAMA_URL,
    post=requests.post,
):
    """Extract medications from one document and save them as unreviewed.

    Returns the saved run. Raises ExtractionError (after recording a failed
    run) if the extractor fails, and AlreadyExtracted if the document was
    already extracted successfully.
    """
    user = auth.require_user(conn, token, EXTRACT_ROLES)
    if method not in METHODS:
        raise ValueError(f"Unknown extraction method: {method!r}")

    document = intake.get_document(conn, token, document_id, patient_id)  # also checks patient
    if document["processing_status"] != intake.AWAITING_EXTRACTION:
        raise ValueError("This document was not processed and needs a replacement before extraction.")
    if successful_run(conn, document_id):
        raise AlreadyExtracted("This document has already been extracted.")

    run = {
        "run_id": f"RUN-{uuid.uuid4().hex[:12].upper()}",
        "document_id": document_id,
        "patient_id": patient_id,
        "method": method,
        "model": ollama_model if method == "ollama" else None,
        "prompt_version": PROMPT_VERSION if method == "ollama" else None,
        "requested_by": user.username,
        "started_at": _now(),
        "warnings": [
            f"Page {number}: {line}" for number, line in find_instruction_like_lines(_pages(document))
        ],
    }

    try:
        if method == "ollama":
            entries = extract_medications_with_ollama(document, ollama_model, ollama_url, post)
        else:
            entries = extract_with_rules(document)
    except ExtractionError as error:
        _save_run(conn, run, status="failed", error=str(error), entries=[])
        raise

    try:
        _save_run(conn, run, status="succeeded", error=None, entries=entries)
    except sqlite3.IntegrityError:
        # Another request finished first; the unique index kept us from duplicating it.
        raise AlreadyExtracted("This document has already been extracted.") from None
    return successful_run(conn, document_id)


def _save_run(conn, run, *, status, error, entries):
    with conn:
        conn.execute(
            """
            INSERT INTO extraction_runs (
                run_id, document_id, patient_id, method, model, prompt_version,
                requested_by, started_at, finished_at, status, error, entry_count, warnings
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run["run_id"], run["document_id"], run["patient_id"], run["method"],
                run["model"], run["prompt_version"], run["requested_by"], run["started_at"],
                _now(), status, error, len(entries), json.dumps(run["warnings"]),
            ),
        )
        conn.executemany(
            """
            INSERT INTO medication_entries (
                entry_id, run_id, document_id, patient_id, name, dose, frequency,
                reported_status, supporting_quote, page_number, missing_fields,
                validation_issues, review_status, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'unreviewed', ?)
            """,
            [
                (
                    f"MED-{uuid.uuid4().hex[:12].upper()}", run["run_id"], run["document_id"],
                    run["patient_id"], entry["name"], entry["dose"], entry["frequency"],
                    entry["reported_status"], entry["supporting_quote"], entry["page_number"],
                    json.dumps(entry["missing_fields"]), json.dumps(entry["validation_issues"]),
                    _now(),
                )
                for entry in entries
            ],
        )


def list_runs(conn, token, patient_id, document_id=None):
    """Extraction attempts for a patient (optionally one document), newest first."""
    auth.require_user(conn, token, intake.VIEW_ROLES)
    sql = "SELECT * FROM extraction_runs WHERE patient_id = ?"
    params = [patient_id]
    if document_id:
        sql += " AND document_id = ?"
        params.append(document_id)
    rows = conn.execute(sql + " ORDER BY started_at DESC, rowid DESC", params).fetchall()
    return [_run_dict(row) for row in rows]


def extracted_document_ids(conn, token, patient_id):
    """IDs of a patient's documents with a successful extraction.

    The stored processing_status stays awaiting_extraction; this is how the
    UI and the report tell that a document was extracted.
    """
    return {run["document_id"] for run in list_runs(conn, token, patient_id) if run["status"] == "succeeded"}
