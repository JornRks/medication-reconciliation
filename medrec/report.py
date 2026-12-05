"""Report Service: the medication-review report (FR09).

Design decisions (see README):
- The report is built from saved data each time it is requested. Nothing is
  stored, so it is never out of date. It carries a report ID, the generation
  time, and TEMPLATE_VERSION (NFR10).
- Staff and the psychiatrist can both generate it. It only reads data.
- It has fixed sections in a fixed order (NFR05). An empty section still shows
  its heading with "None.".
- Only accepted entries are listed as accepted. Unreviewed entries are listed
  separately and never as accepted (NFR04).
"""

import uuid
from datetime import datetime, timezone

from medrec import auth, comparison, extraction, intake, review

TEMPLATE_VERSION = "report-v1"

SECTION_TITLES = (
    "1. Patient",
    "2. Documents processed",
    "3. Accepted medications",
    "4. Entries waiting for review",
    "5. Open issues",
)


def _value(value):
    return value or "not provided"


def _time(value):
    """Stored times are UTC ISO strings; show them as e.g. 2026-12-04 21:15:02 UTC."""
    return value.replace("T", " ").replace("+00:00", "") + " UTC"


def _source(entry):
    return f"{entry['document_id']} ({entry['original_filename']}), page {entry['page_number'] or 'unknown'}"


def _documents_section(conn, token, patient_id):
    extracted = extraction.extracted_document_ids(conn, token, patient_id)
    lines = []
    for document in reversed(intake.list_documents(conn, token, patient_id)):  # oldest first
        status = "extracted" if document["document_id"] in extracted else document["processing_status"]
        lines.append(
            f"- {document['document_id']} {document['original_filename']} | "
            f"{document['source_type_label']} | {document['source']} | "
            f"document date {_value(document['document_date'])} | {status}"
        )
        if document["notice"]:
            lines.append(f"  {document['status_reason']} {document['notice']}")
    return lines


def _accepted_section(entries):
    lines = []
    for entry in entries:
        if entry["review_status"] == "accepted":
            lines.append(
                f"- {entry['final_name']}: dose {_value(entry['final_dose'])}, frequency "
                f"{_value(entry['final_frequency'])}, status {_value(entry['final_status'])}"
            )
            lines.append(f"  Source: {_source(entry)}")
            lines.append(f"  Accepted by {entry['reviewed_by']} at {_time(entry['reviewed_at'])}")
            if entry["corrected"]:
                lines.append(
                    f"  Corrected. Originally extracted: {_value(entry['name'])}, dose "
                    f"{_value(entry['dose'])}, frequency {_value(entry['frequency'])}, "
                    f"status {_value(entry['reported_status'])}"
                )
    rejected = [entry for entry in entries if entry["review_status"] == "rejected"]
    if rejected:
        lines.append("Rejected by the psychiatrist (not part of the list):")
        lines.extend(f"- {_value(entry['name'])} from {_source(entry)}" for entry in rejected)
    return lines


def _unreviewed_section(entries):
    lines = []
    for entry in entries:
        if entry["review_status"] == "unreviewed":
            lines.append(
                f"- {_value(entry['name'])}: dose {_value(entry['dose'])}, frequency "
                f"{_value(entry['frequency'])}, status {_value(entry['reported_status'])}"
            )
            lines.append(f"  Source: {_source(entry)}")
            if entry["validation_issues"]:
                lines.append(f"  Validation issues: {len(entry['validation_issues'])}")
    return lines


def _open_issues_section(conn, token, patient_id):
    lines = []
    for group in comparison.compare_entries(conn, token, patient_id):
        name = " / ".join(group["names"])
        for conflict in group["conflicts"]:
            values = ", ".join(f"{value} ({document_id})" for value, document_id in conflict["values"])
            lines.append(f"- {name}: {conflict['field']} differs {conflict['where']}: {values}")
        for other in group["possible_matches"]:
            lines.append(f"- {name}: possible match with {other}, not merged")
    absence = comparison.absent_from_patient_list(conn, token, patient_id)
    if not absence["patient_list_extracted"]:
        lines.append("- No patient-provided list extracted, so missing medications were not checked.")
    for flag in absence["flags"]:
        sources = ", ".join(row["document_id"] for row in flag["entries"])
        lines.append(
            f"- {' / '.join(flag['names'])}: in an outside record ({sources}) but not on the "
            "patient's list. Needs clarification; this does not mean the patient takes it."
        )
    return lines


def generate_report(conn, token, patient_id):
    """Build the report for one patient. Returns its ID, time, template version, and text."""
    user = auth.require_user(conn, token, intake.VIEW_ROLES)
    entries = review.list_entries(conn, token, patient_id)
    report_id = f"RPT-{uuid.uuid4().hex[:12].upper()}"
    generated_at = datetime.now(timezone.utc).isoformat(timespec="seconds")

    sections = {
        SECTION_TITLES[0]: [
            f"Patient ID: {patient_id}",
            f"Report ID: {report_id}",
            f"Generated: {_time(generated_at)} by {user.username}",
            f"Template: {TEMPLATE_VERSION}",
        ],
        SECTION_TITLES[1]: _documents_section(conn, token, patient_id),
        SECTION_TITLES[2]: _accepted_section(entries),
        SECTION_TITLES[3]: _unreviewed_section(entries),
        SECTION_TITLES[4]: _open_issues_section(conn, token, patient_id),
    }

    lines = [
        "MEDICATION-REVIEW REPORT",
        "Synthetic data only. Not a prescription or treatment recommendation.",
    ]
    for title, body in sections.items():
        lines += ["", title, *(body or ["None."])]
    return {
        "report_id": report_id,
        "generated_at": generated_at,
        "template_version": TEMPLATE_VERSION,
        "text": "\n".join(lines) + "\n",
    }
