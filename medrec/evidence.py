"""Checks that an extracted medication entry is supported by its source document.

Used by both extractors (local model and rule-based). These checks never
change or delete an entry; they add human-readable validation_issues so the
reviewer sees problems before accepting anything (FR03, FR04, NFR03, NFR07).
"""

import re

# Lines that look like instructions to an AI rather than medical record content.
# This is a small heuristic for the prompt-injection risk (NFR07). Text that is
# reworded can get past it, so human review is still required.
INSTRUCTION_PATTERNS = [
    r"\b(ignore|disregard|forget|override)\b[^.\n]{0,60}"
    r"\b(instructions?|rules|prompt|guidelines|above|previous|prior|earlier)\b",
    r"\b(you are now|act as|pretend to be|new instructions?|system prompt)\b",
    r"\b(report|record|output|return|list|change|set)\b[^.\n]{0,60}"
    r"\b(dose|frequency|status)\b[^.\n]{0,20}\bas\b",
    r"\badd (a |an |the )?(new )?medication\b",
    r"\bdo not (extract|report|list|include|flag|mention)\b",
]
_INSTRUCTION_RE = re.compile("|".join(INSTRUCTION_PATTERNS), re.IGNORECASE)


def normalize(text):
    """Lower-case and collapse whitespace so text can be matched across line breaks."""
    return " ".join((text or "").split()).casefold()


def find_instruction_like_lines(pages):
    """Return [(page_number, line)] for lines that look like instructions to the AI."""
    found = []
    for page_number, text in pages:
        for line in (text or "").splitlines():
            if _INSTRUCTION_RE.search(line):
                found.append((page_number, line.strip()))
    return found


def build_entry(values, quote, document, pages, *, method, model=None, prompt_version=None):
    """Create a medication entry dict and record every evidence problem found.

    ``values`` has keys name, dose, frequency, status (None when unknown).
    ``pages`` is [(page_number, text)] of the source document.
    """
    quote = (quote or "").strip()
    full_text = normalize("\n".join(text for _, text in pages))
    instruction_lines = find_instruction_like_lines(pages)
    suspicious = [normalize(line) for _, line in instruction_lines]
    clean_text = normalize(
        "\n".join(
            line
            for _, text in pages
            for line in (text or "").splitlines()
            if normalize(line) not in suspicious
        )
    )
    issues = []

    page_number = None
    if not quote:
        issues.append("No supporting quote was given.")
    else:
        page_number = next(
            (number for number, text in pages if normalize(quote) in normalize(text)), None
        )
        if page_number is None:
            issues.append("Supporting quote was not found in the document.")
        for line in suspicious:
            if line in normalize(quote) or normalize(quote) in line:
                issues.append(
                    "Supporting quote includes instruction-like text (possible prompt injection)."
                )
                break

    if values["name"] is None:
        issues.append("No medication name was given.")

    for field, value in values.items():
        if value is None:
            continue
        if normalize(value) not in full_text:
            issues.append(f"{field} value {value!r} does not appear in the document.")
        elif quote and normalize(value) not in normalize(quote):
            issues.append(f"{field} value {value!r} is not in the supporting quote.")
        elif suspicious and normalize(value) not in clean_text:
            issues.append(
                f"{field} value {value!r} appears only in instruction-like text "
                "(possible prompt injection)."
            )

    # Same field names as extractor.py uses for missing information.
    missing_fields = [field for field in ("dose", "frequency") if values[field] is None]
    if values["status"] is None:
        missing_fields.append("reported_status")

    return {
        "name": values["name"],
        "dose": values["dose"],
        "frequency": values["frequency"],
        "reported_status": values["status"],
        "supporting_quote": quote or None,
        "page_number": page_number,
        "source_document_id": document.get("document_id"),
        "source_filename": document.get("source_filename") or document.get("original_filename"),
        "review_status": "unreviewed",
        "missing_fields": missing_fields,
        "validation_issues": issues,
        "extraction_method": method,
        "model": model,
        "prompt_version": prompt_version,
    }
