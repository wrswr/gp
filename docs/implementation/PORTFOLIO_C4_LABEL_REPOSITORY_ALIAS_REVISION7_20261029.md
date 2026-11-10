# C4 repository/evaluator label-alias alignment — minimal revision 7

Status: AUTHORIZED narrow correction to W1-owned `analysis/portfolio/forecast.py` only. A read-only reviewer compared it with the repository's accepted maturity-label identity aliases. No tests, imports, CLI, or runner before all sources/reviews freeze and a fresh one-shot approval is issued.

## Finding

`PortfolioSnapshotRepository._label_identity` accepts these alternative names and preserves raw label records: `forecast_sha256` for `forecast_hash`; `target_horizon` for `horizon_sessions`; `target_definition` for `target_definition_version`; `price_basis` or `price_adjustment` for `price_adjustment_basis`; and `units` for `return_units`. The evaluator currently reads only canonical names. A valid stored label using an accepted alternative can therefore fail matching and be misreported as a missing member. The same raw-key comparison in supersession-chain identity can reject or misbind equivalent alternate forms.

## W1 — only `analysis/portfolio/forecast.py`

Before SHA-256: `5CB385BA4EA9E092C939D79E397B0A4A77A9060F56D204F2B0E93BBE51AF2070`.

Normalize the repository-accepted alias groups to canonical identity values for both member matching and supersession-chain checks:

- `forecast_hash` / `forecast_sha256`
- `horizon_sessions` / `target_horizon`
- `target_definition_version` / `target_definition`
- `price_adjustment_basis` / `price_basis` / `price_adjustment`
- `return_units` / `units`

If multiple aliases for one identity field are present, require every present value to be nonempty/valid and mutually equal under the existing field's type/value contract; conflicting, null, blank, or malformed aliases fail closed. An identifiable requested member with malformed/conflicting label identity must classify as invalid/incomplete evidence rather than missing, with stable evidence-audit reason codes and unchanged raw denominators. Preserve all security-alias, label-ID, snapshot/calendar identity, mature-status, supersession, and cutoff behavior from revisions 1–6. Do not alter repository acceptance or source files. Report exact before/after SHA and changed paths. No tests/import/CLI/runner; AST parsing only if needed.
