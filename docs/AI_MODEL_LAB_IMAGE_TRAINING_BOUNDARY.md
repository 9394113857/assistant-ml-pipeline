# AI Model Lab — Image Training Boundary

**Status:** Proposed architecture only. This document does not add training code or dependencies.

## Keep the current NLP pipeline intact
The existing assistant-ml-pipeline trains the ecommerce text-intent classifier from reviewed text examples and produces an artifact for Assistant-Service. The AI Model Lab image classifier is a separate workload with different inputs, preprocessing, labels, evaluation and artifact format.

Do not reuse five-intent text labels as image classes, replace/overwrite the text-intent artifact, add image binaries to the text-intent dataset, or make an image-model release change the chatbot NLP runtime implicitly.

## Proposed image-training contract
Input: temporary session/project identifier, dynamically defined class identifiers and names, private image-object references authorized by Assistant-Service, and validated training configuration.

Processing:
1. Verify the session is active and owned.
2. Read only authorized image objects.
3. Validate image decodability and dimensions.
4. Build deterministic train/validation splits with reproducible seeds.
5. Apply documented preprocessing and augmentation.
6. Train a multi-class classifier from the user's classes.
7. Evaluate on held-out data and report accuracy/loss plus per-class precision, recall and F1 when sample counts permit.
8. Save model metadata and artifacts privately.
9. Return real terminal status and metrics to Assistant-Service.

A transfer-learning approach such as MobileNetV2 may be evaluated, but is not approved as a fixed implementation until dependency/runtime and resource budgets are tested.

## Artifact lifecycle
Image model artifacts are temporary in the initial MVP. Store outside Git and public static assets; associate with temporary session/training run; restrict access to the owning session; delete on logout cleanup and session expiry. Do not create permanent version history or model registry in this phase.

Future saved-project mode may introduce immutable model versions, retention policies, lineage, reproducibility metadata and rollback. That is a separate design.

## Operational safeguards
- Never log image bytes, private object URLs, credentials or raw user content.
- Enforce limits on image count, total bytes, image dimensions, class count, epochs and job duration.
- Avoid unbounded parallel training on the web process.
- Select a background worker/queue only after deployment and cost review.
- Make job cancellation and cleanup safe when a user logs out mid-training.
- A failed/insufficient run must not replace an existing model or be presented as successful.

## Test expectations
- Unit tests for label mapping, image decoding, preprocessing, split reproducibility and metric calculation.
- Integration tests for private-object access and session ownership.
- Regression tests proving existing text-intent training output and artifact naming are unchanged.
- Resource smoke tests on the intended worker runtime before enabling production training.
