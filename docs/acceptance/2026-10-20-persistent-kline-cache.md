# Persistent incremental K-line cache

## Purpose

Reduce repeated K-line downloads and reuse history across server restarts without
presenting stale provider data as current or mixing providers with different
price adjustment bases.

## Data flow

1. Key each cache bundle by provider, six-digit stock code, and Sina interval.
2. On a cache miss or incomplete requested history, request the full requested
   bar window and persist it in SQLite `kv_cache` under `provider_kline_v1`.
3. For a fresh cache (under 60 seconds), return its last requested bars without
   contacting Sina.
4. For a complete but expired cache, fetch an overlapping tail (24 daily bars
   or 100 intraday bars), merge by timestamp so corrected bars replace prior
   rows, and keep at most 1,000 bars per stock/interval.
5. If the cache is older than the backfill window (14 days for daily, 2 days
   for intraday), request the full requested window to reduce the chance of
   gaps after downtime.
6. If Sina fails, try the existing efinance fallback. If that also fails,
   return the old Sina cache with `data_stale=true`, its age, a stale source
   label, and a user-facing message. Inactive cache keys older than 180 days
   are pruned once per process day.

The persistent Sina cache is separate from the shared `ohlcv` table because
Sina and Eastmoney/efinance may use different adjustment bases. Live quotes are
overlaid only on the response copy and are not written into the provider cache.

## Conclusion and history policy

This change caches raw provider bars, not final stock scores or recommendations.
Technical indicators and dependent analysis are recalculated from the latest
bars on each request. That avoids carrying forward a conclusion after its input
bars changed. Existing prediction snapshots remain the audit history; a new
analysis should create a new snapshot rather than rewriting an older one.

## Limitations

- The first request for a stock/interval still downloads its requested history.
- After a short outage the overlapping tail is used; after a longer outage the
  requested window is fetched again. The cache does not guarantee a complete
  multi-year history unless that window was requested and supplied by Sina.
- No cache can make an unavailable provider current. Stale fallback is marked
  explicitly and downstream callers should honor `data_stale`.
- Fundamental, news, and full-analysis result caches are not changed by this
  module; they need source-specific freshness and invalidation rules.

## Files

- `data_store/kline_cache_repo.py`: SQLite-backed storage and pruning.
- `webui/services/kline_service.py`: seed, freshness, overlap merge, fallback,
  and response provenance.
