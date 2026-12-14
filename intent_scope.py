"""Dynamic, registry-bounded intent eligibility for supervised model training.

The catalogue mirrors Assistant-Service's SUPPORTED_REVIEW_INTENTS. A database
label alone never expands the model: a class must first be registered and
handled by Assistant-Service, then mirrored here through a reviewed code PR.
"""
import re

import pandas as pd

SUPPORTED_INTENTS = (
    "add_to_cart",
    "assistant_about",
    "assistant_identity",
    "cancel_order",
    "checkout",
    "checkout_confirm",
    "cheaper_product",
    "clarification",
    "costliest_product",
    "general_knowledge",
    "greeting",
    "product_advice",
    "product_alternatives",
    "product_category",
    "product_compare",
    "product_detail",
    "product_price",
    "product_stock",
    "recommend_product",
    "show_order_details",
    "show_orders",
    "show_products",
    "track_order",
    "unknown",
    "view_cart",
    "weather",
)

# Preserve the original five-class tuple for older imports. New training
# eligibility always uses SUPPORTED_INTENTS.
INITIAL_INTENTS = (
    "add_to_cart",
    "view_cart",
    "show_orders",
    "track_order",
    "cancel_order",
)

MINIMUM_UNIQUE_EXAMPLES_PER_INTENT = 10
MINIMUM_ELIGIBLE_CLASSES = 2
MINIMUM_ACCURACY = 0.70
MINIMUM_MACRO_F1 = 0.60
MINIMUM_PER_CLASS_RECALL = 0.50
MAXIMUM_CLASS_IMBALANCE_RATIO = 20.0
MAXIMUM_BASELINE_F1_REGRESSION = 0.03
TEST_SIZE = 0.20
RANDOM_STATE = 42


def normalize_message(value):
    """Normalize case and whitespace for duplicate/leakage detection."""
    return re.sub(r"\s+", " ", str(value or "").casefold()).strip()


def prepare_training_data(frame, registered_intents=SUPPORTED_INTENTS):
    """Return eligible reviewed rows and a complete per-class eligibility report.

    Unregistered labels and conflicting duplicate messages are reported and
    excluded. They do not abort otherwise valid training for eligible classes.
    """
    required_columns = {
        "user_message", "actual_intent", "reviewer_user_id", "reviewed_at"
    }
    missing_columns = required_columns.difference(frame.columns)
    if missing_columns:
        raise ValueError(
            "Training data is missing required columns: "
            + ", ".join(sorted(missing_columns))
        )

    registered = tuple(sorted(set(registered_intents)))
    data = frame.copy()
    rows_fetched = len(data)
    data = data.dropna(
        subset=["user_message", "actual_intent", "reviewer_user_id", "reviewed_at"]
    ).copy()
    data["user_message"] = data["user_message"].astype(str).str.strip()
    data["actual_intent"] = data["actual_intent"].astype(str).str.strip().str.casefold()
    data["normalized_message"] = data["user_message"].map(normalize_message)
    data = data[
        (data["normalized_message"] != "") & (data["actual_intent"] != "")
    ].copy()

    unregistered = data[~data["actual_intent"].isin(registered)].copy()
    invalid_label_counts = {
        str(label): int(count)
        for label, count in unregistered["actual_intent"].value_counts().items()
    }
    data = data[data["actual_intent"].isin(registered)].copy()

    duplicate_label_counts = data.groupby("normalized_message")["actual_intent"].nunique()
    conflicting_messages = set(duplicate_label_counts[duplicate_label_counts > 1].index)
    conflicting_rows = data[data["normalized_message"].isin(conflicting_messages)]
    conflict_count = int(len(conflicting_rows))
    data = data[~data["normalized_message"].isin(conflicting_messages)].copy()

    before_deduplication = len(data)
    data = data.drop_duplicates(subset=["normalized_message"], keep="first").reset_index(drop=True)
    duplicate_rows_removed = before_deduplication - len(data)
    data["user_message"] = data["normalized_message"]
    data["training_intent"] = data["actual_intent"]

    counts = {
        intent: int(data["training_intent"].eq(intent).sum())
        for intent in registered
    }
    class_report = {}
    eligible_classes = []
    for intent in registered:
        count = counts[intent]
        if count >= MINIMUM_UNIQUE_EXAMPLES_PER_INTENT:
            status = "eligible"
            eligible_classes.append(intent)
        elif count == 0:
            status = "pending_review"
        else:
            status = "insufficient_examples"
        class_report[intent] = {
            "reviewed_unique_examples": count,
            "minimum_required": MINIMUM_UNIQUE_EXAMPLES_PER_INTENT,
            "additional_examples_needed": max(0, MINIMUM_UNIQUE_EXAMPLES_PER_INTENT - count),
            "status": status,
        }

    eligible_data = data[data["training_intent"].isin(eligible_classes)].copy()
    report = {
        "rows_fetched": rows_fetched,
        "reviewed_rows": int(len(frame.dropna(subset=[
            "user_message", "actual_intent", "reviewer_user_id", "reviewed_at"
        ]))),
        "registered_intent_classes": len(registered),
        "reviewed_intent_classes": sum(1 for count in counts.values() if count > 0),
        "eligible_intent_classes": len(eligible_classes),
        "trained_intent_classes": 0,
        "eligible_classes": eligible_classes,
        "unique_messages_per_intent": counts,
        "class_report": class_report,
        "invalid_label_rows": int(len(unregistered)),
        "invalid_label_counts": invalid_label_counts,
        "conflicting_label_rows": conflict_count,
        "conflicting_message_count": len(conflicting_messages),
        "duplicate_rows_removed": duplicate_rows_removed,
        "unique_rows_after_deduplication": len(data),
        "training_rows_for_eligible_classes": len(eligible_data),
    }
    return eligible_data[["user_message", "actual_intent", "training_intent"]], report
