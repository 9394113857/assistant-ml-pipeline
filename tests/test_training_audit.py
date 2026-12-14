import unittest

import pandas as pd

from intent_scope import prepare_training_data


class TestTrainingAuditEligibility(unittest.TestCase):
    def make_frame(self):
        rows = []
        for index in range(10):
            rows.append({
                "user_message": f"Add this item {index}",
                "actual_intent": "add_to_cart",
                "reviewer_user_id": 101,
                "reviewed_at": "2026-12-12T10:00:00",
            })
            rows.append({
                "user_message": f"Show my cart {index}",
                "actual_intent": "view_cart",
                "reviewer_user_id": 102,
                "reviewed_at": "2026-12-12T10:01:00",
            })
        return pd.DataFrame(rows)

    def test_audit_complete_rows_reach_dynamic_class_eligibility(self):
        data, report = prepare_training_data(self.make_frame())
        self.assertEqual(len(data), 20)
        self.assertEqual(report["eligible_classes"], ["add_to_cart", "view_cart"])
        self.assertEqual(report["unique_rows_after_deduplication"], 20)

    def test_missing_reviewer_id_excludes_row_and_updates_class_status(self):
        frame = self.make_frame()
        frame.loc[0, "reviewer_user_id"] = None
        data, report = prepare_training_data(frame)
        self.assertEqual(len(data), 10)
        self.assertEqual(set(data["training_intent"]), {"view_cart"})
        self.assertEqual(report["class_report"]["add_to_cart"]["status"], "insufficient_examples")

    def test_missing_review_timestamp_excludes_row_and_updates_class_status(self):
        frame = self.make_frame()
        frame.loc[0, "reviewed_at"] = None
        data, report = prepare_training_data(frame)
        self.assertEqual(len(data), 10)
        self.assertEqual(set(data["training_intent"]), {"view_cart"})
        self.assertEqual(report["class_report"]["add_to_cart"]["status"], "insufficient_examples")

    def test_missing_either_audit_field_excludes_row(self):
        frame = self.make_frame()
        frame.loc[0, "reviewer_user_id"] = None
        frame.loc[1, "reviewed_at"] = None
        data, report = prepare_training_data(frame)
        self.assertEqual(len(data), 0)
        self.assertEqual(report["reviewed_intent_classes"], 2)

    def test_blank_message_and_intent_are_excluded(self):
        frame = pd.DataFrame([
            {
                "user_message": "   ",
                "actual_intent": "add_to_cart",
                "reviewer_user_id": 101,
                "reviewed_at": "2026-12-12T10:00:00",
            },
            {
                "user_message": "Show my cart",
                "actual_intent": " ",
                "reviewer_user_id": 102,
                "reviewed_at": "2026-12-12T10:01:00",
            },
        ])
        data, _ = prepare_training_data(frame)
        self.assertTrue(data.empty)

    def test_audit_columns_are_required(self):
        frame = self.make_frame().drop(columns=["reviewer_user_id"])
        with self.assertRaisesRegex(ValueError, "reviewer_user_id"):
            prepare_training_data(frame)


if __name__ == "__main__":
    unittest.main()
