"""Read a tiny quarantined Qlib ZIP subset with Qlib; this is not an eval."""
from __future__ import annotations

import json
import sys

import qlib
from qlib.constant import REG_CN


SYMBOLS = ["000001.SZ", "000002.SZ", "000004.SZ", "000005.SZ", "000006.SZ"]
FIELDS = ["$open", "$high", "$low", "$close", "$volume", "$factor", "$vwap"]
START = "2024-01-02"
END = "2024-01-10"


def main() -> int:
    qlib.init(provider_uri="/data", region=REG_CN, expression_cache=None, dataset_cache=None)
    from qlib.data import D

    frame = D.features(SYMBOLS, FIELDS, start_time=START, end_time=END, freq="day")
    instruments = sorted(set(frame.index.get_level_values("instrument").astype(str))) if len(frame) else []
    non_null = {str(column): int(frame[column].notna().sum()) for column in frame.columns}
    expected_rows = 35  # 5 deterministic symbols × 7 exchange sessions in the interval.
    if len(frame) != expected_rows or instruments != sorted(SYMBOLS) or list(frame.columns) != FIELDS:
        print("QLIB_PROBE_REFUSED:ROW_OR_SCHEMA_MISMATCH", file=sys.stderr)
        return 2
    if any(value != expected_rows for value in non_null.values()):
        print("QLIB_PROBE_REFUSED:MISSING_SAMPLE_VALUES", file=sys.stderr)
        return 2
    result = {
        "status": "qlib_data_reader_smoke_passed",
        "qlib_version": getattr(qlib, "__version__", "unknown"),
        "rows": len(frame),
        "columns": list(frame.columns),
        "symbols": instruments,
        "first_index": str(frame.index[0]),
        "last_index": str(frame.index[-1]),
        "non_null": non_null,
        "date_range": [START, END],
        "selection": "first five symbols in publisher instrument list; deterministic, not random",
        "use_class": "engineering_reader_smoke_only",
        "publisher_authenticity": "not_confirmed",
        "redistribution_rights": "not_confirmed",
        "point_in_time_semantics": "not_confirmed",
        "source_admission": "not_accepted",
        "forecast_effect": "not_confirmed",
        "trading_or_portfolio_artifacts": False,
    }
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
