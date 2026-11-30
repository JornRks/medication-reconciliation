import unittest
from extractor import extract_medication


class TestMedicationExtractor(unittest.TestCase):
    def make_document(self, text):
        return {
            "document_id": "DOC-TEST",
            "source_filename": "synthetic_test.txt",
            "original_text": text,
        }

    def test_complete_record(self):
        document = self.make_document(
            "Medication: ExampleMed\n"
            "Dose: 10 mg\n"
            "Frequency: Once daily\n"
            "Status: Listed as current\n"
        )

        result = extract_medication(document)

        self.assertEqual(result["name"], "ExampleMed")
        self.assertEqual(result["dose"], "10 mg")
        self.assertEqual(result["frequency"], "Once daily")
        self.assertEqual(result["reported_status"], "Listed as current")
        self.assertEqual(result["missing_fields"], [])

    def test_missing_dose_is_flagged(self):
        document = self.make_document(
            "Medication: ExampleMed\n"
            "Frequency: Once daily\n"
            "Status: Listed as current\n"
        )

        result = extract_medication(document)

        self.assertIsNone(result["dose"])
        self.assertIn("dose", result["missing_fields"])

    def test_missing_name_is_rejected(self):
        document = self.make_document(
            "Dose: 10 mg\n"
            "Frequency: Once daily\n"
        )

        with self.assertRaises(ValueError):
            extract_medication(document)

    def test_source_and_review_status(self):
        document = self.make_document("Medication: ExampleMed\n")

        result = extract_medication(document)

        self.assertEqual(result["source_document_id"], "DOC-TEST")
        self.assertEqual(result["source_filename"], "synthetic_test.txt")
        self.assertEqual(result["review_status"], "unreviewed")


if __name__ == "__main__":
    unittest.main()