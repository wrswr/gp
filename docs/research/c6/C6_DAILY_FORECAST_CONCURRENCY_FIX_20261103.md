# Daily forecast archive concurrent-create idempotency fix — 2026-11-03

## Change

`DailyForecastRepository.create_snapshot` now serializes the forecast-ID existence check and first write with the repository's cross-process file-lock mechanism. The lock is kept outside `daily-forecast-v1/`, so archive enumeration still sees only forecast directories. Concurrent identical retries now return one `created` and `duplicate_identical` for the remaining callers; a conflicting identity still fails closed. This prevents two workers from racing between `folder.exists()` and `folder.mkdir()` and leaking `FileExistsError` for a valid idempotent retry.

## Verification

Command:

```powershell
.\.venv-intraday\Scripts\python.exe -m pytest -q tests/test_daily_forecast_repo.py tests/test_daily_forecast_application_service.py
```

Final result: **13 passed, 0 failed**. Coverage includes eight simultaneous threads and two independent spawned Python processes submitting the same immutable snapshot; both paths assert one creation, duplicate-identical responses for all retries, and a readable verified snapshot. The application-service regression suite also passed.

## Retained attempts

- Before adding the process-level case, the repository and application-service suites passed **12/12** with the thread-level case.
- The first run after adding the process-level test failed **6 setup cases** because a test-helper insertion accidentally moved the snapshot fixture's return block into the worker function. The implementation was not the cause; the test fixture was corrected. The corrected complete run is the 13/13 result above.

## Source hashes

- `data_store/daily_forecast_repo.py`: `7ef45f26ab60f08867c9a938326d1fb7bb941feeaaf9cb31f6bbfa91f194cabf`
- `tests/test_daily_forecast_repo.py`: `f4fd7318e89902366c104a85ae9ee43676a0f7a0e19f38175eb9dd0d40455911`

This is a local concurrency/idempotency hardening for forecast snapshot retention. It does not establish trusted market-source provenance, point-in-time completeness, model validity, or F4 real forecast effectiveness. Those remain `not_confirmed`.

## Label append race follow-up

A second review found the same check-then-append race in `append_label_event`: two processes could both observe no label for a horizon and append different mature labels without a supersedes link. The revision-lineage validation and duplicate-ID check now run inside the per-label-stream cross-process lock with the append. Conflicting mature labels for one horizon therefore serialize; after the first append, the second is rejected unless it explicitly supersedes the existing event.

The focused regression was rerun after this change:

```powershell
.\\.venv-intraday\\Scripts\\python.exe -m pytest -q tests/test_daily_forecast_repo.py tests/test_daily_forecast_application_service.py
```

Final result: **14 passed, 0 failed**, including two independent spawned Python processes racing distinct mature labels for horizon 1. Exactly one append succeeds and the other receives the frozen lineage rejection; the archive contains one horizon-1 label. Earlier attempts are preserved above. Current source hashes:

- `data_store/daily_forecast_repo.py`: `7ef45f26ab60f08867c9a938326d1fb7bb941feeaaf9cb31f6bbfa91f194cabf`
- `tests/test_daily_forecast_repo.py`: `CE454BE6F09AE200AD433646BD5A24CDBE5CA82209269C0DEB227B3DC41CFA5C`



## Idempotent label retry and Windows lock contention follow-up

A focused retry case found that an identical mature-label retry was rejected by the existing-horizon rule before it could reach the duplicate-ID check. The locked validation order now recognizes byte-identical event-ID/content retries first (`duplicate_identical`), while still rejecting a changed payload under the same ID and requiring `supersedes` for a distinct replacement event.

The cross-process label-race test also exposed that Windows `msvcrt.LK_LOCK` can stop retrying after its short built-in window and raise `PermissionError` under spawned-worker contention. The Windows lock path now retries nonblocking acquisition on recognized lock-contention errors, sleeping briefly; unrelated errors still propagate. Unix `flock` behavior is unchanged.

A run before the Windows retry adjustment failed 1 of 15 due that lock acquisition timeout; the final rerun passed **15/15**:

```powershell
.\\.venv-intraday\\Scripts\\python.exe -m pytest -q tests/test_daily_forecast_repo.py tests/test_daily_forecast_application_service.py
```

Coverage now includes same-content mature-label retry, changed-content same-ID rejection, two-process same-horizon conflict serialization, and snapshot-create concurrency in threads and processes. Current source hashes:

- `data_store/daily_forecast_repo.py`: `7ef45f26ab60f08867c9a938326d1fb7bb941feeaaf9cb31f6bbfa91f194cabf`
- `tests/test_daily_forecast_repo.py`: `e6135d180a41467ee9e28df44e87fdf76d377894407cbea811cf1fc6868e03a6`




