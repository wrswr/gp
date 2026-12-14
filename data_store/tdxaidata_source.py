"""Official Tongdaxin TdxAiData daily-bar provider.

This adapter uses the vendor's documented ``tdxaidata.tqs`` API. It does not
inspect or replay the desktop application's private network protocol. The
optional SDK reads its own TdxAiData.ini key; this module never stores a key.
Source-rights admission is checked before importing or calling the SDK.
"""
from __future__ import annotations

import logging
import os
import shutil
import sys
from importlib.util import find_spec
from pathlib import Path
from typing import Any

import pandas as pd

logger = logging.getLogger(__name__)

_EMPTY = ["timestamps", "open", "high", "low", "close", "volume", "amount"]
_FIELDS = ("Date", "Open", "High", "Low", "Close", "Volume", "Amount")
_FIELD_ALIASES = {
    "date": "timestamps", "datetime": "timestamps", "timestamps": "timestamps",
    "open": "open", "high": "high", "low": "low", "close": "close",
    "volume": "volume", "amount": "amount",
}


def _prepare_tdxaidata_runtime() -> None:
    """Use a persistent user-config directory for the vendor INI and native lib.

    The package's default TdxAiData.ini ships with an empty token. When the
    application has a writable KRONOS_CONFIG_DIR, copy that template and the
    current platform library there once, preserving any user-configured INI.
    Docker and frozen desktop deployments can therefore keep the Key outside
    the image/bundle by persisting the user config directory.
    """
    if os.environ.get("TDX_AI_DATA_LIB", "").strip():
        return
    config_root = os.environ.get("KRONOS_CONFIG_DIR", "").strip()
    if not config_root:
        return
    frozen_root = getattr(sys, "_MEIPASS", None)
    frozen_lib = Path(frozen_root) / "tdxaidata" / "lib" if frozen_root else None
    if frozen_lib is not None and frozen_lib.is_dir():
        source_lib = frozen_lib
    else:
        spec = find_spec("tdxaidata")
        if spec is None or not spec.origin:
            return
        source_lib = Path(spec.origin).resolve().parent / "lib"
    if sys.platform == "win32":
        suffixes = {".dll"}
    elif sys.platform == "darwin":
        suffixes = {".dylib"}
    else:
        suffixes = {".so"}
    library_paths = [path for path in source_lib.rglob("*")
                     if path.is_file() and path.suffix.lower() in suffixes]
    ini_path = source_lib / "TdxAiData.ini"
    if not library_paths or not ini_path.is_file():
        return

    target_lib = Path(config_root) / "tdxaidata"
    target_lib.mkdir(parents=True, exist_ok=True)
    for source in library_paths:
        target = target_lib / source.relative_to(source_lib)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
    target_ini = target_lib / "TdxAiData.ini"
    if not target_ini.exists():
        shutil.copy2(ini_path, target_ini)
    if sys.platform == "win32":
        library_name = "TdxAiData.dll"
    elif sys.platform == "darwin":
        library_name = "libTdxAiData.dylib"
    else:
        library_name = "libTdxAiData.so"
    library_path = target_lib / library_name
    if library_path.is_file():
        os.environ["TDX_AI_DATA_LIB"] = str(library_path)


def _tdx_symbol(code: str) -> str | None:
    value = str(code or "").strip().upper()
    if "." in value:
        digits, market = value.split(".", 1)
        if len(digits) == 6 and digits.isdigit() and market in {"SH", "SZ", "BJ"}:
            return f"{digits}.{market}"
        return None
    digits = value.zfill(6)
    if len(digits) != 6 or not digits.isdigit():
        return None
    if digits.startswith(("43", "83", "87", "92")):
        market = "BJ"
    elif digits.startswith(("5", "6", "9")):
        market = "SH"
    elif digits.startswith(("0", "1", "2", "3")):
        market = "SZ"
    else:
        return None
    return f"{digits}.{market}"


def _select_field_row(value: Any, symbol: str) -> pd.Series | None:
    """Select this security's time series from documented field DataFrames."""
    if isinstance(value, pd.DataFrame):
        if symbol in value.index:
            selected = value.loc[symbol]
            return selected.iloc[0] if isinstance(selected, pd.DataFrame) and len(selected) else selected
        if symbol in value.columns:
            selected = value[symbol]
            return selected.iloc[:, 0] if isinstance(selected, pd.DataFrame) else selected
        # Some SDK versions normalize the single requested security to one row.
        if len(value.index) == 1:
            return value.iloc[0]
        return None
    if isinstance(value, pd.Series):
        return value
    if isinstance(value, (list, tuple)):
        return pd.Series(list(value))
    return None


def _payload_to_frame(payload: Any, symbol: str) -> pd.DataFrame:
    """Normalize both TdxAiData's field-to-DataFrame result and wrapped rows."""
    if payload is None:
        return pd.DataFrame(columns=_EMPTY)
    if isinstance(payload, dict):
        error_id = payload.get("ErrorId", payload.get("error_id"))
        if error_id not in (None, "", 0, "0"):
            logger.warning("TdxAiData returned ErrorId=%s for %s", error_id, symbol)
            return pd.DataFrame(columns=_EMPTY)
        for wrapper in ("Value", "value", "data", "result"):
            wrapped = payload.get(wrapper)
            if isinstance(wrapped, (dict, pd.DataFrame, list, tuple)):
                payload = wrapped
                break
        if isinstance(payload, dict) and symbol in payload:
            payload = payload[symbol]
        elif isinstance(payload, dict):
            bare = symbol.split(".", 1)[0]
            if bare in payload:
                payload = payload[bare]

    if isinstance(payload, pd.DataFrame):
        frame = payload.copy()
        if isinstance(frame.columns, pd.MultiIndex):
            for level in range(frame.columns.nlevels):
                if symbol in frame.columns.get_level_values(level):
                    frame = frame.xs(symbol, axis=1, level=level, drop_level=True)
                    break
        if isinstance(frame.columns, pd.MultiIndex):
            frame.columns = [str(item[-1]) for item in frame.columns]
        if not any(str(column).strip().lower() in _FIELD_ALIASES for column in frame.columns):
            frame = frame.reset_index()
            if len(frame.columns):
                frame = frame.rename(columns={frame.columns[0]: "Date"})
        return frame

    if not isinstance(payload, dict):
        try:
            return pd.DataFrame(payload)
        except (TypeError, ValueError):
            return pd.DataFrame(columns=_EMPTY)

    by_name = {str(key).strip().lower(): value for key, value in payload.items()}
    if not any(alias in by_name for alias in _FIELD_ALIASES):
        return pd.DataFrame(columns=_EMPTY)

    series_by_field: dict[str, pd.Series] = {}
    for source_name, canonical_name in _FIELD_ALIASES.items():
        value = by_name.get(source_name)
        if value is None:
            continue
        selected = _select_field_row(value, symbol)
        if selected is not None:
            series_by_field[canonical_name] = selected
    if not series_by_field:
        return pd.DataFrame(columns=_EMPTY)

    frame = pd.concat(series_by_field, axis=1)
    # Wrapped HTTP-style data may instead hold one list per field for the code.
    # The field-DataFrame API path above has a time index, which we retain here.
    if "timestamps" not in frame.columns and not isinstance(frame.index, pd.RangeIndex):
        index_name = frame.index.name or "index"
        frame = frame.reset_index().rename(columns={index_name: "timestamps"})
    return frame


def fetch_daily_tdxaidata(
    code: str, start: str, end: str, *, purpose: str = "display_history",
    deadline_at: float | None = None,
) -> pd.DataFrame:
    """Fetch unadjusted daily bars through Tongdaxin's official AiData service.

    ``tdxaidata`` is an optional vendor SDK. Its documented OHLC is yuan,
    volume is shares for A-shares, and amount is ten-thousand yuan; amount is
    converted to yuan to match the project's canonical OHLCV table.
    """
    from data_store.source_rights_gate import require_source_rights

    require_source_rights("tdx_aidata", "ohlcv", purpose, frequency="1d")
    from data_store.ohlcv_fetch import (
        FetchDeadlineExceeded,
        _canonicalize_daily_frame,
        _check_deadline,
        _to_iso_date,
    )

    _check_deadline(deadline_at)
    symbol = _tdx_symbol(code)
    if symbol is None:
        return pd.DataFrame(columns=_EMPTY)
    try:
        _prepare_tdxaidata_runtime()
        from tdxaidata import tqs  # type: ignore[import-not-found]
    except ImportError as exc:
        logger.info("tdxaidata SDK is not installed; optional daily source skipped")
        raise RuntimeError("请安装通达信官方 tdxaidata SDK") from exc

    try:
        payload = tqs.get_market_data(
            field_list=list(_FIELDS),
            stock_list=[symbol],
            period="1d",
            start_time=_to_iso_date(start).replace("-", ""),
            end_time=_to_iso_date(end).replace("-", ""),
            dividend_type="none",
            fill_data=False,
        )
        _check_deadline(deadline_at)
        frame = _payload_to_frame(payload, symbol)
        if frame.empty:
            return pd.DataFrame(columns=_EMPTY)

        rename: dict[Any, str] = {}
        for column in frame.columns:
            canonical = _FIELD_ALIASES.get(str(column).strip().lower())
            if canonical and canonical not in rename.values():
                rename[column] = canonical
        frame = frame.rename(columns=rename)
        if "timestamps" not in frame.columns and frame.index.name:
            frame.index.name = "timestamps"
            frame = frame.reset_index()
        if not {"timestamps", "open", "high", "low", "close", "volume", "amount"}.issubset(frame.columns):
            logger.warning("TdxAiData response for %s omitted required daily-bar fields", symbol)
            return pd.DataFrame(columns=_EMPTY)

        if "amount" in frame.columns:
            amount = pd.to_numeric(frame["amount"], errors="coerce")
            frame["amount"] = amount * 10_000.0
        normalized = _canonicalize_daily_frame(frame, source="tdx_aidata")
        start_day, end_day = _to_iso_date(start), _to_iso_date(end)
        dates = normalized["timestamps"].str.slice(0, 10)
        normalized = normalized.loc[dates.between(start_day, end_day)].reset_index(drop=True)
        return normalized
    except FetchDeadlineExceeded:
        raise
    except Exception as exc:  # noqa: BLE001 -- outer source chain records provider failures
        logger.warning("TdxAiData daily query failed for %s: %s", symbol, exc)
        return pd.DataFrame(columns=_EMPTY)
