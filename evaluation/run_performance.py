"""Timing check for NFR06.

NFR06: a package of up to four text-based documents, at most 15 pages in
total, must be processed within 60 seconds, from completed upload to
displayed extraction results and discrepancy flags.

"""

import argparse
import json
import platform
import shutil
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from medrec import auth, comparison, db, extraction, intake  # noqa: E402
from ollama_extractor import DEFAULT_MODEL, PROMPT_VERSION  # noqa: E402
from tests.synthetic_pdf import build_text_pdf  # noqa: E402

HERE = Path(__file__).resolve().parent
TARGET_SECONDS = 60
PATIENT_ID = "DEMO-001"

# (medication, dose, frequency, status) for each page of each document.
# Pages without medications are ordinary note text, as in real records.
PACKAGE = [
    {
        "file": "nfr06_patient_list.pdf",
        "source": "Patient intake form",
        "source_type": "patient_provided_list",
        "date": "2026-11-20",
        "pages": [
            [("ExampleMed", "10 mg", "Once daily", "Current")],
            [("SampleTab", None, "Twice daily", "Current")],
            [("MockZolam", "0.5 mg", "As needed", "Current")],
            [],
        ],
    },
    {
        "file": "nfr06_outside_record_a.pdf",
        "source": "Example Clinic",
        "source_type": "outside_record",
        "date": "2026-10-02",
        "pages": [
            [],
            [("ExampleMed", "20 mg", "Once daily", "Active")],
            [("DemoCalm", "5 mg", "At bedtime", "Active")],
            [],
        ],
    },
    {
        "file": "nfr06_outside_record_b.pdf",
        "source": "Sample Hospital discharge summary",
        "source_type": "outside_record",
        "date": "2026-09-14",
        "pages": [
            [],
            [("TestaZine", "50 mg", "Once daily", "Discontinued")],
            [("SampleTab", "25 mg", "Twice daily", "Active")],
            [],
        ],
    },
    {
        "file": "nfr06_practice_list.pdf",
        "source": "Practice medication list",
        "source_type": "practice_existing_list",
        "date": "2026-08-30",
        "pages": [
            [("ExampleMed", "10 mg", "Once daily", "Active")],
            [("MockZolam", "0.5 mg", "As needed", "Active")],
            [],
        ],
    },
]

NOTE_LINES = [
    "Patient seen for routine follow-up. Mood described as stable over the last month.",
    "Sleep reported as about seven hours per night with occasional early waking.",
    "No new medical problems reported since the last visit.",
    "Appetite normal. No recent hospital visits reported by the patient.",
    "Patient reports attending weekly therapy sessions as planned.",
    "Vital signs within normal limits at today's visit.",
    "Patient asked about refill timing; staff to confirm with the pharmacy.",
    "Plan discussed with the patient, who agreed to return in four weeks.",
]


def page_text(document, page_number, medications):
    lines = [
        "SYNTHETIC TEST RECORD - NOT A REAL PATIENT",
        f"{document['source']} - page {page_number}",
        "",
    ]
    lines += NOTE_LINES[:4]
    for name, dose, frequency, status in medications:
        lines += ["", f"Medication: {name}"]
        if dose:
            lines.append(f"Dose: {dose}")
        lines += [f"Frequency: {frequency}", f"Status: {status}"]
    lines += [""] + NOTE_LINES[4:]
    return "\n".join(lines)


def build_package():
    """Write the PDFs and return [(document, pdf bytes, expected medication names)]."""
    built = []
    for document in PACKAGE:
        pages = [page_text(document, n, meds) for n, meds in enumerate(document["pages"], start=1)]
        data = build_text_pdf(pages)
        (HERE / "records" / document["file"]).write_bytes(data)
        expected = [med[0] for meds in document["pages"] for med in meds]
        built.append((document, data, expected))
    return built


def run_trial(package):
    temp_dir = Path(tempfile.mkdtemp(prefix="medrec-nfr06-"))
    conn = db.connect(temp_dir / "medrec.db")
    try:
        db.init_db(conn)
        accounts = {"staff_timing": {"role": "staff", "password_hash": auth.hash_password("timing", iterations=1000)}}
        token = auth.login(conn, accounts, "staff_timing", "timing")

        start = time.perf_counter()
        documents = []
        for document, data, expected in package:
            saved = intake.submit_document(
                conn, token, temp_dir / "uploads",
                patient_id=PATIENT_ID, original_filename=document["file"], data=data,
                source=document["source"], source_type=document["source_type"],
                document_date=document["date"],
            )
            documents.append((document, saved, expected))

        per_document = []
        for document, saved, expected in documents:
            doc_start = time.perf_counter()
            run = extraction.run_extraction(conn, token, saved["document_id"], PATIENT_ID, method="ollama")
            names = [row["name"] for row in conn.execute(
                "SELECT name FROM medication_entries WHERE run_id = ?", (run["run_id"],))]
            per_document.append({
                "file": document["file"],
                "pages": saved["page_count"],
                "seconds": round(time.perf_counter() - doc_start, 2),
                "expected": expected,
                "extracted": names,
                "missing": [name for name in expected if name not in names],
            })

        groups = comparison.compare_entries(conn, token, PATIENT_ID)
        absent = comparison.absent_from_patient_list(conn, token, PATIENT_ID)
        total = round(time.perf_counter() - start, 2)
        flagged = sum(1 for group in groups if group["conflicts"] or group["possible_matches"])
        return {
            "total_seconds": total,
            "within_target": total <= TARGET_SECONDS,
            "pages": sum(item["pages"] for item in per_document),
            "documents": per_document,
            "flagged_groups": flagged,
            "absent_from_patient_list": len(absent),
        }
    finally:
        conn.close()
        shutil.rmtree(temp_dir, ignore_errors=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--trials", type=int, default=10)
    args = parser.parse_args()

    package = build_package()
    print(f"Package: {len(package)} documents, "
          f"{sum(len(d['pages']) for d in PACKAGE)} pages. Running {args.trials} trial(s)...")

    trials = []
    for number in range(1, args.trials + 1):
        result = run_trial(package)
        result["trial"] = number
        trials.append(result)
        missing = sum(len(d["missing"]) for d in result["documents"])
        print(f"Trial {number}: {result['total_seconds']} s "
              f"({'within' if result['within_target'] else 'OVER'} {TARGET_SECONDS} s), "
              f"{missing} expected medication(s) missing")

    times = [t["total_seconds"] for t in trials]
    summary = {
        "requirement": "NFR06",
        "run_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "model": DEFAULT_MODEL,
        "prompt_version": PROMPT_VERSION,
        "machine": platform.platform(),
        "target_seconds": TARGET_SECONDS,
        "trials_within_target": sum(t["within_target"] for t in trials),
        "min_seconds": min(times),
        "max_seconds": max(times),
        "mean_seconds": round(sum(times) / len(times), 2),
        "measured": "upload, extraction of all documents, and comparison; not Streamlit drawing",
        "trials": trials,
    }

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M")
    out = HERE / "results" / f"{stamp}_nfr06_timing.json"
    out.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(f"\n{summary['trials_within_target']}/{len(trials)} trials within {TARGET_SECONDS} s; "
          f"min {summary['min_seconds']} s, mean {summary['mean_seconds']} s, max {summary['max_seconds']} s")
    print(f"Saved {out.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
