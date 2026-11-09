# C6 prospective-capture readiness — read-only run-79 (2026-11-07)

## Scope

Read-only verification of the current development container and the prerequisites for starting the registered prospective forecast cohort. No source code or runtime configuration was changed. Runtime account/archive contents, provider, model, and production state were not accessed. No tests, forecast, login, data collection, or archive write was performed.

## Runtime evidence

- Current development container: `6ec2f85ffb1e92be2b3e2b4925564877c3c0a6aa3022c1b0352d5f2de9c6b04d`, image `sha256:5356ce3fec15fe1e58e86a6a2df20b15ee829461df4f5b5602ba87c7238f63ee`, state `running`, health `healthy`.
- Published app binding: `127.0.0.1:7070` only.
- Read-only GETs to `/`, `/research/c6`, `/api/c6/research-summary`, and `/api/c6/f3-evidence-summary` returned HTTP 200.
- `127.0.0.1:18772/research/c6` refused connection and is not this Compose app.
- F4 summary SHA-256: `6352e588412cb3ce923e24aa0d5cf3ae55543fc54bc991eab0da25ebf4ceef00`. It declares retrospective Qlib 0.9.5 replay, 22 sessions (2024-01-02 through 2024-01-31), with effect `not_confirmed`; it is not an archived contemporaneous Lumo forecast cohort.
- F3 summary SHA-256: `cf4656c779d740147b6295bf9ca12d0b6f982c30db2e64531f1413b8fbda6f74`. Qlib 0.9.7 runner integrity is 3,866/3,866, but formal F3 remains `not_accepted` because rights, PIT/knowledge-time, and full corporate-action lineage are not established.

## Prospective start gate

The container does not have `/etc/lumo-c6/daily-evidence`. The application therefore has no root-owned pinned signer, signed source-evidence bundle, signature, or approved signer key at the resolver's configured path. The formal forecast endpoint is intentionally fail-closed without these administrator-provisioned files. This inspection did not enumerate the persistent account archive under `/data/user`; therefore it makes no claim about whether that private archive contains prior rows.

Before starting a genuine prospective cohort, the operator must provision valid source/admission evidence under the fixed root-owned path, ensure an approved model is loaded with stable model/tokenizer identity (for Kronos), and run through the authenticated non-production workflow so immutable contemporaneous input/forecast snapshots are archived. The registered evaluation window is 252 mature sessions; real effect cannot be confirmed until that period and its labels mature.

## Current disposition

- Candidate snapshot retention, daily forecast API/UI and P3 adapter, and display-only after-hours quote path remain implemented with prior regression/browser evidence.
- Container freshness/runtime health is verified; stale port confusion is resolved.
- F3: `not_accepted`.
- F4 actual prospective effect: `not_confirmed`.
- Overall C6: not accepted. No acceptance status was promoted by this run.

## Reproduction

Read-only Docker inspection and host `Invoke-WebRequest` / `Invoke-RestMethod` calls to the four loopback URLs above. No mutating method was sent.
## Exact operator prerequisites from the current resolver

Pinned implementation SHA-256:

- `webui/services/c6_daily_evidence_resolver.py`: `86f4639849dce01ebf27ac1b0295531b4ac768ace84e3547d3d2f61b8e8e0f98`
- `webui/services/daily_forecast_application_service.py`: `6aec3f29ffc745b18b37d6042fc63deece60ce652625382ccfbfea3babd83ed8`
- `webui/services/model_runtime.py`: `29f256ec0d417164f4b15f6a4af9d58f142b8da5b9718c5526e3c84f6f199af9`
- `data_store/daily_forecast_repo.py`: `1d1292482606324ab48136ecfcf376476e5bbaaba42fc3f9187e90bd287124a9`

The configured Linux files must be root-owned regular files, exact mode 0444, non-symlink, under root-owned non-group/world-writable parent directories:

- `/etc/lumo-c6/daily-evidence/approved-signer.sha256`
- `/etc/lumo-c6/daily-evidence/approved-signer.pem`
- `/etc/lumo-c6/daily-evidence/source-bundle.json`
- `/etc/lumo-c6/daily-evidence/source-bundle.sig`

The Ed25519 signature must cover canonical UTF-8 JSON bytes; the signer public-key SHA-256 must match the separately pinned fingerprint. The signed `lumo-c6-daily-source-evidence-v1` bundle must include a valid time window; explicit user/instrument scope; a source contract with dataset `ohlcv_daily`, capability `available`, independently substantiated permission `verified`, event-time `daily_bar_date`, receipt-time `system_observed_only`, adjustment basis (`raw`/`qfq`/`hfq`), source/version/evidence reference and validity; SHA-256 identities for source, feature and adjustment definition; an evidenced ordered exchange calendar with session close instants and three future sessions; per-feature availability instants; and `max_input_age_seconds` in 1..604800.

A signature proves only who signed the bytes; it does not establish upstream data rights, historical PIT completeness, publication-time provenance or a complete corporate-action ledger. Those claims need supporting evidence before `permission_status=verified` is appropriate. For the real Kronos path the running application must also load an identifiable model and tokenizer (both artifact tree SHA-256 values present and stable during inference). B0/B1 are baseline comparators, not a substitute for claiming Kronos predictive effectiveness.
