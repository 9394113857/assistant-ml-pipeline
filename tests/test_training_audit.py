import unittest

import pandas as pd

from intent_scope import INITIAL_INTENTS, prepare_training_data


class TestTrainingAuditEligibility(unittest.TestCase):
    def make_frame(self):
        return pd.DataFrame(
            [
                {
                    "user_message": "Add this item",
                    "actual_intent": INITIAL_INTENTS[0],
                    "reviewer_user_id": 101,
                    "reviewed_at": "2026-12-12T10:00:00",
                },
                {
                    "user_message": "Show my cart",
                    "actual_intent": INITIAL_INTENTS[1],
                    "reviewer_user_id": 102,
                    "reviewed_at": "2026-12-12T10:01:00",
                },
            ]
        )

    def test_rows_with_both_audit_fields_are_eligible(self):
        data, report = prepare_training_data(self.make_frame())
        self.assertEqual(len(data), 2)
        self.assertEqual(report["unique_rows_after_deduplication"], 2)

    def test_missing_reviewer_id_is_excluded(self):
        frame = self.make_frame()
        frame.loc[0, "reviewer_user_id"] = None
        data, _ = prepare_training_data(frame)
        self.assertEqual(data["user_message"].tolist(), ["Show my cart"])

    def test_missing_review_timestamp_is_excluded(self):
        frame = self.make_frame()
        frame.loc[0, "reviewed_at"] = None
        data, _ = prepare_training_data(frame)
        self.assertEqual(data["user_message"].tolist(), ["Show my cart"])

    def test_missing_either_audit_field_excludes_row(self):
        frame = self.make_frame()
        frame.loc[0, "reviewer_user_id"] = None
        frame.loc[1, "reviewed_at"] = None
        data, report = prepare_training_data(frame)
        self.assertTrue(data.empty)
        self.assertEqual(report["unique_rows_after_deduplication"], 0)

    def test_blank_message_and_intent_are_excluded(self):
        frame = self.make_frame()
        frame.loc[0, "user_message"] = "   "
        frame.loc[1, "actual_intent"] = " "
        data, _ = prepare_training_data(frame)
        self.assertTrue(data.empty)

    def test_audit_columns_are_required(self):
        frame = self.make_frame().drop(columns=["reviewer_user_id"])
        with self.assertRaisesRegex(ValueError, "reviewer_user_id"):
            prepare_training_data(frame)


if __name__ == "__main__":
    unittest.main()
