# C1 supervisor acceptance — 2026-10-28

Decision: ACCEPTED for the frozen C1 synthetic contract and injectable read-only foundation scope. C1 source is protected from further edits without a separate revision. C2 may now be decomposed under the portfolio implementation sequence.

Supervisor directly read raw pytest output, guard summary, invocation record, acceptance report, original console and consumed token record. All 47 frozen file hashes still match manifest `844D1E32378963267C57536C08A94589C00724C083ED58F625FBFF3A8ECC0E15`. Approval, console and consumed-record hashes match the invocation record.

- Run: `C1-20261028-234612-429c3d83`.
- Actual denominator: 58 collected, 58 passed, 0 failed, 0 skipped; pytest and runner exit 0.
- Guard: network 0, child process 0, protected write 0, blocked paths empty.
- Command: frozen `run_once.ps1 -PythonExe E:/lumo-trade-lab-20261022/lab_tmp/coordinator_isolated_patch_20261023/customer_api/working/lab_tmp/ui-venv/Scripts/python.exe`.
- Start/end: 2026-10-28 23:46:10.391 to 23:46:14.067 +08:00. Wrapper duration 3.6755206 seconds; pytest reports 0.25 seconds. Timing comes from wrapper tool output, not a runner timer.
- Output SHA: `65C34F30A40F0466E9B5808C488161F7C8271D8416D53FCB36C16C1AABDD7AF2`.
- Guard SHA: `51E2D919E3681AF56CAEAE1E7AE04733ABD4FF131256E132D7FD670DAD22D566`.
- Invocation SHA: `DA4E8176B6F0C57822EB5BD69857B7472E306FECA7F5E2C00CD521A1B74663B4`.
- Lead report SHA: `CEDFD6BF6235F4F57C3BECBB933D1E8C413476F8038D0E6A2DB4ED427171AE5D`.

Evidence directory: `lab_tmp/portfolio_c1_20261028/runs/C1-20261028-234612-429c3d83/`. Earlier unsuccessful attempts and their consumed approvals remain preserved. Four earlier test expectation corrections were reviewed against the frozen contract and fixtures; no business source or guard was changed to obtain this pass.

Scope limits: no live provider/account/database, persistence, API/UI integration, scheduler, optimizer, actual order or production deployment acceptance. Live full-candidate and read-only storage integration remains C5 work. No prediction, risk-adjusted return or black-swan protection improvement is established; effect_status remains not_confirmed. Existing real Qlib, Skill CLI and browser evidence gates remain open.
