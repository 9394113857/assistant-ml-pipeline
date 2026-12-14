import hashlib
import json
import os
import sys
from datetime import datetime, timezone

import joblib
import pandas as pd
from sqlalchemy import create_engine, event, text

from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (
    accuracy_score,
    classification_report,
    confusion_matrix,
    f1_score,
    precision_recall_fscore_support,
)
from sklearn.model_selection import train_test_split
from sklearn.pipeline import Pipeline

from intent_scope import (
    MAXIMUM_BASELINE_F1_REGRESSION,
    MAXIMUM_CLASS_IMBALANCE_RATIO,
    MINIMUM_ACCURACY,
    MINIMUM_ELIGIBLE_CLASSES,
    MINIMUM_MACRO_F1,
    MINIMUM_PER_CLASS_RECALL,
    MINIMUM_UNIQUE_EXAMPLES_PER_INTENT,
    RANDOM_STATE,
    SUPPORTED_INTENTS,
    TEST_SIZE,
    prepare_training_data,
)

TABLE_NAME = "public.assistant_training_logs"
SOURCE_MODEL_VERSION = "all_audit_complete_reviewed_versions"
MODEL_PATH = "models/assistant_intent_model.pkl"
MANIFEST_PATH = "models/model_manifest.json"
PRODUCTION_MODEL_PATH = os.getenv("PRODUCTION_MODEL_PATH", "")
PRODUCTION_MODEL_MANIFEST_PATH = os.getenv("PRODUCTION_MODEL_MANIFEST_PATH", "")
MODEL_ID = os.getenv("MODEL_ID", "model-local")
TRAINING_RUN_ID = os.getenv("GITHUB_RUN_ID", "local")
TRAINING_COMMIT = os.getenv("GITHUB_SHA", "local")

training_rows = 0
model_accuracy = "N/A"
eligibility_report = {}


def stop_training(message, status="FAILED"):
    print("\n" + "=" * 68)
    print(f"TRAINING STATUS: {status}")
    print(f"REASON: {message}")
    print("=" * 68)
    print(f"TRAINING_STATUS={status}")
    print(f"TRAINING_ROWS={training_rows}")
    print(f"MODEL_ACCURACY={model_accuracy}")
    print("MODEL_SAVED=false")
    print(f"MODEL_PATH={MODEL_PATH}")
    print("ELIGIBILITY_REPORT_JSON=" + json.dumps(eligibility_report, sort_keys=True))
    sys.exit(0 if status in {
        "INSUFFICIENT_DATA", "INSUFFICIENT_ELIGIBLE_CLASSES", "QUALITY_REJECTED", "NO_NEW_REVIEWED_DATA"
    } else 1)


def enforce_read_only_transaction(connection):
    """Make the current PostgreSQL transaction read-only and verify it."""
    connection.exec_driver_sql("SET TRANSACTION READ ONLY")
    mode = connection.exec_driver_sql("SHOW transaction_read_only").scalar_one()
    if mode != "on":
        raise RuntimeError("PostgreSQL did not confirm a read-only transaction.")


def create_read_only_engine(database_url):
    engine = create_engine(database_url, pool_pre_ping=True)

    @event.listens_for(engine, "begin")
    def set_read_only_for_transaction(connection):
        enforce_read_only_transaction(connection)

    return engine


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main():
    global training_rows, model_accuracy, eligibility_report

    print("\n" + "=" * 68)
    print("ASSISTANT ML — DYNAMIC REGISTERED INTENT TRAINING")
    print("=" * 68)
    print(f"Registered intent classes: {len(SUPPORTED_INTENTS)}")
    print("Registered classes: " + ", ".join(SUPPORTED_INTENTS))
    print(f"Minimum unique reviewed examples per class: {MINIMUM_UNIQUE_EXAMPLES_PER_INTENT}")
    print(f"Minimum eligible classes for multiclass training: {MINIMUM_ELIGIBLE_CLASSES}")
    print(f"Minimum accuracy: {MINIMUM_ACCURACY:.0%}")
    print(f"Minimum macro F1: {MINIMUM_MACRO_F1:.2f}")
    print(f"Minimum per-class recall: {MINIMUM_PER_CLASS_RECALL:.2f}")
    print(f"Candidate model identity: {MODEL_ID}")

    database_url = os.getenv("DATABASE_URL")
    if not database_url:
        stop_training("DATABASE_URL secret is missing.")

    # Fetch every audit-complete reviewed label for the source model version.
    # Registry filtering and invalid-label accounting happen in Python so the
    # report can explain unsupported labels instead of silently hiding them.
    query = text(f"""
        SELECT user_message, actual_intent, reviewer_user_id, reviewed_at, model_version
        FROM {TABLE_NAME}
        WHERE reviewer_user_id IS NOT NULL
          AND reviewed_at IS NOT NULL
          AND actual_intent IS NOT NULL
          AND BTRIM(actual_intent) <> ''
          AND user_message IS NOT NULL
          AND BTRIM(user_message) <> ''
        ORDER BY id ASC
    """)

    engine = None
    try:
        engine = create_read_only_engine(database_url)
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        frame = pd.read_sql(
            query, engine
        )
    except Exception as exc:
        stop_training(
            "Supabase read-only connection or data fetch failed: "
            f"{type(exc).__name__}: {exc}"
        )
    finally:
        if engine is not None:
            engine.dispose()

    try:
        data, eligibility_report = prepare_training_data(frame)
    except ValueError as exc:
        stop_training(str(exc), status="QUALITY_REJECTED")

    # Hash only the deduplicated eligible training pairs. This detects new
    # examples and reviewed label corrections without storing message text
    # in the run snapshot or retraining on duplicate/invalid-only changes.
    reviewed_training_pairs = sorted({
        f"{row.user_message}\\0{row.training_intent}"
        for row in data.itertuples(index=False)
    })
    reviewed_dataset_sha256 = hashlib.sha256(
        "\\n".join(reviewed_training_pairs).encode("utf-8")
    ).hexdigest()
    eligibility_report["reviewed_dataset_sha256"] = reviewed_dataset_sha256

    # Persist a compact, non-sensitive count snapshot so the next scheduled
    # run can report class-by-class growth without copying user messages.
    os.makedirs("reports", exist_ok=True)
    snapshot = {
        "captured_at_utc": datetime.now(timezone.utc).isoformat(),
        "registered_intent_classes": eligibility_report["registered_intent_classes"],
        "reviewed_intent_classes": eligibility_report["reviewed_intent_classes"],
        "eligible_intent_classes": eligibility_report["eligible_intent_classes"],
        "reviewed_unique_examples_per_intent": eligibility_report["unique_messages_per_intent"],
        "invalid_label_rows": eligibility_report["invalid_label_rows"],
        "conflicting_label_rows": eligibility_report["conflicting_label_rows"],
        "rows_fetched": eligibility_report["rows_fetched"],
        "reviewed_dataset_sha256": reviewed_dataset_sha256,
    }
    with open("reports/training_snapshot.json", "w", encoding="utf-8") as output:
        json.dump(snapshot, output, indent=2, sort_keys=True)
        output.write("\n")

    training_rows = int(len(data))

    previous_snapshot_path = os.getenv("PREVIOUS_TRAINING_SNAPSHOT", "")
    if previous_snapshot_path and os.path.isfile(previous_snapshot_path):
        try:
            with open(previous_snapshot_path, encoding="utf-8") as previous_file:
                previous_snapshot = json.load(previous_file)
            previous_dataset_hash = previous_snapshot.get("reviewed_dataset_sha256")
            if previous_dataset_hash:
                unchanged_dataset = previous_dataset_hash == reviewed_dataset_sha256
            else:
                previous_counts = previous_snapshot.get("reviewed_unique_examples_per_intent", {})
                current_counts = eligibility_report.get("unique_messages_per_intent", {})
                new_examples = sum(
                    max(0, int(current_counts.get(intent, 0)) - int(previous_counts.get(intent, 0)))
                    for intent in set(current_counts) | set(previous_counts)
                )
                unchanged_dataset = new_examples == 0
            if unchanged_dataset:
                stop_training(
                    "The eligible reviewed training dataset has not changed since the previous successful run. "
                    "Duplicate retraining skipped; existing model remains unchanged.",
                    status="NO_NEW_REVIEWED_DATA",
                )
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            print(f"Previous snapshot could not be used for deduplication: {type(exc).__name__}: {exc}")

    print("\nDYNAMIC CLASS ELIGIBILITY")
    print(json.dumps(eligibility_report, indent=2, sort_keys=True))
    for intent, details in eligibility_report["class_report"].items():
        print(
            f"CLASS_STATUS={intent}|{details['status']}|"
            f"reviewed={details['reviewed_unique_examples']}|"
            f"required={details['minimum_required']}|"
            f"additional={details['additional_examples_needed']}"
        )

    eligible_classes = list(eligibility_report["eligible_classes"])
    if len(eligible_classes) < MINIMUM_ELIGIBLE_CLASSES:
        stop_training(
            f"Only {len(eligible_classes)} class(es) meet the reviewed-data threshold; "
            f"at least {MINIMUM_ELIGIBLE_CLASSES} are required. Existing production "
            "artifact remains unchanged.",
            status="INSUFFICIENT_ELIGIBLE_CLASSES",
        )

    eligible_counts = [
        int(eligibility_report["unique_messages_per_intent"][intent])
        for intent in eligible_classes
    ]
    class_imbalance_ratio = max(eligible_counts) / min(eligible_counts)
    print(f"Class balance ratio (max/min): {class_imbalance_ratio:.2f}")
    if class_imbalance_ratio > MAXIMUM_CLASS_IMBALANCE_RATIO:
        stop_training(
            f"Class imbalance ratio {class_imbalance_ratio:.2f} exceeds "
            f"the maximum {MAXIMUM_CLASS_IMBALANCE_RATIO:.2f}.",
            "QUALITY_REJECTED",
        )

    X = data["user_message"]
    y = data["training_intent"]
    try:
        X_train, X_test, y_train, y_test = train_test_split(
            X, y, test_size=TEST_SIZE, random_state=RANDOM_STATE, stratify=y
        )
    except ValueError as exc:
        stop_training(
            f"Stratified train/test split could not be created: {exc}",
            status="INSUFFICIENT_DATA",
        )

    model = Pipeline([
        ("tfidf", TfidfVectorizer(ngram_range=(1, 2))),
        ("classifier", LogisticRegression(
            max_iter=3000, class_weight="balanced", random_state=RANDOM_STATE
        )),
    ])

    try:
        model.fit(X_train, y_train)
        predictions = model.predict(X_test)
        probabilities = model.predict_proba(X_test)
    except Exception as exc:
        stop_training(f"Model training or prediction failed: {type(exc).__name__}: {exc}")

    accuracy = float(accuracy_score(y_test, predictions))
    macro_f1 = float(f1_score(
        y_test, predictions, labels=eligible_classes, average="macro", zero_division=0
    ))
    precision, recall, f1_values, support = precision_recall_fscore_support(
        y_test, predictions, labels=eligible_classes, zero_division=0
    )
    per_class = {
        intent: {
            "precision": round(float(precision[index]), 6),
            "recall": round(float(recall[index]), 6),
            "f1": round(float(f1_values[index]), 6),
            "support": int(support[index]),
        }
        for index, intent in enumerate(eligible_classes)
    }
    model_accuracy = f"{accuracy:.4f}"

    print("\nMODEL EVALUATION")
    print(f"Accuracy: {accuracy:.4f}")
    print(f"Macro F1: {macro_f1:.4f}")
    print("Per-class metrics: " + json.dumps(per_class, sort_keys=True))
    print(classification_report(
        y_test, predictions, labels=eligible_classes,
        target_names=eligible_classes, zero_division=0
    ))
    print("Confusion matrix labels: " + ", ".join(eligible_classes))
    print(confusion_matrix(y_test, predictions, labels=eligible_classes).tolist())

    if set(str(label) for label in model.named_steps["classifier"].classes_) != set(eligible_classes):
        stop_training("Trained artifact classes do not match the eligible class list.", "QUALITY_REJECTED")
    if accuracy < MINIMUM_ACCURACY:
        stop_training(
            f"Accuracy {accuracy:.4f} is below {MINIMUM_ACCURACY:.2f}.",
            "QUALITY_REJECTED",
        )
    if macro_f1 < MINIMUM_MACRO_F1:
        stop_training(
            f"Macro F1 {macro_f1:.4f} is below {MINIMUM_MACRO_F1:.2f}.",
            "QUALITY_REJECTED",
        )
    weak_recall = {
        name: metrics["recall"] for name, metrics in per_class.items()
        if metrics["recall"] < MINIMUM_PER_CLASS_RECALL
    }
    if weak_recall:
        stop_training(
            "Per-class recall is below the required threshold: "
            + json.dumps(weak_recall, sort_keys=True),
            "QUALITY_REJECTED",
        )

    baseline_metrics = {"available": False, "comparison_classes": [], "macro_f1": None}
    if PRODUCTION_MODEL_PATH and os.path.isfile(PRODUCTION_MODEL_PATH):
        try:
            if PRODUCTION_MODEL_MANIFEST_PATH and os.path.isfile(PRODUCTION_MODEL_MANIFEST_PATH):
                with open(PRODUCTION_MODEL_MANIFEST_PATH, encoding="utf-8") as manifest_file:
                    production_manifest = json.load(manifest_file)
                expected_baseline_hash = production_manifest.get("artifact", {}).get("sha256")
                if not expected_baseline_hash or sha256_file(PRODUCTION_MODEL_PATH) != expected_baseline_hash:
                    raise ValueError("Production baseline artifact does not match its manifest SHA-256.")
            else:
                production_manifest = None

            baseline = joblib.load(PRODUCTION_MODEL_PATH)
            baseline_classes = getattr(baseline, "classes_", None)
            if baseline_classes is None:
                baseline_classes = baseline.named_steps["classifier"].classes_
            if production_manifest is not None and set(production_manifest.get("classes", [])) != set(str(x) for x in baseline_classes):
                raise ValueError("Production baseline classes do not match its manifest.")
            comparison_classes = sorted(set(str(x) for x in baseline_classes) & set(eligible_classes))
            if len(comparison_classes) >= 2:
                mask = y_test.isin(comparison_classes)
                baseline_predictions = baseline.predict(X_test[mask])
                candidate_predictions = model.predict(X_test[mask])
                baseline_f1 = float(f1_score(
                    y_test[mask], baseline_predictions,
                    labels=comparison_classes, average="macro", zero_division=0
                ))
                candidate_f1 = float(f1_score(
                    y_test[mask], candidate_predictions,
                    labels=comparison_classes, average="macro", zero_division=0
                ))
                baseline_metrics = {
                    "available": True,
                    "comparison_classes": comparison_classes,
                    "macro_f1": round(baseline_f1, 6),
                    "candidate_macro_f1": round(candidate_f1, 6),
                    "regression": round(baseline_f1 - candidate_f1, 6),
                }
                if candidate_f1 < baseline_f1 - MAXIMUM_BASELINE_F1_REGRESSION:
                    stop_training(
                        "Candidate model regressed against the production baseline: "
                        + json.dumps(baseline_metrics, sort_keys=True),
                        "QUALITY_REJECTED",
                    )
        except Exception as exc:
            stop_training(
                f"Production baseline comparison failed safely: {type(exc).__name__}: {exc}",
                "QUALITY_REJECTED",
            )

    try:
        os.makedirs(os.path.dirname(MODEL_PATH), exist_ok=True)
        joblib.dump(model, MODEL_PATH)
        if not os.path.isfile(MODEL_PATH) or os.path.getsize(MODEL_PATH) == 0:
            stop_training("The model artifact is missing or empty.")
        verified_model = joblib.load(MODEL_PATH)
        verified_classes = sorted(
            str(label) for label in verified_model.named_steps["classifier"].classes_
        )
        if verified_classes != sorted(eligible_classes):
            stop_training("Saved model failed dynamic class verification.", "QUALITY_REJECTED")

        artifact_hash = sha256_file(MODEL_PATH)
        manifest = {
            "schema_version": 1,
            "model_id": MODEL_ID,
            "source_model_version": SOURCE_MODEL_VERSION,
            "trained_at_utc": datetime.now(timezone.utc).isoformat(),
            "training_run_id": str(TRAINING_RUN_ID),
            "training_repository": os.getenv("GITHUB_REPOSITORY", "local"),
            "training_commit": TRAINING_COMMIT,
            "registered_class_count": eligibility_report["registered_intent_classes"],
            "trained_class_count": len(eligible_classes),
            "classes": verified_classes,
            "class_counts": {
                name: eligibility_report["class_report"][name]["reviewed_unique_examples"]
                for name in verified_classes
            },
            "metrics": {
                "accuracy": round(accuracy, 6),
                "macro_f1": round(macro_f1, 6),
                "class_imbalance_ratio": round(class_imbalance_ratio, 6),
                "maximum_class_imbalance_ratio": MAXIMUM_CLASS_IMBALANCE_RATIO,
                "per_class": per_class,
                "production_baseline": baseline_metrics,
            },
            "artifact": {
                "path": "models/assistant_intent_model.pkl",
                "sha256": artifact_hash,
            },
        }
        with open(MANIFEST_PATH, "w", encoding="utf-8") as output:
            json.dump(manifest, output, indent=2, sort_keys=True)
            output.write("\n")
        with open(MANIFEST_PATH, encoding="utf-8") as source:
            verified_manifest = json.load(source)
        if verified_manifest["artifact"]["sha256"] != sha256_file(MODEL_PATH):
            stop_training("Model manifest SHA-256 verification failed.")
    except Exception as exc:
        stop_training(f"Model artifact save/verification failed: {type(exc).__name__}: {exc}")

    eligibility_report["trained_intent_classes"] = len(eligible_classes)
    eligibility_report["model_classes"] = eligible_classes

    print("\nFINAL TRAINING REPORT")
    print(f"Training rows: {training_rows}")
    print(f"Intent categories: {len(eligible_classes)}")
    print(f"Eligible classes: {', '.join(eligible_classes)}")
    print(f"Accuracy: {accuracy:.4f}")
    print(f"Macro F1: {macro_f1:.4f}")
    print(f"Model identity: {MODEL_ID}")
    print(f"Artifact SHA-256: {artifact_hash}")
    print("Model saved: YES")
    print("TRAINING_STATUS=TRAINED")
    print("MODEL_SAVED=true")
    print(f"MODEL_ACCURACY={accuracy:.4f}")
    print(f"MODEL_MACRO_F1={macro_f1:.4f}")
    print(f"CLASS_IMBALANCE_RATIO={class_imbalance_ratio:.4f}")
    print(f"TRAINING_ROWS={training_rows}")
    print(f"MODEL_PATH={MODEL_PATH}")
    print(f"MODEL_ID={MODEL_ID}")
    print(f"ARTIFACT_SHA256={artifact_hash}")
    print("ELIGIBILITY_REPORT_JSON=" + json.dumps(eligibility_report, sort_keys=True))


if __name__ == "__main__":
    main()
