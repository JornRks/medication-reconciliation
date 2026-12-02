"""Document intake, patient separation, persistence, and denied access.

Requirements covered: FR01, FR10, NFR01 (synthetic data), NFR02.
"""

import unittest

from medrec import auth, intake
from medrec.synthetic_pdf import build_text_pdf
from tests.helpers import STAFF, STAFF_PASSWORD, TempAppTestCase

PATIENT_LIST = (
    b"SYNTHETIC TEST RECORD - NOT A REAL PATIENT\n"
    b"Medication: ExampleMed\nDose: 10 mg\nFrequency: Once daily\n"
)


class IntakeTestCase(TempAppTestCase):
    def setUp(self):
        super().setUp()
        self.token = self.staff_token()

    def submit(self, filename="list.txt", data=PATIENT_LIST, patient_id="DEMO-001", **overrides):
        fields = {
            "source": "Synthetic intake form",
            "source_type": "patient_provided_list",
            "document_date": None,
        }
        fields.update(overrides)
        token = fields.pop("token", self.token)
        return intake.submit_document(
            self.conn,
            token,
            self.storage_dir,
            patient_id=patient_id,
            original_filename=filename,
            data=data,
            **fields,
        )


class TestReadableDocuments(IntakeTestCase):
    def test_text_file_is_saved_with_metadata(self):
        document = self.submit(document_date="2026-11-15")

        self.assertRegex(document["document_id"], r"^DOC-[0-9A-F]{12}$")
        self.assertEqual(document["patient_id"], "DEMO-001")
        self.assertEqual(document["original_filename"], "list.txt")
        self.assertEqual(document["source"], "Synthetic intake form")
        self.assertEqual(document["source_type"], "patient_provided_list")
        self.assertEqual(document["document_date"], "2026-11-15")
        self.assertEqual(document["submitted_by"], STAFF)
        self.assertRegex(document["submitted_at"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+00:00$")
        self.assertEqual(document["processing_status"], "awaiting_extraction")
        self.assertFalse(document["replacement_needed"])
        self.assertEqual(document["pages"], [{"page_number": 1, "text": PATIENT_LIST.decode()}])

    def test_original_bytes_are_preserved(self):
        data = b"\xef\xbb\xbfMedication: ExampleMed\r\nDose: 5 mg\r\n"  # BOM + Windows newlines
        document = self.submit(data=data)
        stored = intake.read_original_bytes(
            self.conn, self.token, self.storage_dir, document["document_id"], "DEMO-001"
        )
        self.assertEqual(stored, data)
        self.assertEqual(document["pages"][0]["text"], "Medication: ExampleMed\nDose: 5 mg\n")

    def test_pdf_keeps_page_references(self):
        pdf = build_text_pdf(["Medication: ExampleMed\nDose: 10 mg", "", "Medication: OtherMed"])
        document = self.submit(filename="outside.pdf", data=pdf, source_type="outside_record")

        self.assertEqual(document["processing_status"], "awaiting_extraction")
        self.assertEqual(document["file_type"], "pdf")
        self.assertEqual(document["page_count"], 3)
        self.assertEqual([p["page_number"] for p in document["pages"]], [1, 2, 3])
        self.assertIn("ExampleMed", document["pages"][0]["text"])
        self.assertEqual(document["pages"][1]["text"].strip(), "")
        self.assertIn("OtherMed", document["pages"][2]["text"])
        self.assertIn("2", document["status_reason"])  # notes the blank page

    def test_all_three_source_types_are_accepted(self):
        # Assignment 2, workflow step 5: patient list, outside records, practice list.
        for source_type in ("patient_provided_list", "outside_record", "practice_existing_list"):
            document = self.submit(source_type=source_type)
            self.assertEqual(document["source_type"], source_type)
            self.assertEqual(document["source_type_label"], intake.SOURCE_TYPES[source_type])
        self.assertEqual(len(intake.list_documents(self.conn, self.token, "DEMO-001")), 3)

    def test_each_upload_gets_a_unique_id(self):
        first = self.submit()
        second = self.submit()
        self.assertNotEqual(first["document_id"], second["document_id"])
        self.assertEqual(len(self.stored_files()), 2)


class TestSafeStorage(IntakeTestCase):
    def test_uploaded_filename_is_never_used_as_a_path(self):
        dangerous_name = "..\\..\\..\\Windows\\evil.txt"
        document = self.submit(filename=dangerous_name)

        files = self.stored_files()
        self.assertEqual(files, [f"{document['document_id']}.txt"])
        self.assertFalse((self.temp_dir / "evil.txt").exists())
        self.assertEqual(document["original_filename"], "evil.txt")  # display only
        for name in files:
            self.assertRegex(name, r"^DOC-[0-9A-F]{12}\.(txt|pdf|bin)$")


class TestNotProcessedDocuments(IntakeTestCase):
    """FR10 / scenario S6: failures are recorded, never silently dropped."""

    def assert_not_processed(self, document, reason_fragment):
        self.assertEqual(document["processing_status"], "not_processed")
        self.assertTrue(document["replacement_needed"])
        self.assertIn(reason_fragment.lower(), document["status_reason"].lower())
        self.assertEqual(document["notice"], intake.REPLACEMENT_NOTICE)
        self.assertEqual(document["pages"], [])
        listed = intake.list_documents(self.conn, self.token, "DEMO-001")
        self.assertIn(document["document_id"], [d["document_id"] for d in listed])

    def test_empty_text_file(self):
        self.assert_not_processed(self.submit(data=b""), "empty")

    def test_whitespace_only_text_file(self):
        self.assert_not_processed(self.submit(data=b"  \n\t\n"), "no readable text")

    def test_non_utf8_text_file(self):
        self.assert_not_processed(self.submit(data=b"Dose: \xff\xfe 10 mg"), "UTF-8")

    def test_unsupported_file_type_keeps_original_bytes(self):
        data = b"PK\x03\x04 fake word document"
        document = self.submit(filename="record.docx", data=data)
        self.assert_not_processed(document, "Unsupported")
        self.assertEqual(document["stored_filename"], f"{document['document_id']}.bin")
        stored = intake.read_original_bytes(
            self.conn, self.token, self.storage_dir, document["document_id"], "DEMO-001"
        )
        self.assertEqual(stored, data)

    def test_scanned_only_pdf(self):
        document = self.submit(filename="scan.pdf", data=build_text_pdf(["", ""]))
        self.assert_not_processed(document, "scanned")
        self.assertEqual(document["page_count"], 2)

    def test_corrupt_pdf(self):
        self.assert_not_processed(self.submit(filename="broken.pdf", data=b"%PDF-1.4 garbage"), "could not be read")


class TestInvalidInput(IntakeTestCase):
    """Bad form input is rejected and leaves no record or file behind."""

    def assert_rejected(self, **kwargs):
        with self.assertRaises(ValueError):
            self.submit(**kwargs)
        self.assertEqual(self.document_count(), 0)
        self.assertEqual(self.stored_files(), [])

    def test_unknown_patient(self):
        self.assert_rejected(patient_id="REAL-PATIENT-1")

    def test_blank_source(self):
        self.assert_rejected(source="   ")

    def test_invalid_source_type(self):
        self.assert_rejected(source_type="pharmacy")

    def test_bad_document_date(self):
        self.assert_rejected(document_date="11/15/2026")


class TestPatientSeparation(IntakeTestCase):
    def test_documents_are_listed_only_for_their_patient(self):
        doc_a = self.submit(patient_id="DEMO-001")
        doc_b = self.submit(patient_id="DEMO-002", filename="b.txt")

        list_a = intake.list_documents(self.conn, self.token, "DEMO-001")
        list_b = intake.list_documents(self.conn, self.token, "DEMO-002")
        list_c = intake.list_documents(self.conn, self.token, "DEMO-003")

        self.assertEqual([d["document_id"] for d in list_a], [doc_a["document_id"]])
        self.assertEqual([d["document_id"] for d in list_b], [doc_b["document_id"]])
        self.assertEqual(list_c, [])

    def test_document_cannot_be_opened_under_another_patient(self):
        doc_a = self.submit(patient_id="DEMO-001")
        with self.assertRaises(LookupError):
            intake.get_document(self.conn, self.token, doc_a["document_id"], "DEMO-002")
        with self.assertRaises(LookupError):
            intake.read_original_bytes(
                self.conn, self.token, self.storage_dir, doc_a["document_id"], "DEMO-002"
            )


class TestPersistence(IntakeTestCase):
    def test_documents_survive_restart(self):
        text_doc = self.submit()
        failed_doc = self.submit(filename="empty.txt", data=b"")
        self.conn.close()

        # Simulate an application restart: new connection, new login.
        self.conn = self.open_connection()
        token = auth.login(self.conn, self.accounts, STAFF, STAFF_PASSWORD)

        documents = intake.list_documents(self.conn, token, "DEMO-001")
        by_id = {d["document_id"]: d for d in documents}
        self.assertEqual(set(by_id), {text_doc["document_id"], failed_doc["document_id"]})
        self.assertEqual(by_id[failed_doc["document_id"]]["processing_status"], "not_processed")

        reloaded = intake.get_document(self.conn, token, text_doc["document_id"], "DEMO-001")
        self.assertEqual(reloaded["pages"], text_doc["pages"])
        self.assertEqual(
            intake.read_original_bytes(
                self.conn, token, self.storage_dir, text_doc["document_id"], "DEMO-001"
            ),
            PATIENT_LIST,
        )

    def test_reinitialising_database_does_not_duplicate_patients(self):
        self.conn.close()
        self.conn = self.open_connection()
        self.conn.close()
        self.conn = self.open_connection()
        token = auth.login(self.conn, self.accounts, STAFF, STAFF_PASSWORD)
        ids = [p["patient_id"] for p in intake.list_patients(self.conn, token)]
        self.assertEqual(ids, ["DEMO-001", "DEMO-002", "DEMO-003"])


class TestDeniedAccess(IntakeTestCase):
    """NFR02: protected operations refuse unauthenticated or unauthorized callers."""

    BAD_TOKENS = (None, "", "forged-token")

    def test_unauthenticated_upload_is_denied_and_stores_nothing(self):
        for bad_token in self.BAD_TOKENS:
            with self.assertRaises(auth.AuthError):
                self.submit(token=bad_token)
        self.assertEqual(self.document_count(), 0)
        self.assertEqual(self.stored_files(), [])

    def test_unauthenticated_reads_are_denied(self):
        document = self.submit()
        doc_id = document["document_id"]
        for bad_token in self.BAD_TOKENS:
            with self.assertRaises(auth.AuthError):
                intake.list_patients(self.conn, bad_token)
            with self.assertRaises(auth.AuthError):
                intake.list_documents(self.conn, bad_token, "DEMO-001")
            with self.assertRaises(auth.AuthError):
                intake.get_document(self.conn, bad_token, doc_id, "DEMO-001")
            with self.assertRaises(auth.AuthError):
                intake.read_original_bytes(self.conn, bad_token, self.storage_dir, doc_id, "DEMO-001")

    def test_access_is_denied_after_logout(self):
        document = self.submit()
        auth.logout(self.conn, self.token)
        with self.assertRaises(auth.AuthError):
            intake.get_document(self.conn, self.token, document["document_id"], "DEMO-001")
        with self.assertRaises(auth.AuthError):
            self.submit()

    def test_psychiatrist_can_view_but_not_upload(self):
        document = self.submit()
        psychiatrist = self.psychiatrist_token()

        with self.assertRaises(auth.AuthError):
            self.submit(token=psychiatrist)
        self.assertEqual(self.document_count(), 1)

        listed = intake.list_documents(self.conn, psychiatrist, "DEMO-001")
        self.assertEqual([d["document_id"] for d in listed], [document["document_id"]])


if __name__ == "__main__":
    unittest.main()
