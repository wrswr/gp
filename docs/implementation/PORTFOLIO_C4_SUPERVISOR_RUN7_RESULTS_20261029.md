# C4 supervisor run 7

Supervisor executed the 32 fixed cases after descriptor cleanup, with manifest SHA256 `803109EB54BD449B979ACB19C77CA0C1F5C75990453CE5A32A1637D2D1326B34` and fresh consumed approval `SUP-C4-c6f221be8818488cbe4afdb2e5ae04fc`. All 94 locked files matched before launch. Full raw evidence is retained in `lab_tmp/portfolio_c4_20261029/runs/r7/`.

Result: 25 passed, 7 failed, 0 skipped, pytest exit 3, runner failed. Slots 25–29, 31 and 32 were denied by the unchanged guard on integer file-descriptor `open`; network and child attempts zero, protected-write attempts seven. Unlike r6, the log has no WinError 32 cleanup errors, consistent with descriptor cleanup; the new explicit cleanup assertion in slot 29 was not reached and is not claimed as passed.

The guard continues to refuse the operation and the run does not establish storage correctness. No guard or execution entry was altered to bypass this refusal. A safe reviewed design is still required before meaningful acceptance; C4 remains unaccepted, effects not_confirmed, external gates pending. Broad `data_store` aggregate initialization remains outside the test boundary.
