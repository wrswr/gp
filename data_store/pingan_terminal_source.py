"""Low-priority adapter for explicitly staged Ping An terminal EOD batches.

The terminal's ".xls" export is GBK tab-separated text, not a binary workbook.
Only the screen's exported rows are parsed; this code does not automate or scrape
the terminal UI. EOD staging and reads pass the project's W0 source-rights gate.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import shutil
import tempfile
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable
from zoneinfo import ZoneInfo

import pandas as pd
from data_store.stock_universe import (
    SH_SZ_MAINBOARD_PREFIXES,
    is_sh_sz_mainboard_code,
    is_st_security_name,
)

_ROOT = Path(__file__).resolve().parents[1]
_SHANGHAI = ZoneInfo("Asia/Shanghai")
_CANON = ["timestamps", "open", "high", "low", "close", "volume", "amount"]
_MAINBOARD_PREFIXES = SH_SZ_MAINBOARD_PREFIXES
_HEADERS = {
    "code": {"代码", "证券代码", "股票代码"},
    "name": {"名称", "股票名称", "证券名称"},
    "open": {"开盘", "开盘价"},
    "high": {"最高", "最高价"},
    "low": {"最低", "最低价"},
    "close": {"现价", "最新价", "收盘", "收盘价"},
    "volume": {"总手", "成交量", "成交股数"},
    "amount": {"金额", "成交额", "成交金额"},
}
_EXPORT_SUFFIXES = {".xls", ".tsv", ".txt"}


class PingAnExportError(ValueError):
    """An export cannot be safely normalized into the project's daily-bar schema."""


def normalize_trade_date(value: str) -> str:
    digits = re.sub(r"\D", "", str(value or ""))
    if len(digits) != 8:
        raise PingAnExportError(f"交易日必须是 YYYYMMDD 或 YYYY-MM-DD：{value!r}")
    try:
        return datetime.strptime(digits, "%Y%m%d").strftime("%Y%m%d")
    except ValueError as exc:
        raise PingAnExportError(f"无效交易日：{value!r}") from exc


def _parse_number(value: Any) -> float | None:
    text = str(value or "").strip().replace(",", "").replace("，", "")
    if not text or text in {"--", "—", "-", "暂无", "N/A", "nan"}:
        return None
    multiplier = 1.0
    if text.endswith("万"):
        multiplier, text = 10_000.0, text[:-1]
    elif text.endswith("亿"):
        multiplier, text = 100_000_000.0, text[:-1]
    try:
        number = float(text) * multiplier
    except (TypeError, ValueError):
        return None
    return number if number == number and abs(number) != float("inf") else None


def _decode_export(raw: bytes) -> str:
    if raw.startswith(b"\xd0\xcf\x11\xe0"):
        raise PingAnExportError("文件是二进制 Excel；本适配器只接收终端导出的制表文本")
    for encoding in ("utf-8-sig", "gbk", "utf-8"):
        try:
            text = raw.decode(encoding)
        except UnicodeDecodeError:
            continue
        first_line = text.splitlines()[0] if text.splitlines() else ""
        if any(token in first_line for token in ("代码", "证券代码", "股票代码")):
            return text
    raise PingAnExportError("无法识别导出编码或缺少股票代码表头")


def _header_map(headers: Iterable[str]) -> dict[str, int]:
    positions: dict[str, int] = {}
    for index, header in enumerate(headers):
        normalized = str(header or "").replace("\ufeff", "").strip()
        for key, aliases in _HEADERS.items():
            if normalized in aliases and key not in positions:
                positions[key] = index
                break
    missing = {"code", "name", "open", "high", "low", "close", "volume", "amount"} - positions.keys()
    if missing:
        raise PingAnExportError("导出缺少必需列：" + ",".join(sorted(missing)))
    return positions


def _stock_code(value: Any) -> str:
    digits = re.sub(r"\D", "", str(value or ""))
    return digits if len(digits) == 6 else ""


def _is_mainboard(code: str) -> bool:
    return is_sh_sz_mainboard_code(code)


def _resolve_volume_and_amount(raw_volume: float, raw_amount: float, low: float, high: float):
    """Accept units only when amount / volume is plausible inside the day's range."""
    for amount_factor, amount_unit in ((1.0, "CNY"), (10_000.0, "10k_CNY_x10000")):
        amount = raw_amount * amount_factor
        for volume_factor, volume_unit in ((1.0, "shares"), (100.0, "lots_x100")):
            volume = raw_volume * volume_factor
            if volume <= 0 or amount < 0:
                continue
            implied_vwap = amount / volume
            if low * 0.98 <= implied_vwap <= high * 1.02:
                return volume, amount, volume_unit, amount_unit
    raise PingAnExportError("成交量/成交额单位无法由当日高低价验证")


def parse_terminal_exports(paths: Iterable[str | Path], trade_date: str):
    """Parse exported pages to canonical OHLCV; return accepted rows and audit counts."""
    day = normalize_trade_date(trade_date)
    paths = [Path(path) for path in paths]
    if not paths:
        raise PingAnExportError("至少需要一个终端导出文件")

    by_code: dict[str, dict[str, Any]] = {}
    conflicted_codes: set[str] = set()
    rejected: dict[str, int] = {}
    accepted_files: list[dict[str, Any]] = []
    duplicate_equal = 0
    duplicate_conflict = 0
    volume_units: set[str] = set()
    amount_units: set[str] = set()

    def reject(reason: str):
        rejected[reason] = rejected.get(reason, 0) + 1

    for path in paths:
        raw = path.read_bytes()
        text = _decode_export(raw)
        reader = csv.reader(io.StringIO(text, newline=""), delimiter="\t", strict=True)
        try:
            positions = _header_map(next(reader))
        except StopIteration as exc:
            raise PingAnExportError(f"空文件：{path}") from exc

        file_rows = 0
        for cells in reader:
            if not cells or not any(str(cell).strip() for cell in cells):
                continue
            file_rows += 1
            code_index, name_index = positions["code"], positions["name"]
            code = _stock_code(cells[code_index] if code_index < len(cells) else "")
            name = str(cells[name_index] if name_index < len(cells) else "").strip()
            if not code:
                reject("invalid_code")
                continue
            if not _is_mainboard(code):
                reject("outside_shanghai_shenzhen_mainboard")
                continue
            if is_st_security_name(name):
                reject("st_stock")
                continue

            values: dict[str, float] = {}
            for field in ("open", "high", "low", "close", "volume", "amount"):
                index = positions[field]
                parsed = _parse_number(cells[index] if index < len(cells) else "")
                if parsed is None:
                    break
                values[field] = parsed
            if len(values) != 6:
                reject("missing_or_non_numeric_required_field")
                continue
            if min(values["open"], values["high"], values["low"], values["close"]) <= 0:
                reject("non_positive_price")
                continue
            if (values["high"] < max(values["open"], values["close"])
                    or values["low"] > min(values["open"], values["close"])
                    or values["high"] < values["low"]):
                reject("invalid_ohlc_relationship")
                continue
            try:
                volume, amount, volume_unit, amount_unit = _resolve_volume_and_amount(
                    values["volume"], values["amount"], values["low"], values["high"],
                )
            except PingAnExportError:
                reject("volume_amount_unit_unverified")
                continue

            row = {
                "ts_code": code,
                "name": name,
                "trade_date": day,
                "timestamps": f"{day[:4]}-{day[4:6]}-{day[6:]} 00:00:00",
                "open": values["open"], "high": values["high"], "low": values["low"],
                "close": values["close"], "volume": volume, "amount": amount,
                "source_id": "pingan_terminal",
                "adjustment_basis": "raw",
                "volume_unit_resolution": volume_unit,
                "amount_unit_resolution": amount_unit,
            }
            if code in conflicted_codes:
                continue
            prior = by_code.get(code)
            if prior is None:
                by_code[code] = row
                volume_units.add(volume_unit)
                amount_units.add(amount_unit)
            elif all(prior[field] == row[field] for field in _CANON[1:]):
                duplicate_equal += 1
            else:
                by_code.pop(code, None)
                conflicted_codes.add(code)
                duplicate_conflict += 1
                reject("conflicting_duplicate_code")
        accepted_files.append({
            "name": path.name, "sha256": hashlib.sha256(raw).hexdigest(),
            "bytes": len(raw), "row_count": file_rows,
        })

    rows = sorted(by_code.values(), key=lambda row: row["ts_code"])
    report = {
        "trade_date": day,
        "input_files": accepted_files,
        "input_row_count": sum(item["row_count"] for item in accepted_files),
        "accepted_unique_codes": len(rows),
        "rejected_rows_by_reason": rejected,
        "duplicate_equal_count": duplicate_equal,
        "duplicate_conflict_count": duplicate_conflict,
        "volume_unit_resolutions": sorted(volume_units),
        "amount_unit_resolutions": sorted(amount_units),
    }
    return rows, report


def _default_eod_root() -> Path:
    configured = os.getenv("PINGAN_TERMINAL_BATCH_ROOT", "").strip()
    if configured:
        return Path(configured).expanduser()
    user_root = Path(os.getenv("KRONOS_USER_DIR") or _ROOT / "runtime").expanduser()
    return user_root / "research" / "pingan_terminal_batches" / "eod"


def _default_inbox_root() -> Path:
    configured = os.getenv("PINGAN_TERMINAL_INBOX_ROOT", "").strip()
    if configured:
        return Path(configured).expanduser()
    user_root = Path(os.getenv("KRONOS_USER_DIR") or _ROOT / "runtime").expanduser()
    return user_root / "research" / "pingan_terminal_inbox"


def _rights_check(purpose: str):
    from data_store.source_rights_gate import require_source_rights
    return require_source_rights("pingan_terminal", "ohlcv", purpose, frequency="1d")


def _captured_at(path: Path) -> datetime:
    return datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).astimezone(_SHANGHAI)


def _write_json(path: Path, value: Any):
    path.write_text(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n",
        encoding="utf-8", newline="\n",
    )


def stage_eod_batch(paths: Iterable[str | Path], trade_date: str, *, output_root=None):
    """Rights-gated production import; terminal files must be saved after close."""
    _rights_check("current_review")
    day = normalize_trade_date(trade_date)
    source_paths = [Path(path).resolve() for path in paths]
    if not source_paths:
        raise PingAnExportError("至少需要一个终端导出文件")
    for path in source_paths:
        captured = _captured_at(path)
        if captured.strftime("%Y%m%d") != day or (captured.hour, captured.minute) < (15, 5):
            raise PingAnExportError(
                f"EOD 文件必须在交易日 {day} 15:05（上海时间）后保存：{path.name} ({captured.isoformat()})"
            )
    rows, report = parse_terminal_exports(source_paths, day)
    if not rows:
        raise PingAnExportError("没有可用的沪深主板非 ST 行情行；未写入批次")

    root = Path(output_root) if output_root is not None else _default_eod_root()
    captured_at = max(_captured_at(path) for path in source_paths)
    digest = hashlib.sha256("".join(item["sha256"] for item in report["input_files"]).encode("ascii")).hexdigest()[:10]
    batch_id = f"{captured_at.strftime('%H%M%S')}-{digest}"
    destination = root / day / batch_id
    if destination.exists():
        manifest_path = destination / "manifest.json"
        if manifest_path.exists():
            return {"status": "already_staged", "batch_path": str(destination),
                    "manifest": json.loads(manifest_path.read_text(encoding="utf-8"))}
        raise PingAnExportError(f"批次目录已存在但缺少 manifest：{destination}")

    root.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix=f".{batch_id}.", dir=str(root)))
    try:
        raw_dir = temporary / "raw"
        raw_dir.mkdir()
        for index, path in enumerate(source_paths):
            # Avoid overwriting if separately selected pages have the same basename.
            target_name = path.name if not (raw_dir / path.name).exists() else f"{index}-{path.name}"
            shutil.copy2(path, raw_dir / target_name)
        _write_json(temporary / "bars.json", rows)
        manifest = {
            "schema_version": "pingan-terminal-eod-v1",
            "batch_id": batch_id, "mode": "eod", "status": "ready",
            "source_id": "pingan_terminal",
            "adapter_contract_id": "pingan-terminal-local-export-v1",
            "trade_date": day, "captured_at": captured_at.isoformat(),
            "source_pages": [path.stem for path in source_paths],
            "source_asof_status": "inferred_from_trade_date_and_after_close_file_mtime",
            "market_data_date_independently_verified": False,
            "imported_at": datetime.now(_SHANGHAI).isoformat(),
            "adjustment_basis": "raw",
            "canonical_units": {"volume": "shares", "amount": "CNY"},
            **report,
        }
        _write_json(temporary / "manifest.json", manifest)
        destination.parent.mkdir(parents=True, exist_ok=True)
        os.replace(temporary, destination)
    except Exception:
        shutil.rmtree(temporary, ignore_errors=True)
        raise
    return {"status": "ready", "batch_path": str(destination), "manifest": manifest}


def import_pending_eod_batches(
    trade_date: str,
    *,
    inbox_root: str | Path | None = None,
    output_root: str | Path | None = None,
):
    """Import one or more officially exported batches dropped for this trade date.

    The inbox layout is ``<root>/<YYYYMMDD>/<batch-name>/*.xls``. Files placed
    directly in the date folder are treated as one batch. This function never
    drives the Windows terminal UI or reads undocumented endpoints; it ingests
    only terminal export files that have already been saved by the operator.
    Rights are checked before inspecting the inbox, and each staged EOD batch
    repeats the same W0 check before writing canonical rows.
    """
    day = normalize_trade_date(trade_date)
    try:
        _rights_check("current_review")
    except PermissionError as exc:
        reason_code = getattr(exc, "reason_code", "SOURCE_RIGHTS_BLOCKED")
        return {
            "status": "blocked_source_rights",
            "trade_date": day,
            "reason_code": str(reason_code),
            "error": str(exc),
            "batch_count": 0,
            "file_count": 0,
        }

    root = Path(inbox_root).expanduser() if inbox_root is not None else _default_inbox_root()
    day_root = root / day
    if not day_root.is_dir():
        return {
            "status": "no_batch", "trade_date": day, "inbox_root": str(day_root),
            "batch_count": 0, "file_count": 0, "batches": [],
        }

    groups: list[tuple[str, list[Path]]] = []
    loose_files = sorted(
        (path for path in day_root.iterdir() if path.is_file() and path.suffix.lower() in _EXPORT_SUFFIXES),
        key=lambda path: path.name.lower(),
    )
    batch_dirs = sorted(
        (path for path in day_root.iterdir() if path.is_dir() and not path.name.startswith(".")),
        key=lambda path: path.name.lower(),
    )
    populated_dirs = []
    for batch_dir in batch_dirs:
        files = sorted(
            (path for path in batch_dir.iterdir() if path.is_file() and path.suffix.lower() in _EXPORT_SUFFIXES),
            key=lambda path: path.name.lower(),
        )
        if files:
            populated_dirs.append((batch_dir.name, files))

    # One scheduled run imports one logical stock batch. Multiple export pages
    # belong in one batch directory; multiple batches on the same date are
    # intentionally rejected as ambiguous instead of silently importing all.
    if (loose_files and populated_dirs) or len(populated_dirs) > 1:
        return {
            "status": "ambiguous_multiple_batches",
            "trade_date": day,
            "inbox_root": str(day_root),
            "batch_count": len(populated_dirs) + int(bool(loose_files)),
            "file_count": len(loose_files) + sum(len(files) for _name, files in populated_dirs),
            "error": "每个交易日只放一个逻辑批次；同批次多个页面文件放在同一个子目录",
            "batches": [],
        }
    if loose_files:
        groups.append(("_root", loose_files))
    elif populated_dirs:
        groups.append(populated_dirs[0])

    if not groups:
        return {
            "status": "no_batch", "trade_date": day, "inbox_root": str(day_root),
            "batch_count": 0, "file_count": 0, "batches": [],
        }

    results = []
    for batch_name, paths in groups:
        try:
            staged = stage_eod_batch(paths, day, output_root=output_root)
            manifest = staged.get("manifest") or {}
            results.append({
                "batch_name": batch_name,
                "status": staged.get("status", "unknown"),
                "file_count": len(paths),
                "accepted_unique_codes": int(manifest.get("accepted_unique_codes", 0)),
                "source_pages": manifest.get("source_pages", []),
                "source_asof_status": manifest.get("source_asof_status", "unknown"),
                "batch_path": staged.get("batch_path"),
            })
        except (PingAnExportError, OSError, ValueError, PermissionError) as exc:
            results.append({
                "batch_name": batch_name,
                "status": "rejected",
                "file_count": len(paths),
                "error_type": type(exc).__name__,
                "error": str(exc),
            })

    staged_count = sum(item["status"] in {"ready", "already_staged"} for item in results)
    rejected_count = sum(item["status"] == "rejected" for item in results)
    status = "ready" if staged_count and not rejected_count else "partial" if staged_count else "rejected"
    return {
        "status": status,
        "trade_date": day,
        "inbox_root": str(day_root),
        "batch_count": len(results),
        "file_count": sum(item["file_count"] for item in results),
        "accepted_batch_count": staged_count,
        "rejected_batch_count": rejected_count,
        "batches": results,
    }


def _batch_signature(day_root: Path):
    if not day_root.exists():
        return ()
    signature = []
    for manifest_path in sorted(day_root.glob("*/manifest.json")):
        try:
            stat = manifest_path.stat()
            signature.append((str(manifest_path), stat.st_mtime_ns, stat.st_size))
        except OSError:
            continue
    return tuple(signature)


@lru_cache(maxsize=64)
def _load_eod_day_index(root_text: str, day: str, signature):
    """Cache the small staged batch map; signature changes invalidate new exports."""
    day_root = Path(root_text) / day
    merged: dict[str, dict[str, Any]] = {}
    for manifest_path_text, _mtime_ns, _size in signature:
        manifest_path = Path(manifest_path_text)
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            if (manifest.get("mode") != "eod" or manifest.get("status") != "ready"
                    or manifest.get("source_id") != "pingan_terminal"
                    or normalize_trade_date(manifest.get("trade_date", "")) != day):
                continue
            bars = json.loads((manifest_path.parent / "bars.json").read_text(encoding="utf-8"))
            if not isinstance(bars, list):
                continue
        except (OSError, ValueError, TypeError):
            continue
        for row in bars:
            if not isinstance(row, dict):
                continue
            try:
                if normalize_trade_date(row.get("trade_date", "")) != day:
                    continue
            except PingAnExportError:
                continue
            code = _stock_code(row.get("ts_code"))
            if not _is_mainboard(code):
                continue
            prior = merged.get(code)
            if prior is None:
                merged[code] = row
            elif all(prior.get(field) == row.get(field) for field in _CANON[1:]):
                prior_name = str(prior.get('name') or '').strip()
                row_name = str(row.get('name') or '').strip()
                if prior_name and row_name and prior_name != row_name:
                    raise PingAnExportError(f"{day} 多个平安终端批次的 {code} 证券简称冲突")
                if not prior_name and row_name:
                    merged[code] = row
                continue
            else:
                raise PingAnExportError(f"{day} 多个平安终端批次的 {code} 日线冲突")
    return merged


def load_eod_day(trade_date: str, *, purpose="current_review", rights_checked=False):
    """Merge ready batches for one day; reject divergent duplicates."""
    day = normalize_trade_date(trade_date)
    if not rights_checked:
        _rights_check(purpose)
    root = _default_eod_root()
    index = _load_eod_day_index(str(root), day, _batch_signature(root / day))
    return [dict(index[code]) for code in sorted(index)]


def fetch_daily_pingan_terminal(
    code: str, start: str, end: str, *, purpose="display_history", deadline_at=None,
) -> pd.DataFrame:
    """Read staged EOD daily bars into the project's canonical DataFrame."""
    del deadline_at
    requested = _stock_code(code)
    if not requested:
        return pd.DataFrame(columns=_CANON)
    start_day, end_day = normalize_trade_date(start), normalize_trade_date(end)
    if start_day > end_day:
        return pd.DataFrame(columns=_CANON)
    _rights_check(purpose)
    rows: list[dict[str, Any]] = []
    for day in pd.date_range(start=start_day, end=end_day, freq="D"):
        day_key = day.strftime("%Y%m%d")
        root = _default_eod_root()
        index = _load_eod_day_index(str(root), day_key, _batch_signature(root / day_key))
        row = index.get(requested)
        if row is not None:
            rows.append(row)
    if not rows:
        return pd.DataFrame(columns=_CANON)
    return pd.DataFrame(rows, columns=_CANON)
