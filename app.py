"""Streamlit UI: login, patient selection, document intake, extraction, review, report.

Workflow: import -> extract -> review -> finalized medication list -> report.
The UI only holds a session token. Every data operation goes through the
medrec modules, which re-check the token and role on each call.
Run with:  .venv\\Scripts\\python.exe -m streamlit run app.py
"""

import streamlit as st

from medrec import auth, comparison, db, extraction, intake, report, review
from medrec.config import ConfigError, load_settings
from ollama_extractor import ExtractionError

st.set_page_config(page_title="Medication Reconciliation Prototype", layout="wide")
st.title("Medication Reconciliation Prototype")
st.caption("Student prototype. Synthetic data only. Not for clinical use.")

try:
    settings = load_settings()
except ConfigError as error:
    st.error(f"Local configuration problem: {error}")
    st.info("Copy .env.example to .env and follow the setup steps in README.md.")
    st.stop()

conn = db.connect(settings.db_path)
db.init_db(conn)


def current_user():
    token = st.session_state.get("token")
    if not token:
        return None
    try:
        return auth.require_user(conn, token)
    except auth.AuthError:
        st.session_state.pop("token", None)
        return None


def flash(kind, message):
    """Show a message after the next rerun (st.rerun() clears the page)."""
    st.session_state.setdefault("flash", []).append((kind, message))


def show_flash():
    for kind, message in st.session_state.pop("flash", []):
        getattr(st, kind)(message)


user = current_user()

# ---------- Login ----------
if user is None:
    with st.form("login"):
        st.subheader("Log in")
        username = st.text_input("Username")
        password = st.text_input("Password", type="password")
        if st.form_submit_button("Log in"):
            try:
                st.session_state["token"] = auth.login(conn, settings.accounts, username, password)
                st.rerun()
            except auth.AuthError as error:
                st.error(str(error))
    st.stop()

token = st.session_state["token"]

# ---------- Sidebar: user + patient ----------
with st.sidebar:
    st.write(f"Logged in as **{user.username}** ({user.role})")
    if st.button("Log out"):
        auth.logout(conn, token)
        st.session_state.clear()
        st.rerun()

    patients = intake.list_patients(conn, token)
    patient_ids = [patient["patient_id"] for patient in patients]
    labels = {p["patient_id"]: f"{p['patient_id']} - {p['display_name']}" for p in patients}
    patient_id = st.selectbox("Synthetic patient", patient_ids, format_func=labels.get)

st.header(f"Patient {labels[patient_id]}")
show_flash()

# ---------- Upload ----------
st.subheader("Submit a document")
if user.role in intake.UPLOAD_ROLES:
    with st.form("upload", clear_on_submit=True):
        uploaded = st.file_uploader(
            "Plain-text (.txt) or text-based PDF. Other files are recorded as not processed."
        )
        source = st.text_input("Source", placeholder="e.g. Patient intake form, Example Clinic")
        source_type = st.radio(
            "Source type",
            list(intake.SOURCE_TYPES),
            format_func=intake.SOURCE_TYPES.get,
            horizontal=True,
        )
        document_date = st.date_input("Document date (optional)", value=None)
        submitted = st.form_submit_button("Submit document")

    if submitted:
        if uploaded is None:
            st.error("Choose a file to upload.")
        else:
            try:
                document = intake.submit_document(
                    conn,
                    token,
                    settings.storage_dir,
                    patient_id=patient_id,
                    original_filename=uploaded.name,
                    data=uploaded.getvalue(),
                    source=source,
                    source_type=source_type,
                    document_date=document_date,
                )
            except (ValueError, auth.AuthError) as error:
                st.error(str(error))
            else:
                if document["processing_status"] == intake.AWAITING_EXTRACTION:
                    st.success(
                        f"Saved {document['document_id']} ({document['page_count']} page(s)), "
                        "status: awaiting_extraction."
                    )
                else:
                    st.warning(
                        f"Saved {document['document_id']} as NOT PROCESSED: "
                        f"{document['status_reason']} {document['notice']}"
                    )
else:
    st.info("Only staff accounts can submit documents.")


# ---------- Extraction (one panel per readable document) ----------
def render_extraction(document):
    st.markdown("**Medication extraction**")
    runs = extraction.list_runs(conn, token, patient_id, document["document_id"])
    done = next((run for run in runs if run["status"] == "succeeded"), None)

    if done:
        model = f" ({done['model']}, prompt {done['prompt_version']})" if done["model"] else ""
        st.success(
            f"Extracted {done['entry_count']} entr{'y' if done['entry_count'] == 1 else 'ies'} with "
            f"{extraction.METHODS[done['method']]}{model} by {done['requested_by']} at "
            f"{done['finished_at']} UTC. See Medication review below."
        )
        if done["warnings"]:
            st.warning(
                "Instruction-like text was found in this document. It was treated as evidence "
                "only, and entries based on it are flagged:"
            )
            st.text("\n".join(done["warnings"]))
        return

    failed = [run for run in runs if run["status"] == "failed"]
    if failed:
        st.error(f"Last extraction attempt failed ({failed[0]['finished_at']} UTC): {failed[0]['error']}")
    method = st.radio(
        "Extractor",
        list(extraction.METHODS),
        format_func=extraction.METHODS.get,
        horizontal=True,
        key=f"method-{document['document_id']}",
    )
    if st.button("Extract medications", key=f"extract-{document['document_id']}"):
        try:
            with st.spinner("Extracting... (the local model can take up to a minute)"):
                run = extraction.run_extraction(
                    conn,
                    token,
                    document["document_id"],
                    patient_id,
                    method=method,
                    ollama_model=settings.ollama_model,
                    ollama_url=settings.ollama_url,
                )
            flash("success", f"{document['document_id']}: extracted {run['entry_count']} entries for review.")
        except ExtractionError as error:
            flash("error", f"{document['document_id']}: extraction failed and was recorded. {error}")
        except (ValueError, LookupError, auth.AuthError) as error:
            flash("error", f"{document['document_id']}: {error}")
        st.rerun()


# ---------- Review ----------
def value_text(value):
    return value if value is not None else "unknown (not stated in source)"


def render_entry_details(entry):
    st.text(
        "\n".join(
            [
                f"Name:       {value_text(entry['name'])}",
                f"Dose:       {value_text(entry['dose'])}",
                f"Frequency:  {value_text(entry['frequency'])}",
                f"Status:     {value_text(entry['reported_status'])}",
                f"Source:     {entry['document_id']} ({entry['original_filename']}), "
                f"page {entry['page_number'] or 'unknown'}",
                f"Extracted:  {extraction.METHODS[entry['method']]}"
                + (f", {entry['model']}, prompt {entry['prompt_version']}" if entry["model"] else ""),
                f"Missing:    {', '.join(entry['missing_fields']) or 'none'}",
            ]
        )
    )
    st.caption("Supporting quote from the source:")
    st.code(entry["supporting_quote"] or "(none given)", language=None, wrap_lines=True)


def render_review_form(entry):
    issues = entry["validation_issues"]
    with st.form(f"review-{entry['entry_id']}"):
        st.caption("Correct any value if needed, then accept or reject. Empty means unknown.")
        name = st.text_input("Name", value=entry["name"] or "")
        dose = st.text_input("Dose", value=entry["dose"] or "")
        frequency = st.text_input("Frequency", value=entry["frequency"] or "")
        status = st.text_input("Status", value=entry["reported_status"] or "")
        acknowledged = False
        if issues:
            acknowledged = st.checkbox(
                "I checked the validation issues above against the source document."
            )
        note = st.text_input("Review note (optional)")
        accept_col, reject_col = st.columns(2)
        accepted = accept_col.form_submit_button("Accept", type="primary")
        rejected = reject_col.form_submit_button("Reject")

    if accepted or rejected:
        try:
            if accepted:
                review.accept_entry(
                    conn, token, entry["entry_id"], patient_id,
                    name=name, dose=dose, frequency=frequency, reported_status=status,
                    acknowledge_issues=acknowledged, note=note,
                )
                flash("success", f"Accepted {name or entry['entry_id']}.")
            else:
                review.reject_entry(conn, token, entry["entry_id"], patient_id, note=note)
                flash("info", f"Rejected {entry['name'] or entry['entry_id']}.")
            st.rerun()
        except (ValueError, LookupError, auth.AuthError) as error:
            st.error(str(error))


def render_comparison_section():
    groups = comparison.compare_entries(conn, token, patient_id)
    flagged = sum(1 for group in groups if group["conflicts"] or group["possible_matches"])
    st.subheader(f"Comparison across records ({flagged} flagged)")
    st.caption("Entries with the same name are grouped. The psychiatrist decides which value is correct.")
    if not groups:
        st.write("No entries to compare yet.")
    for group in groups:
        with st.container(border=True):
            st.markdown(f"**{' / '.join(group['names'])}**")
            for conflict in group["conflicts"]:
                st.warning(f"{conflict['field'].capitalize()} differs {conflict['where']}.")
            for other in group["possible_matches"]:
                st.info(f"Possible match with {other}. Not merged: the psychiatrist must confirm.")
            st.text(
                "\n".join(
                    f"{row['document_date'] or 'date not provided'}  {row['document_id']} "
                    f"({intake.SOURCE_TYPES[row['source_type']]}), page {row['page_number'] or 'unknown'}"
                    f" [{row['review_status']}]\n"
                    f"    {row['name']}: dose {value_text(row['dose'])}, "
                    f"frequency {value_text(row['frequency'])}, status {value_text(row['status'])}"
                    for row in group["entries"]
                )
            )
    render_absence_section()


def render_absence_section():
    result = comparison.absent_from_patient_list(conn, token, patient_id)
    st.markdown(f"**Not on the patient's list ({len(result['flags'])} flagged)**")
    if not result["patient_list_extracted"]:
        st.write("No patient-provided list has been uploaded and extracted, so this can't be checked yet.")
        return
    if not result["flags"]:
        st.write("Every medication in the outside records is also on the patient's list.")
    for flag in result["flags"]:
        sources = ", ".join(
            f"{row['document_id']} page {row['page_number'] or 'unknown'}" for row in flag["entries"]
        )
        message = (
            f"{' / '.join(flag['names'])} is in an outside record ({sources}) but not on the "
            "patient's list. Needs clarification. This does not mean the patient takes it."
        )
        if flag["possible_matches_on_list"]:
            message += f" Possible match on the patient's list: {', '.join(flag['possible_matches_on_list'])}."
        st.warning(message)


def render_review_section():
    entries = review.list_entries(conn, token, patient_id)
    unreviewed = [e for e in entries if e["review_status"] == "unreviewed"]
    accepted = [e for e in entries if e["review_status"] == "accepted"]
    rejected = [e for e in entries if e["review_status"] == "rejected"]

    st.subheader(f"Medication review ({len(unreviewed)} unreviewed)")
    if not unreviewed:
        st.write("No entries waiting for review.")
    elif user.role not in review.REVIEW_ROLES:
        st.info("Only the psychiatrist can accept or reject entries.")
    for entry in unreviewed:
        with st.container(border=True):
            st.markdown(f"**{entry['entry_id']}** - unreviewed")
            render_entry_details(entry)
            if entry["validation_issues"]:
                st.error(
                    "Validation issues - check these against the source before accepting:\n\n"
                    + "\n".join(f"- {issue}" for issue in entry["validation_issues"])
                )
            if user.role in review.REVIEW_ROLES:
                render_review_form(entry)

    render_comparison_section()

    st.subheader("Finalized medication list")
    st.caption("Entries the psychiatrist accepted. Not a prescription.")
    if not accepted:
        st.write("No accepted entries yet.")
    for entry in accepted:
        with st.container(border=True):
            st.text(
                "\n".join(
                    [
                        f"{entry['final_name']}",
                        f"Dose: {entry['final_dose'] or 'unknown'}   "
                        f"Frequency: {entry['final_frequency'] or 'unknown'}   "
                        f"Status: {entry['final_status'] or 'unknown'}",
                        f"Source: {entry['document_id']} ({entry['original_filename']}), "
                        f"page {entry['page_number'] or 'unknown'}",
                        f"Accepted by {entry['reviewed_by']} at {entry['reviewed_at']} UTC"
                        + (f" - note: {entry['review_note']}" if entry["review_note"] else ""),
                    ]
                )
            )
            if entry["corrected"]:
                st.caption(
                    "Corrected during review. Originally extracted: "
                    f"{value_text(entry['name'])} | {value_text(entry['dose'])} | "
                    f"{value_text(entry['frequency'])} | {value_text(entry['reported_status'])}"
                )

    if rejected:
        with st.expander(f"Rejected entries ({len(rejected)})"):
            for entry in rejected:
                st.text(
                    f"{entry['entry_id']}: {value_text(entry['name'])} from {entry['document_id']} - "
                    f"rejected by {entry['reviewed_by']} at {entry['reviewed_at']} UTC"
                    + (f" - note: {entry['review_note']}" if entry["review_note"] else "")
                )


# ---------- Saved documents ----------
st.subheader("Saved documents")
documents = intake.list_documents(conn, token, patient_id)
if not documents:
    st.write("No documents saved for this patient yet.")
else:
    needing_replacement = [d for d in documents if d["replacement_needed"]]
    if needing_replacement:
        st.warning(
            f"{len(needing_replacement)} document(s) need a replacement: "
            + ", ".join(f"{d['document_id']} ({d['original_filename']})" for d in needing_replacement)
        )

    # Plain expanders and text instead of st.dataframe: st.dataframe needs
    # pandas, whose DLLs are blocked by Windows Application Control on the
    # development machine. st.text also shows uploaded names literally.
    extracted_ids = extraction.extracted_document_ids(conn, token, patient_id)

    def status_text(document):
        return "extracted" if document["document_id"] in extracted_ids else document["processing_status"]

    st.caption(f"{len(documents)} document(s), newest first. Expand a document for details.")
    for summary in documents:
        label = f"{summary['document_id']} - {summary['original_filename']} [{status_text(summary)}]"
        with st.expander(label):
            document = intake.get_document(conn, token, summary["document_id"], patient_id)
            st.text(
                "\n".join(
                    [
                        f"Document ID:      {document['document_id']}",
                        f"Filename:         {document['original_filename']}",
                        f"Source:           {document['source']}",
                        f"Source type:      {document['source_type_label']}",
                        f"Submitted (UTC):  {document['submitted_at']}",
                        f"Submitted by:     {document['submitted_by']}",
                        f"Document date:    {document['document_date'] or 'not provided'}",
                        f"Status:           {status_text(document)}",
                        f"Pages:            {document['page_count']}",
                        f"Reason / note:    {document['status_reason'] or '-'}",
                        f"Size:             {document['file_size_bytes']} bytes",
                        f"SHA-256:          {document['sha256']}",
                    ]
                )
            )
            if document["notice"]:
                st.warning(f"{document['status_reason']} {document['notice']}")
            for page in document["pages"]:
                st.markdown(f"**Page {page['page_number']}**")
                st.text(page["text"] or "(no extractable text on this page)")
            st.download_button(
                "Download original file",
                data=intake.read_original_bytes(
                    conn, token, settings.storage_dir, document["document_id"], patient_id
                ),
                file_name=document["original_filename"],
                key=f"download-{document['document_id']}",
            )
            if document["processing_status"] == intake.AWAITING_EXTRACTION:
                render_extraction(document)

# ---------- Review and finalized list ----------
render_review_section()

# ---------- Report ----------
st.subheader("Medication-review report")
if st.button("Generate report", key="generate-report"):
    st.session_state["report"] = (patient_id, report.generate_report(conn, token, patient_id))
report_patient, shown = st.session_state.get("report", (None, None))
if shown and report_patient == patient_id:
    st.caption("Built from the saved data at the time shown. Generate again after changes.")
    st.text(shown["text"])
    st.download_button(
        "Download report (.txt)",
        data=shown["text"],
        file_name=f"{shown['report_id']}_{patient_id}.txt",
        key="download-report",
    )
