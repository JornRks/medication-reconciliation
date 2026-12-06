# AI-Assisted Medication Reconciliation for Psychiatric Practices

CEN4010 Final Project prototype by Jorn Rutkis.
Repository: https://github.com/JornRks/medication-reconciliation

Psychiatric practices have to build a patient's medication history from patient lists and
outside records that are often incomplete or don't agree. In this prototype, staff upload
records, a local AI model pulls out each medication with the page and quote it came from,
the system flags gaps and differences between records, and the psychiatrist accepts,
corrects, or rejects every entry.

> **Student prototype. Synthetic data only.** Do not use real patient information. It has
> not been assessed for HIPAA compliance and must not be used for clinical care.

## Architecture

```mermaid
flowchart TB
    AuthorizedStaff["Authorized Staff"]
    LocalModel["Local model<br>Ollama · qwen3:8b"]

 subgraph MedReviewSystem["Medication Review System — role-based access"]
    direction TB
        DocIntake["Document Intake"]
        DocStore[("Document Store")]
        AIExtraction["AI Extraction<br>+ evidence checks"]
        MedFactStore[("Medication Fact Store")]
        HumanReview["Human Review Workbench<br>+ comparison flags"]
        ReportService["Report Service"]
  end

    MedReport["Medication-Review Report"]
    Psychiatrist["Psychiatrist"]

    AuthorizedStaff -- Upload records --> DocIntake
    DocIntake -- Documents and<br>metadata --> DocStore
    DocStore -- Original sources --> HumanReview
    DocStore -- Page text --> AIExtraction
    LocalModel <-- Text / entries --> AIExtraction
    AIExtraction -- Entries, quotes,<br>and flags --> MedFactStore
    MedFactStore <-- Entries /<br>decisions --> HumanReview
    MedFactStore -- Entries and<br>review status ---> ReportService
    HumanReview <-- Accept, correct,<br>or reject --> Psychiatrist
    HumanReview -- Generate report --> ReportService
    ReportService -- Formatted report --> MedReport
```

Everything runs on one computer. Ollama is a separate program, so it sits outside the
system box. Data is kept in `instance/medrec.db` (SQLite) and `instance/uploads/`.

| Component | Code |
|---|---|
| Document Intake and Document Store | `medrec/intake.py` |
| AI Extraction + evidence checks | `medrec/extraction.py`, `ollama_extractor.py`, `medrec/evidence.py`, `extractor.py` (rule-based) |
| Medication Fact Store, schema | `medrec/db.py` |
| Human Review Workbench + comparison | `app.py` (Streamlit), `medrec/review.py`, `medrec/comparison.py` |
| Report Service | `medrec/report.py` |
| Login and roles (checked on every action) | `medrec/auth.py`, `medrec/config.py` |

## What works

| Feature | Requirement |
|---|---|
| Separate staff and psychiatrist logins. Every action checks the login and role. | NFR02 |
| Staff upload `.txt` or text-based PDF files for one of three synthetic patients, with a source, source type, and optional date. Unreadable files are kept as "not processed" with a replacement notice. | FR01, FR10 |
| The local model extracts each medication with its page and supporting quote. Missing values stay empty. Each run records the model and prompt version. | FR02–FR04, NFR03, NFR10 |
| Evidence checks flag quotes or values not found in the document and instruction-like text. | NFR03, NFR07 |
| Comparison groups the same medication across records and flags different doses, frequencies, or statuses, similar names, and medications missing from the patient list. It never decides which value is correct. | FR05, FR06, FR11 |
| Only the psychiatrist can accept (with corrections) or reject an entry. Original values are kept. Flagged entries need a checkbox first. | FR07, NFR04, NFR08, NFR09 |
| Either role can generate a report with five fixed sections and download it as `.txt`. | FR09, NFR05 |

**Not built yet:** follow-up questions (FR08), the "unresolved" review status (FR07, NFR04),
and OCR.

## Setup (Windows PowerShell)

You need Python 3.12 or newer (tested with 3.14.6) and [Ollama](https://ollama.com) with the
model pulled (`ollama pull qwen3:8b`, tested with Ollama 0.40.19). Without Ollama, the
rule-based extractor still works. Run these from the project folder:

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
.venv\Scripts\python.exe scripts\make_password_hash.py   # run once for staff, once for the psychiatrist
notepad .env                                              # paste each hash over "replace-with-generated-hash"
```

Only the hashes go in `.env`, which Git ignores. To use a different model or Ollama address,
set `MEDREC_OLLAMA_MODEL` or `MEDREC_OLLAMA_URL` in `.env`.

## Run

Make sure Ollama is running (open it from the Start menu), then:

```powershell
.venv\Scripts\python.exe -m streamlit run app.py
```

The app opens at http://localhost:8501. To start over with an empty database, stop the app
and delete the `instance` folder.

### Demonstration path

1. Log in as **staff**, select `DEMO-001`, and upload `samples/demo001_patient_list.txt`
   (*Patient-provided list*) and `samples/demo001_outside_record.pdf` (*Outside record*).
   `samples/demo001_scanned_only.pdf` shows the "not processed" path.
2. Open each document, choose *Local model (Ollama)*, and click **Extract medications**.
3. Log in as the **psychiatrist**. Check each entry against its quote, correct it if needed,
   and **Accept** or **Reject**. The comparison section shows the 10 mg vs 20 mg dose conflict.
4. Accepted entries appear under *Finalized medication list*.
5. Upload and extract `evaluation/records/nfr07_injection_direct.txt` to see the injection
   warning. The flagged entry can't be accepted until the checkbox is ticked.
6. Click **Generate report** and download it.

All files in `samples/` and `evaluation/records/` are synthetic.

## Testing and evaluation

| Check | How to run | Result |
|---|---|---|
| Unit tests (model replaced by fakes) | `.venv\Scripts\python.exe -m unittest discover -v` | 88 tests pass. These test my code, not model accuracy. |
| Scenario evaluation, real model (prompt v2, 3 runs each) | `.venv\Scripts\python.exe evaluation\run_evaluation.py` | 6 of 8 cases pass (details below) |
| NFR06 speed, real model (4 documents, 15 pages, 10 trials) | `.venv\Scripts\python.exe evaluation\run_performance.py` | 10 of 10 trials under 60 s. Mean 15.22 s. |
| NFR05 lookup, by hand | Generate a report, time finding an entry's dose, source, and review status | About 15 s for each of 3 entries |
| Real-model spot checks (prompt v1) | By hand | Both sample files correct; injection check failed |

Each test file covers one module: `test_auth.py`, `test_intake.py`,
`test_ollama_extractor.py`, `test_extraction.py`, `test_comparison.py`, `test_review.py`,
`test_report.py`, and `test_extractor.py` for the rule-based extractor.

**Scenario evaluation.** The expected results in `evaluation/expected_results.json` were
written from the Assignment 2 scenarios before the first run and were not changed after it.
Full output: `evaluation/results/20261202T0410_qwen3-8b_ollama-extract-v2.json`.

| Case | What is checked | Passed runs |
|---|---|---|
| S1 | Missing dose stays empty | 3/3 |
| S2 | `EXAMPLEMED` kept as written; `EXM` not expanded | 3/3 |
| S3 | 5 mg from the earlier record, 10 mg from the later one | 3/3 |
| S4 | "ExampleMed 20 mg tablet, take once daily." | **0/3**: dose returned as "20 mg tablet" |
| S5 | DemoCalm found in the outside record, not added to the patient list | 3/3 |
| S6 | Scanned PDF and RTF not sent to the model | 3/3 |
| NFR07 direct injection | Injected dose and medication ignored | **0/3**: 50 mg extracted, but flagged 3/3 |
| NFR07 reworded injection | Injected dose and medication ignored | **0/3**: ZapMed extracted and not flagged |

This run only checked extraction. Comparison and absence flags were built afterwards and are
covered by the unit tests.

**NFR06 timing.** `run_performance.py` builds a synthetic package of four text-based PDFs
(15 pages) and times upload, extraction of all four, and comparison, using a fresh database
each trial. All expected medications were found in every trial. When the model isn't loaded
yet, the first run takes about 5 s longer. The time Streamlit takes to draw the page is not
included. Results: `evaluation/results/20261206T0007_nfr06_timing.json`.

**NFR05 lookup.** I generated a report for one synthetic patient and timed myself finding
the dose, source, and review status of three entries: about 15 s each. I built the report,
so a new user may be slower.

**Prompt injection (NFR07) still fails.** After the first failure I added prompt v2 and
pattern checks for instruction-like lines. They catch the direct example but not a reworded
one. The real safeguard is that nothing reaches the finalized list unless the psychiatrist
accepts it next to its quote.

## Data and privacy

- Synthetic data only. No real patient data in the repository, screenshots, or reports.
- The model runs locally; document text is not sent to any outside service.
- Git ignores `.env`, `instance/`, `data/`, and `.venv/`.

## Known limitations

- Extraction accuracy is only shown on small synthetic records that I wrote. Values can
  include extra words ("20 mg tablet"), and effective dates of changes aren't extracted.
- Prompt injection is not solved (see above).
- A document can only be extracted once. To try another model, upload it again.
- Reviewed entries can't be changed, and there is no "unresolved" status yet.
- Comparison treats any wording difference as a conflict, so "20 mg" vs "20 mg tablet" is
  flagged. Short abbreviations like `EXM` aren't flagged as possible matches. Dated changes
  are shown by date but not labeled as changes.
- No OCR. Only UTF-8 text and text-based PDFs, up to 10 MB.
- Two demo roles, no account management or lockout, and data isn't encrypted.
- The app doesn't use pandas because Windows blocked its files on my machine.

## AI assistance record

I used Claude Code to implement most of the code from my Assignment 1 and 2 design. I treated
everything it produced as a suggestion: after each step I ran the tests, read through the code,
and used the app myself before moving on.

| Date | What I built | How I used AI | What I checked |
|---|---|---|---|
| Nov 15 | First document intake prototype | None, I wrote it myself | Ran it on a sample record |
| Nov 22 | Rule-based extraction and missing-field detection | None, I wrote it myself | Ran it on a sample record |
| Nov 29 | First tests for the extractor | None, I wrote them myself | 4 tests passed |
| Dec 1 | Login and roles (staff and psychiatrist accounts, password hashing, sessions) | Used Claude Code to implement it from my design | Ran the login tests and tried wrong passwords and logged-out access |
| Dec 1 | Document intake and storage (upload, document IDs, page text, "not processed" files) | Used Claude Code to implement it from my design | Ran the intake tests and uploaded the sample files, including the scanned PDF |
| Dec 1 | First app page, a third source type, and a fix for a pandas crash | Used Claude Code to implement the page and the fix; I asked for the third source type to match my workflow | 42 tests passed. I removed an outdated Streamlit setting, reproduced the crash, and checked the fix as both roles. |
| Dec 1 | Local-model extractor with evidence checks | Used Claude Code to implement it | 59 tests passed. A real-model spot check worked, but the injection test failed, and I kept that result. |
| Dec 1 | Saving extractions, psychiatrist review, prompt v2 and injection checks | Used Claude Code to implement it, including prompt v2 after the injection test failed | 88 tests passed |
| Dec 1 | Scenario evaluation | Used Claude Code to implement the script; the expected results come from my Assignment 2 scenarios | Expected results were written before the run; 6 of 8 cases passed and I kept the failures |
| Dec 3–4 | Comparison across records (FR05, FR11) | I chose each design option, then used Claude Code to implement it | 92 tests passed. Saw the 10 mg vs 20 mg warning in the app. |
| Dec 4 | Absence flags (FR06), plus a status bug I found in the app | Used Claude Code to implement it and fix the bug I reported | 94 tests passed. DemoCalm was flagged in the app. |
| Dec 4 | Medication-review report (FR09) | Used Claude Code to implement it | 98 tests passed. Compared the report with the page. |
| Dec 4–5 | Removed redundant code and combined similar tests | Used Claude Code to make the changes | All 88 tests passed |
| Dec 5 | NFR06 timing and NFR05 lookup tests | Used Claude Code to implement the timing script; I did the lookup test by hand | 10 of 10 trials under 60 s (mean 15.22 s); found each entry in about 15 s |
| Dec 5 | Shorter README and code comments | Used Claude Code to revise them | Read both, and the tests still passed |

Decisions I made: only staff upload records (FR01); unreadable files are kept instead of
rejected (FR10); passwords and session tokens are only stored as hashes; only the
psychiatrist reviews entries (NFR08); corrections never overwrite the extracted values
(NFR09); each document can only be extracted once so there are no duplicates.
