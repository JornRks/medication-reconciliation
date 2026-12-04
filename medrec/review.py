"""Human Review step: the psychiatrist accepts (optionally corrected) or rejects entries.

Only accepted entries appear in the finalized medication list. Extracted
values are kept unchanged; the reviewer's confirmed values are stored
separately with the reviewer and time (FR07, NFR04, NFR08, NFR09).
"""

import json
from datetime import datetime, timezone

from medrec import auth, intake

REVIEW_ROLES = ("psychiatrist",)  # NFR08: only the psychiatrist approves clinical information
FIELDS = (  # (extracted column, final column, label)
    ("name", "final_name", "Name"),
    ("dose", "final_dose", "Dose"),
    ("frequency", "final_frequency", "Frequency"),
    ("reported_status", "final_status", "Status"),
)


def _entry_dict(row):
    entry = dict(row)
    entry["missing_fields"] = json.loads(entry["missing_fields"])
    entry["validation_issues"] = json.loads(entry["validation_issues"])
    entry["corrected"] = bool(entry["corrected"])
    return entry


def list_entries(conn, token, patient_id, review_status=None):
    """Entries for one patient with their source document, oldest first."""
    auth.require_user(conn, token, intake.VIEW_ROLES)
    sql = """
        SELECT e.*, d.original_filename, d.source, d.source_type, d.document_date,
               r.method, r.model, r.prompt_version
        FROM medication_entries e
        JOIN documents d ON d.document_id = e.document_id
        JOIN extraction_runs r ON r.run_id = e.run_id
        WHERE e.patient_id = ?
    """
    params = [patient_id]
    if review_status:
        sql += " AND e.review_status = ?"
        params.append(review_status)
    rows = conn.execute(sql + " ORDER BY e.created_at, e.rowid", params).fetchall()
    return [_entry_dict(row) for row in rows]


def finalized_list(conn, token, patient_id):
    """Only entries a psychiatrist explicitly accepted."""
    return list_entries(conn, token, patient_id, review_status="accepted")


def _clean(value):
    value = (value or "").strip()
    return value or None


def _get_unreviewed(conn, entry_id, patient_id):
    row = conn.execute(
        "SELECT * FROM medication_entries WHERE entry_id = ? AND patient_id = ?",
        (entry_id, patient_id),
    ).fetchone()
    if row is None:
        raise LookupError("Medication entry not found for this patient.")
    if row["review_status"] != "unreviewed":
        raise ValueError(f"This entry was already {row['review_status']}.")
    return _entry_dict(row)


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def accept_entry(
    conn,
    token,
    entry_id,
    patient_id,
    *,
    name,
    dose,
    frequency,
    reported_status,
    acknowledge_issues=False,
    note=None,
):
    """Accept an entry with the reviewer's confirmed values (which may be corrections)."""
    user = auth.require_user(conn, token, REVIEW_ROLES)
    entry = _get_unreviewed(conn, entry_id, patient_id)

    final = {
        "final_name": _clean(name),
        "final_dose": _clean(dose),
        "final_frequency": _clean(frequency),
        "final_status": _clean(reported_status),
    }
    if final["final_name"] is None:
        raise ValueError("A medication name is required to accept an entry.")
    if entry["validation_issues"] and not acknowledge_issues:
        raise ValueError(
            "This entry has validation issues. Check them against the source and confirm before accepting."
        )
    corrected = any(entry[original] != final[final_col] for original, final_col, _ in FIELDS)

    with conn:
        cursor = conn.execute(
            """
            UPDATE medication_entries
            SET review_status = 'accepted', final_name = ?, final_dose = ?, final_frequency = ?,
                final_status = ?, corrected = ?, reviewed_by = ?, reviewed_at = ?, review_note = ?
            WHERE entry_id = ? AND review_status = 'unreviewed'
            """,
            (
                final["final_name"], final["final_dose"], final["final_frequency"],
                final["final_status"], int(corrected), user.username, _now(), _clean(note), entry_id,
            ),
        )
    if cursor.rowcount != 1:  # someone else reviewed it in the meantime
        raise ValueError("This entry was already reviewed.")


def reject_entry(conn, token, entry_id, patient_id, note=None):
    user = auth.require_user(conn, token, REVIEW_ROLES)
    _get_unreviewed(conn, entry_id, patient_id)
    with conn:
        cursor = conn.execute(
            """
            UPDATE medication_entries
            SET review_status = 'rejected', reviewed_by = ?, reviewed_at = ?, review_note = ?
            WHERE entry_id = ? AND review_status = 'unreviewed'
            """,
            (user.username, _now(), _clean(note), entry_id),
        )
    if cursor.rowcount != 1:
        raise ValueError("This entry was already reviewed.")
