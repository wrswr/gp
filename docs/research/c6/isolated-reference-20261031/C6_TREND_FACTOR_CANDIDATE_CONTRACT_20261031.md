# C6 trend and multifactor candidate contract — 2026-10-31

Status: first isolated implementation increment; static review and contract
execution are pending. This is a research-only candidate, not a production
recommendation or performance claim.

## Ownership and boundaries

- Sole new code owner/path: `research/c6_trend_factor_candidate.py`.
- Reuses the frozen daily registry in `analysis/factors/registry.py` and consumes
  evidence produced by `analysis/factors/daily.py`.
- Does not edit or call the P6 Qlib runner/adapter, install or import Qlib,
  access providers, read a production database, start services, or write market
  data. C6 and P6 remain separate until a separately reviewed integration card.
- All six registered P0 factors are used: 3/5/20-session returns, 20-session
  moving-average deviation, ATR14/close, and 20-session log-return volatility.
  Higher cross-sectional percentiles are used for the first four; lower
  percentiles are preferred for the two risk-scale factors.
- The trend-state rule is descriptive and unvalidated: 20-session return and
  MA20 deviation both positive => `uptrend_candidate`; both negative =>
  `downtrend_candidate`; otherwise `mixed_candidate`. Missing evidence =>
  `unknown`.

## Frozen input contract

The caller supplies a manifest with:

| Field | Requirement |
|---|---|
| `schema_version` | `lumo-c6-trend-factor-candidate-v1` |
| `experiment_id` | Non-empty stable identifier |
| `dataset_kind` | `development`, `validation`, or `confirmation` |
| `decision_as_of` | Timezone-aware timestamp |
| `market_session` | Exact ISO session date shared by every included security |
| `universe_id`, `universe_hash` | Non-empty ID and 64-hex SHA-256 |
| `universe_as_of` | Date or timezone-aware timestamp no later than the market-session date |
| `requested_codes` | Non-empty unique full request; retained in full output |
| `factor_version` | Current registered daily-factor version |
| `factor_weights` | Exact six-factor map, finite nonnegative values summing to 1 |
| `weight_policy_ref` | Non-empty reference to the frozen experiment's rationale/config |

Each evidence item is `{code, evidence}` where `evidence` is the existing daily
factor result. It must declare the expected schema/version, daily frequency,
`declared_p1_reference`, SHA-256 input hashes, an explicit non-provisional
state, and analysis allowed. Date-only `data_as_of` and `last_bar_at` values
are session labels and must match or precede the frozen session as applicable;
timezone-aware timestamp values must not exceed the decision time. `received_at`
is always timezone-aware and must not exceed the decision time. Every factor
must be finite and available for a composite score. Missing, duplicate, future,
wrong-session, or unreferenced items exclude that requested row while retaining
its position in the denominator.

`declared_p1_reference` is a software contract assertion, not cryptographic
proof of the original provider or proof that historical data was knowable at
the time. That stronger source/PIT claim requires a separately audited data
manifest and source evidence. `weight_policy_ref` is likewise a reference; the
caller must freeze and hash the referenced policy before any effect study.

## Output and semantics

The output includes each requested security, exclusion reasons, trend state,
per-factor percentile ranks and coverage counts, an optional-by-eligibility
weighted composite, stable tie-breaking by code, complete requested/eligible/
partial/excluded counts, universe/factor versions, source references, and a
canonical result SHA-256. Composite ranks are computed only for rows with all
six factors. The score is explicitly
`cross_sectional_research_rank_only_not_return_or_probability`. Missing rows
are never silently removed. `effect_status` is always `not_confirmed`.

The implementation does not choose weights, perform industry/size neutrality,
winsorization, backtesting, transaction-cost estimation, label maturity checks,
rolling splits, purging, holdout scoring, or Skill/CLI integration. Those need
separate frozen contracts and implementation ownership. Before any strategy
claim, compare same-universe point-in-time baseline vs trend-only vs factor
increment under identical dates, execution/cost rules, and label-end purging;
report all requested/eligible/missing/excluded denominators, turnover, IC/RankIC,
group returns and a frozen untouched confirmation period.

## Verification state

At the initial contract freeze, no test, import, collection, CLI, Qlib
execution, or data access had been performed. This was a point-in-time status
note and was superseded on 2026-10-31 by the engineering closeout and targeted
synthetic run recorded in `C6_ENGINEERING_CLOSEOUT_20261031.md` (5 passed, 0
failed, 0 skipped). A passing synthetic run proves only this software
contract; actual Qlib training, data readiness, and strategy effect stay
`not_confirmed` until their own gates are met.

## Qlib boundary reference

The official Qlib documentation describes `qrun` as a workflow covering data
loading/processing/slicing, model training/inference, forecast analysis, and
backtest. Its data framework includes handlers and datasets, while strategy and
backtest configurations include execution/cost assumptions. C6 therefore keeps
Lumo's frozen PIT/universe/denominator contract outside the framework and treats
Qlib as an optional isolated research executor; a successful Qlib invocation
alone cannot validate the input history or demonstrate net-of-cost effect.
Sources: [official Qlib data framework](https://qlib.readthedocs.io/en/latest/component/data.html),
[official Qlib workflow](https://github.com/microsoft/qlib/blob/main/docs/component/workflow.rst),
[official strategy/backtest documentation](https://github.com/microsoft/qlib/blob/main/docs/component/strategy.rst).
