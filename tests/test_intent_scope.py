import unittest

import pandas as pd

from intent_scope import (
    MINIMUM_UNIQUE_EXAMPLES_PER_INTENT,
    SUPPORTED_INTENTS,
    prepare_training_data,
)


def reviewed(message, intent, reviewer=101):
    return {
        "user_message": message,
        "actual_intent": intent,
        "reviewer_user_id": reviewer,
        "reviewed_at": "2026-12-12T10:00:00",
    }


class DynamicIntentEligibilityTests(unittest.TestCase):
    def test_registry_is_dynamic_catalogue_not_five_class_allowlist(self):
        self.assertGreater(len(SUPPORTED_INTENTS), 5)
        self.assertIn("greeting", SUPPORTED_INTENTS)
        self.assertIn("checkout", SUPPORTED_INTENTS)
        self.assertEqual(len(SUPPORTED_INTENTS), len(set(SUPPORTED_INTENTS)))

    def test_only_registered_labels_are_eligible_and_unknown_labels_reported(self):
        rows = [reviewed(f"Hello {i}", "greeting") for i in range(10)]
        rows += [reviewed(f"Start checkout {i}", "checkout") for i in range(10)]
        rows.append(reviewed("Unregistered label", "made_up_intent"))
        frame = pd.DataFrame(rows)
        cleaned, report = prepare_training_data(frame)
        self.assertEqual(set(cleaned["training_intent"]), {"greeting", "checkout"})
        self.assertEqual(report["invalid_label_rows"], 1)
        self.assertEqual(report["invalid_label_counts"], {"made_up_intent": 1})

    def test_per_class_eligibility_and_additional_examples_are_dynamic(self):
        rows = [reviewed(f"hello {i}", "greeting") for i in range(10)]
        rows += [reviewed(f"checkout {i}", "checkout") for i in range(4)]
        cleaned, report = prepare_training_data(pd.DataFrame(rows))
        self.assertEqual(report["eligible_classes"], ["greeting"])
        self.assertEqual(report["class_report"]["greeting"]["status"], "eligible")
        self.assertEqual(report["class_report"]["checkout"]["status"], "insufficient_examples")
        self.assertEqual(
            report["class_report"]["checkout"]["additional_examples_needed"],
            MINIMUM_UNIQUE_EXAMPLES_PER_INTENT - 4,
        )
        self.assertEqual(set(cleaned["training_intent"]), {"greeting"})

    def test_zero_examples_are_reported_as_pending_review(self):
        _, report = prepare_training_data(pd.DataFrame([
            reviewed("Hello", "greeting"),
        ]))
        self.assertEqual(report["class_report"]["checkout"]["status"], "pending_review")
        self.assertEqual(
            report["class_report"]["checkout"]["additional_examples_needed"],
            MINIMUM_UNIQUE_EXAMPLES_PER_INTENT,
        )

    def test_case_and_whitespace_duplicates_are_removed(self):
        rows = [reviewed(f"hello there {i}", "greeting") for i in range(10)]
        rows.append(reviewed(" HELLO   THERE 0 ", "greeting"))
        cleaned, report = prepare_training_data(pd.DataFrame(rows))
        self.assertEqual(len(cleaned), 10)
        self.assertEqual(report["duplicate_rows_removed"], 1)
        self.assertEqual(cleaned.iloc[0]["user_message"], "hello there 0")

    def test_conflicting_duplicate_labels_are_reported_and_excluded_not_fatal(self):
        rows = [
            reviewed("check my order", "show_orders"),
            reviewed(" CHECK   MY ORDER ", "track_order"),
        ]
        rows += [reviewed(f"hello {i}", "greeting") for i in range(10)]
        cleaned, report = prepare_training_data(pd.DataFrame(rows))
        self.assertEqual(len(cleaned), 10)
        self.assertEqual(set(cleaned["training_intent"]), {"greeting"})
        self.assertEqual(report["conflicting_message_count"], 1)
        self.assertEqual(report["conflicting_label_rows"], 2)

    def test_rows_without_review_audit_fields_are_excluded(self):
        rows = [reviewed(f"Hello {i}", "greeting") for i in range(10)]
        rows.append({
            "user_message": "unreviewed checkout",
            "actual_intent": "checkout",
            "reviewer_user_id": None,
            "reviewed_at": None,
        })
        cleaned, report = prepare_training_data(pd.DataFrame(rows))
        self.assertEqual(len(cleaned), 10)
        self.assertEqual(report["reviewed_intent_classes"], 1)

    def test_missing_required_columns_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "missing required columns"):
            prepare_training_data(pd.DataFrame([{"user_message": "hello"}]))


if __name__ == "__main__":
    unittest.main()
