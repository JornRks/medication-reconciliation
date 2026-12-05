"""Medication-review report (FR09, NFR05, NFR04, FR10, FR05, FR06).

Uses the real rule-based extractor, so no model is involved.
"""

import unittest

from medrec import extraction, intake, report, review
from tests.helpers import TempAppTestCase


class TestReport(TempAppTestCase):
    def setUp(self):
        super().setUp()
        self.staff = self.staff_token()
        self.psychiatrist = self.psychiatrist_token()

    def add_record(self, text, source_type="outside_record", filename="record.txt"):
        document = intake.submit_document(
            self.conn, self.staff, self.storage_dir, patient_id="DEMO-001",
            original_filename=filename, data=text.encode(), source="Synthetic record",
            source_type=source_type,
        )
        if document["processing_status"] == intake.AWAITING_EXTRACTION:
            extraction.run_extraction(
                self.conn, self.staff, document["document_id"], "DEMO-001", method="rule_based"
            )
        return document["document_id"]

    def section(self, text, number):
        """The lines of one numbered section of the report."""
        start = text.index(report.SECTION_TITLES[number - 1])
        end = text.index(report.SECTION_TITLES[number]) if number < len(report.SECTION_TITLES) else len(text)
        return text[start:end]

    def test_report_names_the_patient_and_has_every_section_even_when_empty(self):
        text = report.generate_report(self.conn, self.staff, "DEMO-001")["text"]

        self.assertIn("Patient ID: DEMO-001", text)
        for title in report.SECTION_TITLES:
            self.assertIn(title, text)
        self.assertIn("None.", self.section(text, 3))

    def test_only_accepted_entries_are_listed_as_accepted(self):
        document_id = self.add_record("Medication: ExampleMed\nDose: 10 mg\n\nMedication: DemoCalm\nDose: 5 mg\n")
        example, _democalm = review.list_entries(self.conn, self.psychiatrist, "DEMO-001")
        review.accept_entry(
            self.conn, self.psychiatrist, example["entry_id"], "DEMO-001",
            name="ExampleMed", dose="10 mg", frequency=None, reported_status=None,
        )

        text = report.generate_report(self.conn, self.psychiatrist, "DEMO-001")["text"]
        accepted, waiting = self.section(text, 3), self.section(text, 4)
        self.assertIn("ExampleMed", accepted)
        self.assertIn(document_id, accepted)
        self.assertNotIn("DemoCalm", accepted)
        self.assertIn("DemoCalm", waiting)
        self.assertNotIn("ExampleMed", waiting)

    def test_unreadable_document_is_listed_with_its_replacement_notice(self):
        # Scenario S6: the file is kept and named in the report, not left out.
        document_id = self.add_record("", filename="empty.txt")

        documents = self.section(report.generate_report(self.conn, self.staff, "DEMO-001")["text"], 2)
        self.assertIn(document_id, documents)
        self.assertIn("not_processed", documents)
        self.assertIn(intake.REPLACEMENT_NOTICE, documents)

    def test_dose_conflict_and_missing_medication_are_open_issues(self):
        self.add_record("Medication: ExampleMed\nDose: 10 mg\n", source_type="patient_provided_list")
        self.add_record("Medication: ExampleMed\nDose: 20 mg\n\nMedication: DemoCalm\nDose: 5 mg\n")

        issues = self.section(report.generate_report(self.conn, self.staff, "DEMO-001")["text"], 5)
        self.assertIn("ExampleMed: dose differs across documents", issues)
        self.assertIn("DemoCalm: in an outside record", issues)


if __name__ == "__main__":
    unittest.main()
