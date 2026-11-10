# C2 risk numerical-stability revision 2

Date: 2026-10-29 (Asia/Shanghai)

## Authority and scope

W1 may edit only `analysis/portfolio/risk_model.py`, starting from before SHA-256 `53F40B477E9422002BB6A730BE38705F2AD2565B3E014F3E834AEAFF62C8271B`. Do not edit tests, runner, contracts, selection, allocation, or any other file. No imports, probes, pytest, or runner execution during this repair. W4 must independently review the exact after hash before lead creates a new freeze.

## Evidence and diagnosis

Run `C2-20261029-050231-2ce09716` collected 24 tests: 22 passed, 2 failed, 0 skipped. Slots 07 and 18 each overwrite all 60 returns for `CODES[0]` with the identical float `0.01`, then expect its zero-variance exclusion to make the overall requested universe `data_incomplete`. Runtime provenance confirms the exact frozen `risk_model.py` path and SHA above, and a fresh per-run bytecode cache; wrong module path/cache is ruled out for this run.

W1's static trace found that the asset variance calculation accumulates `sum(values)/n`, then sums centered squared differences. Repeated binary floats can yield a rounded mean a few ULPs away from the identical input values, making computed variance a tiny positive number. The `variance <= 0` check then admits a mathematically constant series. The final explicitly-requested-exclusion gate is present, but it cannot fire if the constant asset is incorrectly marked eligible.

## Required minimal correction

Keep the sample-variance estimator and existing data/denominator accounting. Make exactly constant normalized return series yield variance `0.0` before the existing `variance <= 0` exclusion, without adding a broad absolute variance threshold that could reject genuine low-volatility data. A suitable approach is an exact all-values-equal check, optionally paired with `math.fsum` for mean/centered-sum numerical stability. Preserve the existing `asset_variance_nonpositive` reason and overall requested-asset `data_incomplete` gate. Do not change window, sample denominator `n-1`, covariance estimator, ranking, or any unrelated behavior.

## Acceptance conditions before any new test

- W1 stops writing and returns the exact changed-file SHA plus a static diff summary; no test/import/probe evidence is claimed.
- W4 independently reviews that exact source SHA and confirms constant-series handling, sample variance semantics, per-asset diagnostics, and overall requested-asset exclusion gate.
- Lead retains the fixed 24 nonparameterized cases and slots 07/18 assertions. Lead separately fixes the collection denominator guard so provenance uses the actual collected item count and invalid counts stop the run before test execution. Re-freeze all changed files/sidecar/plan with `prepared_for_supervisor_review`, `frozen=true`, `run_approved=false`.
- Supervisor independently rehashes all entries and only then may issue a distinct one-shot approval. The three prior C2 test approvals are spent; never reuse any token.

C2 remains not accepted. C3-C6 remain not started. Effects remain `not_confirmed`.