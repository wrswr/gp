# C6 current-source container refresh — run-51 (2026-11-07)

- Rebuilt and force-recreated only the `lumo-trade` application service from the current `E:\lumo-trade` Compose build context:
  `docker compose -f E:\lumo-trade\compose.yaml up -d --build --force-recreate lumo-trade`
- The old `lumo-trade` application container was replaced. Current container ID: `6296e41d48607316589f4d0307102ce3bbcca1d62f5f4cab304da006b4650746`; image ID: `sha256:cbdab75360f060225a8ecc928554789cdea350fccf2cf88ea4b49db99526bb4e`; health: `healthy`.
- Runtime user data remains mounted from `E:\lumo-trade\runtime` to `/data/user`; app port is bound to `127.0.0.1:7070`.
- Verified `GET /api/c6/f3-evidence-summary` returns HTTP 200 and the current summary SHA-256 `42bd4a2b2afa5e7ad5f6e2e9ad0f280c91deb29733609b0eefb1961e5c5ed09e`. API status remains F3 `not_accepted`, F4 `not_confirmed`.
- Focused regression: `tests/test_c6_f3_evidence_summary.py` and `tests/test_c6_f5_research_summary.py`, 14 passed, 0 failures; source and test hashes did not drift during the test. Log SHA-256: `04035BAEB33BE8829ED4529DC735C0E54A01419F836FE8FDFC8814ABBCD87EAF`.
- Desktop Chrome screenshot shows the F3 evidence card and current non-acceptance gates. The mobile screenshot still shows horizontal clipping; mobile visual acceptance is therefore open and is not counted as passed.
- Other containers were left untouched (`lumo-trade-natapp` is unrelated; `lumo-trade-intraday-monitor` was already exited).

This is a current-source container refresh and focused UI/API regression only. It does not admit the exploratory R05 dataset as a trusted source and does not confirm prospective forecast effectiveness.
