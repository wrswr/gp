# C6 F3 AlphaDojo repository-tree provenance follow-up — 2026-11-07

The current Hugging Face repository tree for `AlphaDojo/dojo_stock_kline` lists `.gitattributes`, `README.md`, `README_ZH.md`, and `data.parquet`; no separate `LICENSE` file is listed. The README front matter declares `apache-2.0`, but the README body describes only the market-wide OHLCV schema and related datasets and does not identify the upstream exchange/provider or a data-redistribution grant. The visible Parquet upload is credited to one Hugging Face account. This is insufficient to independently establish rights or source lineage for underlying exchange records.

This supplements (and does not replace) `C6_F3_ALPHADOJO_LICENSE_METADATA_SUPPLEMENT_20261107.md`. The local Parquet hash remains `56c22f4aeb67147b3a8208b63d48c41cf757da411da413b3ddbdd9645bf20c7e`; the prior BaoStock/AlphaDojo overlap audit still rejects selecting either feed as ground truth. Keep the dataset exploratory, F3 `not_accepted`, and F4 `not_confirmed`.

Primary source pages reviewed 2026-11-07:

- Repository tree: https://huggingface.co/datasets/AlphaDojo/dojo_stock_kline/tree/main
- English README: https://huggingface.co/datasets/AlphaDojo/dojo_stock_kline/blob/main/README.md
- Chinese README: https://huggingface.co/datasets/AlphaDojo/dojo_stock_kline/blob/main/README_ZH.md