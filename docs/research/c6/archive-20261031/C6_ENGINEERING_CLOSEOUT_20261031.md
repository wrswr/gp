# C6 engineering increment closeout — 2026-10-31

## Result

The first isolated trend/multifactor candidate increment is implemented and its
targeted synthetic contract suite passes **4/4**. This closes the local software
increment only. C6 strategy effectiveness and real Qlib execution remain
`not_confirmed`; this report makes no return, predictive-power, or production
integration claim.

## Delivered

- `research/c6_trend_factor_candidate.py`: fail-closed candidate construction
  over the registered daily-factor schema; preserves the entire requested
  universe denominator, explicit eligible/partial/excluded counts, future and
  invalid evidence reasons, deterministic per-factor cross-sectional ranks,
  and an explicitly weighted research-only composite.
- `scripts/research_portfolio_c6.py`: local-only CLI that accepts explicit
  evidence under the C6 input root and writes a unique, no-overwrite run
  receipt/artifacts under `lab_tmp/portfolio_c6_20261031/runs/`.
- `.agents/skills/lumo-portfolio-research/SKILL.md`: thin wrapper around the
  C6 CLI and existing C4 portfolio CLI. It forbids data discovery, invented
  weights, trades, and effectiveness claims.
- `tests/test_c6_trend_factor_candidate.py`: five synthetic contract tests for
  denominator/coverage, future evidence, deterministic ranking/explicit
  weights, immutable CLI receipts, and reparse-path rejection.

The market session and date-only `data_as_of`/`last_bar_at` fields are treated
as calendar labels. Timezone-aware timestamps and `received_at` are compared to
the decision timestamp; a date label is checked against the frozen session.
The first runs exposed a bug that compared a session label as an end-of-day UTC
instant to an intraday decision time. The implementation now separates date
labels from availability timestamps; the suite includes an explicit wrong-
session case, and future `received_at` evidence remains rejected.

## Verification record

Command, run from the isolated working root, using the existing local venv:

```powershell
$env:PYTHONDONTWRITEBYTECODE='1'
& 'lab_tmp\\ui-venv\\Scripts\\python.exe' -m pytest -p no:cacheprovider `
  --basetemp='lab_tmp\\portfolio_c6_20261031\\test-runs\\c6-test-20261031-05' `
  'tests\\test_c6_trend_factor_candidate.py' -q
```

Result: exit `0`; **5 passed, 0 failed, 0 skipped** in 0.38 s. Pytest emitted
one environment deprecation warning from the installed `anyio` pytest plugin
(`CallSpec2` alias). Failed runs `c6-test-20261031-02` and `-03`, the earlier
4/4 passing run `-04` against the previous date-handling revision, and the
first attempted run `-01` (no retrievable process result) remain preserved.
Only run `-05` verifies the final code documented here.

The actual module entry point was also invoked with explicit synthetic input
files under `lab_tmp/portfolio_c6_20261031/inputs/`:

```powershell
$env:PYTHONDONTWRITEBYTECODE='1'
& 'lab_tmp\\ui-venv\\Scripts\\python.exe' -m scripts.research_portfolio_c6 `
  --manifest (Resolve-Path 'lab_tmp\\portfolio_c6_20261031\\inputs\\synthetic_cli_smoke_manifest.json').Path `
  --factor-records (Resolve-Path 'lab_tmp\\portfolio_c6_20261031\\inputs\\synthetic_cli_smoke_records.json').Path `
  --run-id synthetic-cli-smoke-20261031-01
```

It exited `0`, wrote a fresh run directory, and reported
`requested=2, eligible=2, partial=0, excluded=0`; both the receipt and result
keep `effect_status=not_confirmed` and `external_gate=pending`. Input SHA-256:
manifest `457FBB47C2B16552350A0AF5F0465DD39C42F231D8DD85137919EA620B8E09A2`,
records `2AAD167BCA144D843AB80FA41899146051674FB7C5ACF84A19F48D287865B32B`.
Output SHA-256: candidate
`87CF0987A0C10F7432B4BFD7039415708DBDE92F773718FFC1E8F2453E7C3D74`, receipt
`2F385C37BF4B88F02B98C170E4E1CAE638F68AFFB7495E0CB71579BFA8F23F26`.

## Source hashes

SHA-256 at closeout:

| File | SHA-256 |
|---|---|
| `research/c6_trend_factor_candidate.py` | `D6F84657CB3D20291F9601F3D3A378AA10AD2A1469B9A918C6B19BC461FF385E` |
| `scripts/research_portfolio_c6.py` | `9EC21D7EC5A1CBB9244D68E62316A2029A35B8217917DDD0654A3E0DE333D754` |
| `tests/test_c6_trend_factor_candidate.py` | `2BFEB69B0F11F8027F5407900BC5C8BF2A831B1AA6B55F449D24A4B76F25135B` |
| `.agents/skills/lumo-portfolio-research/SKILL.md` | `F6C3CDFFF74656292FA9A1D206C49E943FF8BA4A166E8ED0298B8DB3CC5E1C2C` |
| `lab_tmp/portfolio_c6_20261031/C6_TREND_FACTOR_CANDIDATE_CONTRACT_20261031.md` | `C9BBD091BF9EAC2BE6417C89462C58CB67D5B1BAE10A8C80FEC11E5C20D442A9` |

The existing registered factor inputs are unchanged. The frozen P6 Qlib adapter
and runner are also unchanged:

- `research/qlib_adapter.py`: `945A2615600DE93E147C1B916452B36F31D81B57A28D345AEC275B8546C9B521`
- `research/qlib_runner.py`: `AB854AA868AD62E1BA8B254692ACFB341FD282877A25E68743389285A0F5B31A`

## Remaining effect gates

No Qlib process, provider, model training, or backtest ran in this increment.
The local test data are synthetic and cannot establish strategy effectiveness.
Before any effect claim, the research owner must supply and freeze auditable
point-in-time historical constituents and daily inputs, adjustment/calendar
rules, mature forward labels, explicit execution/cost assumptions, and an
untouched confirmation interval. Then compare the same universe and dates for
baseline, trend-only, and multifactor variants with label-end purging and report
coverage, turnover, IC/RankIC, group returns, and after-cost results. A separate
reviewed Qlib execution card and isolated-run approval are required before
running Qlib. Until those gates pass, keep `effect_status=not_confirmed`.
