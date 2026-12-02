"""Human review and the finalized list (FR07, NFR04, NFR08, NFR09).

MOCKED model answers; the review rules themselves run for real.
"""

import unittest

from medrec import auth, review
from tests.test_extraction import GOOD_ANSWER, ExtractionTestCase, fake_ollama


class ReviewTestCase(ExtractionTestCase):
    def setUp(self):
        super().setUp()
        self.document_id = self.upload()
        self.extract(self.document_id)
        self.example, self.sample = self.entries()

    def accept(self, entry, token=None, patient_id="DEMO-001", **changes):
        values = {
            "name": entry["name"],
            "dose": entry["dose"],
            "frequency": entry["frequency"],
            "reported_status": entry["reported_status"],
        }
        values.update(changes)
        review.accept_entry(self.conn, token or self.psychiatrist, entry["entry_id"], patient_id, **values)

    def final_names(self):
        return [e["final_name"] for e in review.finalized_list(self.conn, self.staff, "DEMO-001")]


class TestAcceptRejectAndFinalList(ReviewTestCase):
    def test_unreviewed_entries_are_not_in_the_final_list(self):
        self.assertEqual(self.final_names(), [])

    def test_accept_without_changes(self):
        self.accept(self.example)
        [final] = review.finalized_list(self.conn, self.staff, "DEMO-001")
        self.assertEqual(final["final_name"], "ExampleMed")
        self.assertEqual(final["final_dose"], "10 mg")
        self.assertFalse(final["corrected"])
        self.assertEqual(final["reviewed_by"], "psychiatrist_test")
        self.assertIsNotNone(final["reviewed_at"])

    def test_correction_keeps_the_original_extracted_value(self):
        self.accept(self.sample, dose="25 mg", note="Confirmed by synthetic pharmacy call")
        [final] = review.finalized_list(self.conn, self.staff, "DEMO-001")
        self.assertEqual(final["final_dose"], "25 mg")
        self.assertIsNone(final["dose"])  # original extraction unchanged
        self.assertTrue(final["corrected"])
        self.assertEqual(final["review_note"], "Confirmed by synthetic pharmacy call")

    def test_rejected_entry_is_not_in_the_final_list(self):
        review.reject_entry(self.conn, self.psychiatrist, self.example["entry_id"], "DEMO-001", note="Duplicate")
        self.accept(self.sample)
        self.assertEqual(self.final_names(), ["SampleTab"])
        [rejected] = review.list_entries(self.conn, self.staff, "DEMO-001", review_status="rejected")
        self.assertEqual(rejected["reviewed_by"], "psychiatrist_test")

    def test_entry_cannot_be_reviewed_twice(self):
        # A double click or rerun must not change an already reviewed entry.
        self.accept(self.example)
        with self.assertRaises(ValueError):
            self.accept(self.example, dose="999 mg")
        with self.assertRaises(ValueError):
            review.reject_entry(self.conn, self.psychiatrist, self.example["entry_id"], "DEMO-001")
        self.assertEqual(review.finalized_list(self.conn, self.staff, "DEMO-001")[0]["final_dose"], "10 mg")

    def test_name_is_required_to_accept(self):
        with self.assertRaises(ValueError):
            self.accept(self.example, name="   ")
        self.assertEqual(self.final_names(), [])


class TestValidationIssuesBeforeAcceptance(ExtractionTestCase):
    def setUp(self):
        super().setUp()
        self.extract(self.upload(), post=fake_ollama([
            {"name": "ExampleMed", "dose": "99 mg", "frequency": None, "status": None,
             "supporting_quote": "Medication: ExampleMed"},
        ]))
        [self.flagged] = self.entries()

    def test_flagged_entry_needs_explicit_acknowledgement(self):
        values = dict(name="ExampleMed", dose="99 mg", frequency=None, reported_status=None)
        with self.assertRaises(ValueError):
            review.accept_entry(self.conn, self.psychiatrist, self.flagged["entry_id"], "DEMO-001", **values)
        self.assertEqual(review.finalized_list(self.conn, self.staff, "DEMO-001"), [])

        review.accept_entry(
            self.conn, self.psychiatrist, self.flagged["entry_id"], "DEMO-001",
            acknowledge_issues=True, **dict(values, dose="10 mg"),
        )
        [final] = review.finalized_list(self.conn, self.staff, "DEMO-001")
        self.assertEqual(final["final_dose"], "10 mg")


class TestReviewPermissions(ReviewTestCase):
    def test_staff_cannot_accept_or_reject(self):
        with self.assertRaises(auth.AuthError):
            self.accept(self.example, token=self.staff)
        with self.assertRaises(auth.AuthError):
            review.reject_entry(self.conn, self.staff, self.example["entry_id"], "DEMO-001")
        self.assertEqual(self.final_names(), [])

    def test_unauthenticated_access_is_denied(self):
        with self.assertRaises(auth.AuthError):
            review.list_entries(self.conn, "forged-token", "DEMO-001")
        with self.assertRaises(auth.AuthError):
            review.finalized_list(self.conn, None, "DEMO-001")
        with self.assertRaises(auth.AuthError):
            self.accept(self.example, token="forged-token")

    def test_entry_cannot_be_reviewed_under_another_patient(self):
        with self.assertRaises(LookupError):
            self.accept(self.example, patient_id="DEMO-002")


class TestCompleteFlow(ExtractionTestCase):
    """import -> extract -> review -> finalized list, in one test."""

    def test_complete_workflow(self):
        document_id = self.upload()                                    # 1. staff imports
        self.extract(document_id, post=fake_ollama(GOOD_ANSWER))       # 2. extraction (mocked model)
        example, sample = self.entries()
        self.assertEqual({example["review_status"], sample["review_status"]}, {"unreviewed"})

        review.accept_entry(                                           # 3. psychiatrist reviews
            self.conn, self.psychiatrist, example["entry_id"], "DEMO-001",
            name="ExampleMed", dose="10 mg", frequency="Once daily", reported_status="Listed as current",
        )
        review.reject_entry(self.conn, self.psychiatrist, sample["entry_id"], "DEMO-001",
                            note="Needs clarification of dose")

        final = review.finalized_list(self.conn, self.staff, "DEMO-001")  # 4. finalized list
        self.assertEqual([(e["final_name"], e["document_id"], e["page_number"]) for e in final],
                         [("ExampleMed", document_id, 1)])


if __name__ == "__main__":
    unittest.main()
