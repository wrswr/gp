# C2 supervisor baseline

State: contract preparation; no C2 business implementation or test execution authorized yet. C1 accepted by PORTFOLIO_C1_SUPERVISOR_CLOSEOUT_20261028.md and protected.

Supervisor read C2 proposal SHA `7066CE384BF7F35E5228FE4D77F50F9F36065DEBFBE7428D3F19CCA460BABD21` and verified these baseline paths:

| Path | Baseline |
|---|---|
| analysis/portfolio/risk_model.py | absent |
| analysis/portfolio/selection.py | absent |
| analysis/portfolio/allocation.py | absent |
| analysis/portfolio/contracts.py | protected SHA 6AE6B266D59B039F16F0CD592D4DF112232544EE915353DE393B207FA51FD464 |
| webui/services/portfolio_snapshot_service.py | protected SHA DAEC4E66D6ACFBA9D7F939BDB5D38CFFE2F057A23EEB2E3672E2773EECD3C58A |
| analysis/trading_plan.py | protected SHA 8BF88980B67D3BA0EE28F208C632818CA0F682AEBA8EE255D8192469267EC5A7 |

Pending precise contract draft: lead exclusively lab_tmp/portfolio_c2_20261028/c2_exact_contract_draft.md. Pending independent review: W4 exclusively docs/implementation/PORTFOLIO_C2_CONTRACT_REVIEW_W4_20261028.md. Both are preparation-only; reports/active states are not implementation acceptance.

Planned sole implementation owners after supervisor freezes the card: W1 risk_model.py; W2 selection.py; W3 allocation.py. W4 independent review only; lead lab tests/fixtures/guard/runner only; supervisor coordination card/ledger only. Final ownership must be confirmed by exact card SHA and ACK before source edits.

Review gates to resolve before implementation: no circular selection/allocation imports; all JSON fields/identity material and failure states explicit; no missing correlation filled with zero; sample/cutoff/basis and covariance validity explicit; bounded legal allocation without clip-and-renormalize; retained existing/locked holdings, cash, costs and turnover; independent recomputation of constraints; finite deterministic search distinguished from infeasibility proof. Unsupported complex constraints must block explicitly rather than yield feasible status.

All work remains within the authorized working root; production read-only. Only synthetic/mock inputs and lab outputs, no real data/model/service/order calls, dependency installation or deployment. Third-party optimizer adapter remains C3, UI/live storage integration C5, effect research C6. Engineering parameters and outputs do not confirm investment returns; effect_status=not_confirmed.
