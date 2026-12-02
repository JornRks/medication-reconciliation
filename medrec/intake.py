"""Document Intake and Document Store (FR01, FR10, NFR02).

Every public function takes a session token and checks it with
auth.require_user before touching patient data.
"""

import hashlib
import io
import logging
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path, PureWindowsPath

from pypdf import PdfReader

from medrec import auth

# The three inputs compared in step 5 of the Assignment 2 workflow.
SOURCE_TYPES = {
    "patient_provided_list": "Patient-provided list",
    "outside_record": "Outside record",
    "practice_existing_list": "Practice's existing medication list",
}

# FR01: only authorized staff submit records. Both roles may view them.
UPLOAD_ROLES = ("staff",)
VIEW_ROLES = ("staff", "psychiatrist")

AWAITING_EXTRACTION = "awaiting_extraction"
NOT_PROCESSED = "not_processed"

REPLACEMENT_NOTICE = (
    "Replacement needed: request a readable plain-text (.txt) file or "
    "text-based PDF from the source."
)

MAX_SOURCE_LENGTH = 200
MAX_FILENAME_LENGTH = 255

# pypdf logs noisy warnings for slightly malformed PDFs; failures are
# reported through processing_status instead.
logging.getLogger("pypdf").setLevel(logging.ERROR)


@dataclass
class ReadResult:
    file_type: str            # "text", "pdf", or "unsupported"
    pages: list = field(default_factory=list)   # text per page; page 1 = pages[0]
    failure_reason: str = None  # set when the document cannot be processed
    note: str = None            # non-fatal remark (e.g. some blank PDF pages)


def _read_text_file(data):
    if not data:
        return ReadResult("text", failure_reason="The file is empty.")
    if b"\x00" in data:
        return ReadResult("text", failure_reason="The file looks like binary data, not plain text.")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return ReadResult("text", failure_reason="The file is not readable UTF-8 plain text.")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if not text.strip():
        return ReadResult("text", failure_reason="The file contains no readable text.")
    return ReadResult("text", pages=[text])


def _read_pdf_file(data):
    if not data:
        return ReadResult("pdf", failure_reason="The file is empty.")
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            return ReadResult("pdf", failure_reason="The PDF is password-protected.")
        pages = [(page.extract_text() or "").replace("\r\n", "\n") for page in reader.pages]
    except Exception as error:  # pypdf raises many different error types
        return ReadResult(
            "pdf",
            failure_reason=f"The PDF could not be read ({type(error).__name__}).",
        )

    if not pages:
        return ReadResult("pdf", failure_reason="The PDF has no pages.")

    blank = [number for number, text in enumerate(pages, start=1) if not text.strip()]
    if len(blank) == len(pages):
        return ReadResult(
            "pdf",
            pages=pages,
            failure_reason=(
                "No extractable text was found. The PDF may be scanned or image-only; "
                "OCR is not supported in this prototype."
            ),
        )

    note = None
    if blank:
        note = f"Pages with no extractable text: {', '.join(map(str, blank))}."
    return ReadResult("pdf", pages=pages, note=note)


def read_document(filename, data):
    """Decide the file type and extract text per page. Never raises for bad files."""
    name = (filename or "").lower()
    if data[:5] == b"%PDF-" or name.endswith(".pdf"):
        return _read_pdf_file(data)
    if name.endswith(".txt"):
        return _read_text_file(data)
    return ReadResult(
        "unsupported",
        failure_reason="Unsupported file type. Only .txt files and text-based PDFs are accepted.",
    )


def _display_filename(filename):
    # Keep just the final name component for display. It is metadata only.
    name = PureWindowsPath(filename or "").name.strip() or "unnamed"
    return name[:MAX_FILENAME_LENGTH]


def _validate_document_date(document_date):
    if document_date in (None, ""):
        return None
    if isinstance(document_date, date):
        return document_date.isoformat()
    try:
        return date.fromisoformat(str(document_date).strip()).isoformat()
    except ValueError:
        raise ValueError("Document date must be in YYYY-MM-DD format.") from None


def _require_patient(conn, patient_id):
    row = conn.execute(
        "SELECT patient_id FROM patients WHERE patient_id = ?", (patient_id,)
    ).fetchone()
    if row is None:
        raise ValueError(f"Unknown patient: {patient_id!r}")


def list_patients(conn, token):
    auth.require_user(conn, token, VIEW_ROLES)
    rows = conn.execute(
        "SELECT patient_id, display_name, note FROM patients ORDER BY patient_id"
    ).fetchall()
    return [dict(row) for row in rows]


def submit_document(
    conn,
    token,
    storage_dir,
    *,
    patient_id,
    original_filename,
    data,
    source,
    source_type,
    document_date=None,
):
    """Store an uploaded document and return its saved record as a dict.

    Unreadable or unsupported files are still stored and recorded with
    processing_status 'not_processed' and a replacement notice (FR10).
    Invalid form input (unknown patient, blank source, ...) raises ValueError
    and nothing is stored.
    """
    user = auth.require_user(conn, token, UPLOAD_ROLES)

    _require_patient(conn, patient_id)
    source = (source or "").strip()
    if not source:
        raise ValueError("Source information is required (e.g. 'Patient intake form').")
    if len(source) > MAX_SOURCE_LENGTH:
        raise ValueError(f"Source must be at most {MAX_SOURCE_LENGTH} characters.")
    if source_type not in SOURCE_TYPES:
        raise ValueError(f"Source type must be one of: {', '.join(SOURCE_TYPES)}.")
    document_date = _validate_document_date(document_date)
    if not isinstance(data, (bytes, bytearray)):
        raise ValueError("File data must be bytes.")
    data = bytes(data)

    result = read_document(original_filename, data)
    if result.failure_reason:
        status, reason, replacement_needed = NOT_PROCESSED, result.failure_reason, 1
        pages_to_store = []
    else:
        status, reason, replacement_needed = AWAITING_EXTRACTION, result.note, 0
        pages_to_store = result.pages

    # The stored filename is generated by us; the uploaded name never
    # becomes part of a filesystem path.
    document_id = f"DOC-{uuid.uuid4().hex[:12].upper()}"
    extension = {"text": "txt", "pdf": "pdf"}.get(result.file_type, "bin")
    stored_filename = f"{document_id}.{extension}"

    storage_dir = Path(storage_dir)
    storage_dir.mkdir(parents=True, exist_ok=True)
    stored_path = storage_dir / stored_filename
    with open(stored_path, "xb") as handle:  # "x" refuses to overwrite
        handle.write(data)

    try:
        with conn:
            conn.execute(
                """
                INSERT INTO documents (
                    document_id, patient_id, original_filename, stored_filename,
                    file_type, file_size_bytes, sha256, source, source_type,
                    submitted_at, submitted_by, document_date, processing_status,
                    status_reason, replacement_needed, page_count
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    document_id,
                    patient_id,
                    _display_filename(original_filename),
                    stored_filename,
                    result.file_type,
                    len(data),
                    hashlib.sha256(data).hexdigest(),
                    source,
                    source_type,
                    datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    user.username,
                    document_date,
                    status,
                    reason,
                    replacement_needed,
                    len(result.pages),
                ),
            )
            conn.executemany(
                "INSERT INTO document_pages (document_id, page_number, text) VALUES (?, ?, ?)",
                [(document_id, number, text) for number, text in enumerate(pages_to_store, start=1)],
            )
    except Exception:
        stored_path.unlink(missing_ok=True)  # keep files and database consistent
        raise

    return get_document(conn, token, document_id, patient_id)


def _document_dict(row):
    document = dict(row)
    document["replacement_needed"] = bool(document["replacement_needed"])
    document["source_type_label"] = SOURCE_TYPES[document["source_type"]]
    document["notice"] = REPLACEMENT_NOTICE if document["replacement_needed"] else None
    return document


def list_documents(conn, token, patient_id):
    """All documents for one patient, newest first (including not_processed ones)."""
    auth.require_user(conn, token, VIEW_ROLES)
    _require_patient(conn, patient_id)
    rows = conn.execute(
        "SELECT * FROM documents WHERE patient_id = ? ORDER BY submitted_at DESC, rowid DESC",
        (patient_id,),
    ).fetchall()
    return [_document_dict(row) for row in rows]


def get_document(conn, token, document_id, patient_id):
    """One document with its page texts. The document must belong to patient_id."""
    auth.require_user(conn, token, VIEW_ROLES)
    row = conn.execute(
        "SELECT * FROM documents WHERE document_id = ? AND patient_id = ?",
        (document_id, patient_id),
    ).fetchone()
    if row is None:
        raise LookupError("Document not found for this patient.")

    document = _document_dict(row)
    pages = conn.execute(
        "SELECT page_number, text FROM document_pages WHERE document_id = ? ORDER BY page_number",
        (document_id,),
    ).fetchall()
    document["pages"] = [dict(page) for page in pages]
    return document


def read_original_bytes(conn, token, storage_dir, document_id, patient_id):
    """Return the original uploaded bytes after the same access checks."""
    document = get_document(conn, token, document_id, patient_id)
    return (Path(storage_dir) / document["stored_filename"]).read_bytes()
