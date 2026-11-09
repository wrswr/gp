"""Versioned formula registry for the P0 deterministic daily factors."""
from __future__ import annotations

from copy import deepcopy
from typing import Any


DAILY_FACTOR_SCHEMA_VERSION = "lumo-daily-factor-evidence-v1"
DAILY_FACTOR_VERSION = "daily-p0-v1"

DAILY_FACTOR_REGISTRY: dict[str, dict[str, Any]] = {
    "return_3d": {
        "key": "return_3d", "version": DAILY_FACTOR_VERSION,
        "formula": "C[t]/C[t-3]-1", "window": 4, "min_records": 4,
        "unit": "decimal_return", "required_fields": ["date", "close"],
        "ddof": None, "smoothing": None,
        "missing_policy": "all four window closes must be finite and positive",
    },
    "return_5d": {
        "key": "return_5d", "version": DAILY_FACTOR_VERSION,
        "formula": "C[t]/C[t-5]-1", "window": 6, "min_records": 6,
        "unit": "decimal_return", "required_fields": ["date", "close"],
        "ddof": None, "smoothing": None,
        "missing_policy": "all six window closes must be finite and positive",
    },
    "return_20d": {
        "key": "return_20d", "version": DAILY_FACTOR_VERSION,
        "formula": "C[t]/C[t-20]-1", "window": 21, "min_records": 21,
        "unit": "decimal_return", "required_fields": ["date", "close"],
        "ddof": None, "smoothing": None,
        "missing_policy": "all 21 window closes must be finite and positive",
    },
    "ma20_deviation": {
        "key": "ma20_deviation", "version": DAILY_FACTOR_VERSION,
        "formula": "C[t]/mean(C[t-19:t])-1", "window": 20, "min_records": 20,
        "unit": "decimal_deviation", "required_fields": ["date", "close"],
        "ddof": None, "smoothing": "simple_mean",
        "missing_policy": "all 20 window closes must be finite and positive",
    },
    "atr14_ratio": {
        "key": "atr14_ratio", "version": DAILY_FACTOR_VERSION,
        "formula": "mean(TR[t-13:t])/C[t]; TR=max(H-L,abs(H-prevC),abs(L-prevC))",
        "window": 15, "min_records": 15, "unit": "decimal_range_over_close",
        "required_fields": ["date", "high", "low", "close"],
        "ddof": None, "smoothing": "simple_mean",
        "missing_policy": "14 TR rows plus their preceding close; valid H/L/C within each TR window",
    },
    "log_volatility20": {
        "key": "log_volatility20", "version": DAILY_FACTOR_VERSION,
        "formula": "sample_std(log(C[i]/C[i-1]), i=t-19..t)",
        "window": 21, "min_records": 21, "unit": "log_return_std_unannualized",
        "required_fields": ["date", "close"], "ddof": 1,
        "smoothing": None,
        "missing_policy": "21 window closes must be finite and positive; sample standard deviation, no annualization",
    },
}


def get_daily_factor_registry() -> dict[str, dict[str, Any]]:
    """Return an independent JSON-compatible registry copy."""
    return deepcopy(DAILY_FACTOR_REGISTRY)
