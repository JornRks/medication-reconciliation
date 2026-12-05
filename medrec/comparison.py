"""Comparison across records (FR11, FR05) and the absence check (FR06).

Groups a patient's medication entries by name and flags values that differ.
This only reads entries. It never changes a review status, and it never
decides which value is correct; the psychiatrist does.

Design decisions (see README):
- Names match if they are equal after ignoring capitalization, spaces, and
  hyphens. Anything else stays a separate group, so "ExampleMed ER" is never
  merged with "ExampleMed".
- Groups with similar names (difflib ratio >= 0.8) are flagged as a possible
  match but not merged.
- Rejected entries are left out. Accepted entries use the psychiatrist's
  corrected values; unreviewed entries use the extracted values.
- Dose, frequency, and status are compared ignoring spaces and
  capitalization. A missing value is not a conflict.
- FR06: a medication from an outside record that is not on the patient's
  own list is flagged for clarification. The practice's existing list is not
  checked. Without an extracted patient-provided list nothing is flagged,
  because every medication would look absent. A similar name on the patient
  list does not remove the flag; it is mentioned so the psychiatrist can decide.
"""

import difflib

from medrec import review

POSSIBLE_MATCH_THRESHOLD = 0.8
COMPARED_FIELDS = ("dose", "frequency", "status")


def name_key(name):
    return "".join(name.split()).casefold().replace("-", "")


def value_key(value):
    return "".join(value.split()).casefold()


def _row(entry):
    """The values to compare for one entry: corrected if accepted, extracted otherwise."""
    accepted = entry["review_status"] == "accepted"
    return {
        "entry_id": entry["entry_id"],
        "document_id": entry["document_id"],
        "original_filename": entry["original_filename"],
        "source_type": entry["source_type"],
        "document_date": entry["document_date"],
        "page_number": entry["page_number"],
        "review_status": entry["review_status"],
        "name": entry["final_name"] if accepted else entry["name"],
        "dose": entry["final_dose"] if accepted else entry["dose"],
        "frequency": entry["final_frequency"] if accepted else entry["frequency"],
        "status": entry["final_status"] if accepted else entry["reported_status"],
    }


def _conflicts(rows):
    conflicts = []
    for field in COMPARED_FIELDS:
        stated = [row for row in rows if row[field]]
        if len({value_key(row[field]) for row in stated}) > 1:
            one_document = len({row["document_id"] for row in stated}) == 1
            conflicts.append(
                {
                    "field": field,
                    "where": "within one document" if one_document else "across documents",
                    "values": [(row[field], row["document_id"]) for row in stated],
                }
            )
    return conflicts


def compare_entries(conn, token, patient_id):
    """Group one patient's entries by name and flag differences.

    Returns a list of groups, each with the original "names", its "entries"
    (oldest document date first), "conflicts", and "possible_matches".
    """
    entries = review.list_entries(conn, token, patient_id)  # checks login and role
    rows = [_row(e) for e in entries if e["review_status"] != "rejected"]

    by_name = {}
    for row in rows:
        if row["name"]:  # an entry without a name cannot be grouped
            by_name.setdefault(name_key(row["name"]), []).append(row)

    groups = []
    for key, members in sorted(by_name.items()):
        # Undated documents go last; the order never decides which value is current.
        members.sort(key=lambda row: (row["document_date"] is None, row["document_date"] or ""))
        groups.append(
            {
                "key": key,
                "names": sorted({row["name"] for row in members}),
                "entries": members,
                "conflicts": _conflicts(members),
            }
        )

    for group in groups:
        group["possible_matches"] = [
            " / ".join(other["names"]) for other in groups if _similar(group, other)
        ]
    return groups


def _similar(group, other):
    return (
        other is not group
        and difflib.SequenceMatcher(None, group["key"], other["key"]).ratio()
        >= POSSIBLE_MATCH_THRESHOLD
    )


def _has_source(group, source_type):
    return any(row["source_type"] == source_type for row in group["entries"])


def absent_from_patient_list(conn, token, patient_id):
    """FR06: medications in outside records that are not on the patient's list.

    Returns {"patient_list_extracted": bool, "flags": [...]}. Each flag has the
    medication "names", the outside "entries" it comes from, and any similar
    names that are on the patient list ("possible_matches_on_list").
    """
    groups = compare_entries(conn, token, patient_id)  # checks login and role
    patient_list_extracted = conn.execute(
        """
        SELECT 1 FROM extraction_runs r JOIN documents d ON d.document_id = r.document_id
        WHERE r.patient_id = ? AND r.status = 'succeeded'
          AND d.source_type = 'patient_provided_list'
        """,
        (patient_id,),
    ).fetchone() is not None
    if not patient_list_extracted:
        return {"patient_list_extracted": False, "flags": []}

    on_list = [g for g in groups if _has_source(g, "patient_provided_list")]
    flags = []
    for group in groups:
        if _has_source(group, "outside_record") and group not in on_list:
            flags.append(
                {
                    "names": group["names"],
                    "entries": [r for r in group["entries"] if r["source_type"] == "outside_record"],
                    "possible_matches_on_list": [
                        " / ".join(other["names"]) for other in on_list if _similar(group, other)
                    ],
                }
            )
    return {"patient_list_extracted": True, "flags": flags}
