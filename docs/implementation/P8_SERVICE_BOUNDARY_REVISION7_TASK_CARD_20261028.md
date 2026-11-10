# P8 service boundary Rev7 — minimal closeout correction

Supervisor-authorized current-package correction, 2026-10-28. Preserve completed Rev6B run and its exact evidence. This card does not reopen P1-P6 or change the tested route/template/chart.

## Owner and exact scope

W3 is sole source writer. Only webui/services/intraday_review_service.py may change. Required before SHA-256: 1AB561939B4F995C463E29E874E7C840ABA8884DD76459AC1C4F1451D6E190DD. Any mismatch stops writing. Supervisor owns this card; lead owns all lab fixtures/tests/manifest/plan/runner. W1/W2 perform read-only review. No tests until source stopped and review closed; then only lead under separate exact one-run approval.

## Defect and minimum correction

The mapper contract says evaluations are copied only from the identity-matched top-level journal evaluation. Lines106-109 currently fall back to raw prediction evaluation when top-level evaluation is missing, and matched predictions use dict(raw), allowing nested label fields to leak. The actual Rev6A route sanitizes its inputs, but the service API itself violates its documented contract.

1. Remove only the conditional fallback from raw.get/evaluation; retain the existing same-ID top-level evaluations lookup.
2. Set prediction_payload=without_label_evidence(raw) for both matched and unmatched branches, reusing the existing forecast allowlist.
3. Update that helper docstring to describe projection for all predictions. No other behavior, signatures, evidence provenance, imports or dependencies change.

Do not edit route/template/chart, research code, P3/P5/P6, guard or runner. Do not run Python, tests, service, provider or browser. Report before/after SHA and exact diff, then stop.

## Existing-slot acceptance

Keep P8=30, total=184, and all original identities/denominators. Lead expands same_snapshot_no_labels within its existing slot: identity matches, top-level evaluation={}, prediction embeds mature evaluation/actual/return/label bait. Returned evaluation={} and evaluation/maturity remain unknown, with no bait anywhere in serialized output. In same_snapshot_evaluation/mature existing slots, top-level actual is preserved and embedded bait is absent from prediction/output. Retain all route Rev6A/Rev6B regressions and real mock call assertions.

W1/W2 review scope is only service before/after diff, fallback removal, matched/unmatched forecast projection and preservation of authoritative top-level evaluation. No source writes or test runs. Lead refreshes final source/card/review/test hashes using original manifest status enum prepared_for_supervisor_review, never puts mutable manifest hashes inside plan text, and retains immutable prior runs/approvals. No execution before supervisor approval.