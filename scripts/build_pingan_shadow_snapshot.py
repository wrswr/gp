#!/usr/bin/env python3
"""Build an auditable, research-only snapshot from official terminal exports."""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import os
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from data_store.pingan_terminal_source import (  # noqa: E402
    _decode_export,
    _header_map,
    _stock_code,
    normalize_trade_date,
    parse_terminal_exports,
)


SHANGHAI = ZoneInfo("Asia/Shanghai")
MISSING = {"", "--", "—", "-", "暂无", "N/A", "nan"}
DEFAULT_OUTPUT = Path("runtime/research/pingan_terminal_snapshots/shadow")


def _json_write(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")


def _file_meta(path: Path) -> dict:
    raw = path.read_bytes()
    captured = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).astimezone(SHANGHAI)
    stem = path.stem.lower()
    page = "涨幅排名（第1页）" if "page1" in stem else "涨幅排名（第2页）" if "page2" in stem else path.stem
    return {
        "path": str(path.resolve()),
        "file_name": path.name,
        "source_page": page,
        "source_page_basis": "inferred_from_export_file_name",
        "captured_at": captured.isoformat(),
        "size_bytes": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
    }


def _read_raw_rows(path: Path, file_meta: dict) -> tuple[list[str], list[dict]]:
    text = _decode_export(path.read_bytes())
    reader = csv.reader(io.StringIO(text, newline=""), delimiter="\t", strict=True)
    try:
        headers = [str(value or "").replace("\ufeff", "").strip() for value in next(reader)]
    except StopIteration as exc:
        raise ValueError(f"空文件：{path}") from exc
    positions = _header_map(headers)
    meaningful_headers = [header for header in headers if header not in {"", ".", "-"}]
    output = []
    for row_index, cells in enumerate(reader, start=2):
        if not cells or not any(str(cell).strip() for cell in cells):
            continue
        code_index = positions["code"]
        name_index = positions["name"]
        code = _stock_code(cells[code_index] if code_index < len(cells) else "")
        name = str(cells[name_index] if name_index < len(cells) else "").strip()
        fields = [
            {"name": header, "value": str(cells[index]).strip() if index < len(cells) else ""}
            for index, header in enumerate(headers)
            if header not in {"", ".", "-"}
        ]
        output.append({
            "ts_code": code,
            "name": name,
            "source_page": file_meta["source_page"],
            "source_file": file_meta["file_name"],
            "captured_at": file_meta["captured_at"],
            "source_row_number": row_index,
            "raw_fields": fields,
            "readable_fields": [item["name"] for item in fields if item["value"] not in MISSING],
            "missing_fields": [item["name"] for item in fields if item["value"] in MISSING],
        })
    return meaningful_headers, output


def build_snapshot(trade_date: str, paths: list[Path], output_root: Path) -> dict:
    day = normalize_trade_date(trade_date)
    if not paths:
        raise ValueError("至少提供一个导出文件")
    for path in paths:
        if not path.is_file():
            raise ValueError(f"导出文件不存在：{path}")

    normalized, parse_report = parse_terminal_exports(paths, day)
    if not normalized:
        raise ValueError("没有通过主板非 ST 与 OHLCV 校验的数据")
    file_metadata = [_file_meta(path) for path in paths]
    accepted = {row["ts_code"]: dict(row) for row in normalized}
    raw_by_code: dict[str, list[dict]] = {}
    raw_headers: dict[str, list[str]] = {}
    for path, meta in zip(paths, file_metadata):
        headers, raw_rows = _read_raw_rows(path, meta)
        raw_headers[meta["file_name"]] = headers
        for row in raw_rows:
            code = row.get("ts_code")
            if code in accepted:
                raw_by_code.setdefault(code, []).append(row)

    records = []
    for code in sorted(accepted):
        raw_refs = raw_by_code.get(code, [])
        if not raw_refs:
            raise ValueError(f"规范化行缺少原始页面记录：{code}")
        row = accepted[code]
        row["name"] = raw_refs[0]["name"]
        row["capture_time"] = raw_refs[0]["captured_at"]
        row["source_page"] = raw_refs[0]["source_page"]
        row["source_page_basis"] = "inferred_from_export_file_name"
        row["source_references"] = [
            {key: item[key] for key in ("source_file", "source_page", "captured_at", "source_row_number")}
            for item in raw_refs
        ]
        row["raw_fields"] = raw_refs[0]["raw_fields"]
        row["readable_fields"] = raw_refs[0]["readable_fields"]
        row["missing_fields"] = raw_refs[0]["missing_fields"]
        row["required_ohlcv_fields_status"] = "complete"
        row["record_use"] = "research_shadow_only_not_scoring_input"
        records.append(row)

    newest_capture = max(item["captured_at"] for item in file_metadata)
    digest = hashlib.sha256("".join(item["sha256"] for item in file_metadata).encode("ascii")).hexdigest()[:12]
    batch_id = f"{newest_capture[11:19].replace(':', '')}-{digest}"
    destination = output_root / day / batch_id
    if destination.exists():
        raise FileExistsError(f"影子快照已存在，拒绝覆盖：{destination}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.parent / f".{batch_id}.tmp"
    if temporary.exists():
        shutil.rmtree(temporary)
    try:
        raw_dir = temporary / "raw"
        raw_dir.mkdir(parents=True, exist_ok=False)
        for path in paths:
            target = raw_dir / path.name
            if target.exists():
                target = raw_dir / f"{len(list(raw_dir.iterdir()))}-{path.name}"
            shutil.copy2(path, target)

        stocks_path = temporary / "stocks.jsonl"
        stocks_path.write_text(
            "".join(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n" for row in records),
            encoding="utf-8",
            newline="\n",
        )
        readable_coverage: dict[str, int] = {}
        missing_coverage: dict[str, int] = {}
        for record in records:
            for field in record["readable_fields"]:
                readable_coverage[field] = readable_coverage.get(field, 0) + 1
            for field in record["missing_fields"]:
                missing_coverage[field] = missing_coverage.get(field, 0) + 1

        manifest = {
            "schema_version": "pingan-terminal-shadow-snapshot-v1",
            "batch_id": batch_id,
            "trade_date": day,
            "created_at": datetime.now(SHANGHAI).isoformat(),
            "source_id": "pingan_terminal",
            "source_mode": "official_local_export",
            "source_asof_status": "inferred_from_trade_date_and_file_mtime;not_independently_verified",
            "source_page_basis": "inferred_from_export_file_name",
            "collection_scope": "only_rows_in_export_files;not_full_market",
            "record_use": "research_shadow_only_not_scoring_input",
            "accepted_unique_codes": len(records),
            "input_files": file_metadata,
            "input_parse_report": parse_report,
            "raw_headers_by_file": raw_headers,
            "normalized_required_fields": ["ts_code", "trade_date", "timestamps", "open", "high", "low", "close", "volume", "amount"],
            "canonical_units": {"volume": "shares", "amount": "CNY"},
            "readable_field_coverage": readable_coverage,
            "missing_field_coverage": missing_coverage,
            "stocks_jsonl": str((destination / "stocks.jsonl").resolve()),
        }
        _json_write(temporary / "manifest.json", manifest)
        _write_report(temporary / "report.md", manifest, records)
        os.replace(temporary, destination)
    except Exception:
        shutil.rmtree(temporary, ignore_errors=True)
        raise
    return {"snapshot_dir": str(destination.resolve()), "manifest": manifest, "records": records}


def _write_report(path: Path, manifest: dict, records: list[dict]) -> None:
    lines = [
        "# 平安终端批次影子采集报告",
        "",
        f"- 交易日：`{manifest['trade_date']}`（按传入交易日和收盘后文件时间推定，终端文件未独立证明行情日期）",
        f"- 采集范围：导出文件中的一批沪深主板非 ST 股票，共 **{len(records)}** 只；不是全市场覆盖。",
        "- 用途：`research_shadow_only_not_scoring_input`，不写 EOD 正式快照、不进评分/预测。",
        "- 量价字段：`open/high/low/close/volume/amount`；成交量统一股、成交额统一人民币元。",
        "- 适配校验：主板代码、非 ST 名称、OHLC 关系、成交量/额隐含均价范围；未通过的行见拒绝统计。",
        "",
        "## 输入文件",
        "",
        "|文件|推定来源页面|文件采集时间（上海）|行数|SHA-256|",
        "|---|---|---|---:|---|",
    ]
    row_counts = {item["name"]: item["row_count"] for item in manifest["input_parse_report"]["input_files"]}
    for item in manifest["input_files"]:
        lines.append(
            f"|{item['file_name']}|{item['source_page']}|{item['captured_at']}|{row_counts.get(item['file_name'], 0)}|`{item['sha256']}`|"
        )
    lines.extend([
        "",
        "## 数据字段覆盖",
        "",
        f"- 原始行数：{manifest['input_parse_report']['input_row_count']}；规范化接受：{len(records)}；拒绝原因：`{json.dumps(manifest['input_parse_report']['rejected_rows_by_reason'], ensure_ascii=False, sort_keys=True)}`",
        "- 规范化必需 OHLCV 字段：接受的每只股票均完整。",
        "- 页面原始字段可读/缺失计数按每只股票的首个来源行统计：",
        "",
        "|字段|可读股票数|缺失股票数|",
        "|---|---:|---:|",
    ])
    all_fields = sorted(set(manifest["readable_field_coverage"]) | set(manifest["missing_field_coverage"]))
    for field in all_fields:
        lines.append(
            f"|{field}|{manifest['readable_field_coverage'].get(field, 0)}|{manifest['missing_field_coverage'].get(field, 0)}|"
        )
    lines.extend([
        "",
        "## 逐股明细",
        "",
        "|代码|名称|推定来源页面|采集时间（上海）|可读字段|缺失字段|收盘价|",
        "|---|---|---|---|---|---|---:|",
    ])
    for row in records:
        readable = "、".join(row["readable_fields"]) or "—"
        missing = "、".join(row["missing_fields"]) or "无"
        lines.append(
            f"|{row['ts_code']}|{row['name']}|{row['source_page']}|{row['capture_time']}|{readable}|{missing}|{row['close']:.3f}|"
        )
    lines.extend([
        "",
        "## 限制",
        "",
        "1. 页面标签由导出文件名推定；文件名不等于终端页面审计日志。",
        "2. 终端导出未独立提供行情业务日期，本报告用文件修改时间和指定交易日推断，不能称作独立日期校验。",
        "3. 排名页面天然有选择偏差；本批次只验证采集和字段适配，不代表数据源覆盖率、投资因子有效性或预测准确率。",
        "4. 不读取账户、持仓、委托或成交隐私；原始导出保留在本机 runtime 研究目录。",
        "",
        f"## 快照位置\n\n- 清单：`manifest.json`\n- 逐股记录：`stocks.jsonl`\n- 原始导出：`raw/`\n",
    ])
    path.write_text("\n".join(lines), encoding="utf-8", newline="\n")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trade-date", required=True, help="YYYYMMDD 或 YYYY-MM-DD")
    parser.add_argument("--input", action="append", required=True, help="平安终端官方制表文本导出，可重复传入同一批次的分页文件")
    parser.add_argument("--output-root", default=str(DEFAULT_OUTPUT))
    args = parser.parse_args()
    try:
        result = build_snapshot(
            args.trade_date,
            [Path(value).resolve() for value in args.input],
            Path(args.output_root).resolve(),
        )
    except (OSError, ValueError, csv.Error) as exc:
        print(json.dumps({"status": "rejected", "error": str(exc)}, ensure_ascii=True, indent=2), file=sys.stderr)
        return 2
    print(json.dumps({"status": "research_shadow_saved", "snapshot_dir": result["snapshot_dir"],
                      "accepted_unique_codes": len(result["records"])}, ensure_ascii=True, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
