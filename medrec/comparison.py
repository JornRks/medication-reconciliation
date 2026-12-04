"""Comparison across records (FR11, FR05).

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
            " / ".join(other["names"])
            for other in groups
            if other is not group
            and difflib.SequenceMatcher(None, group["key"], other["key"]).ratio()
            >= POSSIBLE_MATCH_THRESHOLD
        ]
    return groups
