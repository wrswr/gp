"""Structural integrity checks shared by every OHLCV persistence path.

These checks validate row shape and arithmetic consistency only. They do not
assert provider accuracy, adjustment basis, licensing, or investment meaning.
"""
from __future__ import annotations

import math

import pandas as pd


_REQUIRED = ("timestamps", "open", "high", "low", "close", "volume")
_PRICES = ("open", "high", "low", "close")


def validate_ohlcv_frame(frame: pd.DataFrame) -> None:
    """Raise ``ValueError`` if any row is not a structurally valid OHLCV bar."""
    if frame is None or frame.empty:
        return
    missing_columns = [name for name in _REQUIRED if name not in frame.columns]
    if missing_columns:
        raise ValueError("OHLCV required columns are missing: " + ",".join(missing_columns))

    timestamps = pd.to_datetime(frame["timestamps"], errors="coerce", utc=True)
    if timestamps.isna().any():
        raise ValueError("OHLCV timestamps contain invalid values")
    timestamp_keys = timestamps.dt.strftime("%Y-%m-%d %H:%M:%S")
    if timestamp_keys.duplicated().any():
        raise ValueError("OHLCV observation batch contains duplicate timestamps")

    numeric = {}
    for name in (*_REQUIRED[1:], "amount"):
        if name not in frame.columns:
            if name == "amount":
                continue
            raise ValueError(f"OHLCV required column is missing: {name}")
        original = frame[name]
        values = pd.to_numeric(original, errors="coerce")
        invalid_text = original.notna() & values.isna()
        if invalid_text.any():
            raise ValueError(f"OHLCV {name} contains non-numeric values")
        numeric[name] = values

    for name in (*_REQUIRED[1:],):
        if numeric[name].isna().any():
            raise ValueError(f"OHLCV {name} contains missing values")
        if not all(math.isfinite(float(value)) for value in numeric[name]):
            raise ValueError(f"OHLCV {name} must contain finite, non-null values")

    prices = pd.DataFrame({name: numeric[name] for name in _PRICES})
    if (prices <= 0).any().any():
        raise ValueError("OHLC prices must be greater than zero")
    if (prices["low"] > prices[["open", "close"]].min(axis=1)).any() or (
        prices["high"] < prices[["open", "close"]].max(axis=1)
    ).any() or (prices["low"] > prices["high"]).any():
        raise ValueError("OHLC high/low relationship is invalid")
    if (numeric["volume"] < 0).any():
        raise ValueError("OHLCV volume must not be negative")

    if "amount" in numeric:
        amount = numeric["amount"]
        if not all(math.isfinite(float(value)) for value in amount.dropna()):
            raise ValueError("OHLCV amount must be finite or null")
        if (amount.dropna() < 0).any():
            raise ValueError("OHLCV amount must not be negative")
