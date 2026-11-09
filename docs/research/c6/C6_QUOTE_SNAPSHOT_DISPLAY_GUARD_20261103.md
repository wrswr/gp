# C6 quote snapshot display guard — 2026-11-03

## Change

The quote snapshot component is presentation-only. It now always renders `预测输入：禁止`, ignoring any upstream `forecast_input_allowed` flag. This prevents a quote status field from turning a displayed price into an allowed forecast feature or anchor.

The post-close note now matches the server-provided verification marker: when marked, the UI says the server marked the attribute as verified and still states that the quote is display-only; when unmarked, it says the session/post-close attribute was not independently verified. The UI does not itself establish that the server marker is true.

## Verification

Command: `node tests/test_c6_quote_snapshot_ui.cjs`

Result: `C6_QUOTE_SNAPSHOT_UI_OK scenarios=2` (unverified and server-marked post-close cases). The fixture deliberately sets `forecast_input_allowed: true` in both cases and confirms the UI still says `预测输入：禁止`; it also checks escaped provider text, UTC receipt-time labeling, and that rendering does not mutate the payload.

SHA-256:

- `webui/static/lumo_c6_quote_snapshot.js`: `35891A727B58584741EEF54DFF9E0A2A0E30F7506EBCF55DEDEC8036A2C56C65`
- `tests/test_c6_quote_snapshot_ui.cjs`: `3D4C8F52296750FBFD54549826B2D0DC0359520E07E4CED7DCFC1DEB0D6DB12D`

## Acceptance boundary

This closes the UI's misleading status combination and preserves the hard display-only boundary. It does not verify the underlying market provider, prove the quote is a post-close market price, or permit forecast input. Stage 3 remains partial until a trustworthy source and market-session evidence are established.
