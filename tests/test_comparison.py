"""Comparison across records (FR05, FR11) and the absence check (FR06).

Uses the real rule-based extractor, so no model is involved.
"""

import unittest

from medrec import auth, comparison, extraction, intake
from tests.helpers import TempAppTestCase


class ComparisonTestCase(TempAppTestCase):
    def setUp(self):
        super().setUp()
        self.staff = self.staff_token()
        self.psychiatrist = self.psychiatrist_token()

    def add_record(self, text, document_date=None, source_type="outside_record"):
        document_id = intake.submit_document(
            self.conn, self.staff, self.storage_dir, patient_id="DEMO-001",
            original_filename="record.txt", data=text.encode(), source="Synthetic record",
            source_type=source_type, document_date=document_date,
        )["document_id"]
        extraction.run_extraction(self.conn, self.staff, document_id, "DEMO-001", method="rule_based")
        return document_id

    def compare(self, token=None):
        return comparison.compare_entries(self.conn, token or self.staff, "DEMO-001")


class TestComparison(ComparisonTestCase):
    def test_capitalization_variants_form_one_group_with_both_spellings(self):
        first = self.add_record("Medication: ExampleMed\nDose: 10 mg\n")
        second = self.add_record("Medication: EXAMPLEMED\nDose: 10 mg\n")

        [group] = self.compare()
        self.assertEqual(set(group["names"]), {"ExampleMed", "EXAMPLEMED"})
        self.assertEqual({row["document_id"] for row in group["entries"]}, {first, second})

    def test_different_doses_give_one_conflict_with_both_values_and_sources(self):
        first = self.add_record("Medication: ExampleMed\nDose: 5 mg\n", document_date="2026-01-10")
        second = self.add_record("Medication: ExampleMed\nDose: 10 mg\n", document_date="2026-03-02")

        [group] = self.compare()
        [conflict] = group["conflicts"]
        self.assertEqual(conflict["field"], "dose")
        self.assertEqual(conflict["where"], "across documents")
        self.assertEqual(conflict["values"], [("5 mg", first), ("10 mg", second)])

    def test_same_dose_gives_no_conflict(self):
        # "10mg" vs "10 mg" also checks that spaces in doses are ignored.
        self.add_record("Medication: ExampleMed\nDose: 10 mg\n")
        self.add_record("Medication: ExampleMed\nDose: 10mg\n")

        [group] = self.compare()
        self.assertEqual(group["conflicts"], [])

    def test_both_roles_can_see_it_and_logged_out_access_is_refused(self):
        self.add_record("Medication: ExampleMed\nDose: 10 mg\n")

        self.assertEqual(self.compare(self.staff), self.compare(self.psychiatrist))
        with self.assertRaises(auth.AuthError):
            comparison.compare_entries(self.conn, None, "DEMO-001")
        auth.logout(self.conn, self.staff)
        with self.assertRaises(auth.AuthError):
            comparison.compare_entries(self.conn, self.staff, "DEMO-001")


class TestAbsentFromPatientList(ComparisonTestCase):
    def test_medication_only_in_outside_record_is_flagged_with_its_source(self):
        # Scenario S5: DemoCalm is in the outside record but not on the patient's list.
        self.add_record("Medication: ExampleMed\nDose: 10 mg\n", source_type="patient_provided_list")
        outside = self.add_record("Medication: ExampleMed\nDose: 10 mg\n\nMedication: DemoCalm\nDose: 5 mg\n")

        result = comparison.absent_from_patient_list(self.conn, self.staff, "DEMO-001")
        [flag] = result["flags"]
        self.assertEqual(flag["names"], ["DemoCalm"])
        self.assertEqual([row["document_id"] for row in flag["entries"]], [outside])

    def test_nothing_is_flagged_without_a_patient_list(self):
        self.add_record("Medication: DemoCalm\nDose: 5 mg\n")

        result = comparison.absent_from_patient_list(self.conn, self.staff, "DEMO-001")
        self.assertFalse(result["patient_list_extracted"])
        self.assertEqual(result["flags"], [])


if __name__ == "__main__":
    unittest.main()
