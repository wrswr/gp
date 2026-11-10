# C4 supervisor regression run 6

Supervisor executed run `r6` after freezing manifest SHA256 `BB42D8CF0174507B142DD0CCCD39A8C1FC06A349F7924FA8BD7D8EBD8AB6F814`. All 84 locked files matched and the fixed test denominator was 32. Approval `SUP-C4-33dc935f1f7b4b1ca31debe85ee1bf7b` was consumed; no prior approval was reused.

Result: 32 executed, 25 passed, 7 failed, 0 skipped; pytest exit 3; runner failed. Slots 22 and 23 passed after the per-member forecast-hash correction. Slot 31 reached its corrupt-root setup after the malformed input, unknown flag and bad-hash/no-directory checks; the slot as a whole failed at the corrupt-root storage setup, so it is not accepted. Failed slots are 25, 26, 27, 28, 29, 31 and 32.

All seven failed slots encountered guard refusals for integer-descriptor `open` events at `os.fdopen` in the repository writer. Guard recorded 7 protected-write attempts, network=0, child=0. The guard was not modified or bypassed. The denied file descriptors also caused Windows cleanup errors; storage semantics, compact-ID append tests and overall C4 acceptance remain unverified. Full raw stdout, stderr, guard, timing and run manifest are retained in `lab_tmp/portfolio_c4_20261029/runs/r6/`. Broad `data_store` package initialization is outside this test boundary.

The current effect remains not_confirmed; real execution and external gates remain pending. Any further run requires a reviewed safe resolution of the guard/storage contract, a new freeze and a fresh single-use approval; it may not bypass or relax the guard or reuse this approval.
