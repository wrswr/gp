"""PingAn terminal source adapter for local, post-close structured exports."""
from __future__ import annotations

import hashlib
import json
import os
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo
from typing import Any

from data_store.data_acquisition_adapter import AcquisitionBatch


class PingAnTerminalDataAdapter:
    source_id = "pingan_terminal"
    datasets = frozenset({"capital_flow"})

    @staticmethod
    def _inbox_root() -> Path:
        configured = os.getenv("PINGAN_TERMINAL_INBOX_ROOT", "").strip()
        if configured:
            return Path(configured).expanduser()
        root = Path(os.getenv("KRONOS_USER_DIR") or Path(__file__).resolve().parents[1]).expanduser()
        return root / "research" / "pingan_terminal_inbox"

    @staticmethod
    def _intake_root() -> Path:
        configured = os.getenv("PINGAN_TERMINAL_INTAKE_ROOT", "").strip()
        if configured:
            return Path(configured).expanduser()
        root = Path(os.getenv("KRONOS_USER_DIR") or Path(__file__).resolve().parents[1]).expanduser()
        return root / "data" / "intake" / "pingan_terminal"

    @classmethod
    def _candidate_batches(cls, day: str) -> tuple[list[dict[str, Any]], dict[str, str]]:
        """Find exactly dated client exports in either supported local intake layout."""
        suffixes = {".xls", ".tsv", ".txt"}
        inbox_day_root = cls._inbox_root() / day / "capital_flow"
        intake_root = cls._intake_root()
        candidates: list[dict[str, Any]] = []
        if inbox_day_root.is_dir():
            batch_dirs = sorted(
                (path for path in inbox_day_root.iterdir()
                 if path.is_dir() and not path.name.startswith(".")),
                key=lambda path: path.name.lower(),
            )
            for batch_dir in batch_dirs:
                paths = sorted(
                    (path for path in batch_dir.iterdir()
                     if path.is_file() and path.suffix.lower() in suffixes),
                    key=lambda path: path.name.lower(),
                )
                if paths:
                    candidates.append({
                        "name": batch_dir.name, "source": "scheduled_inbox",
                        "root": str(inbox_day_root), "paths": paths,
                    })
        if intake_root.is_dir():
            expected_stem = f"pingan_flow_{day}".casefold()
            paths = sorted(
                (path for path in intake_root.iterdir()
                 if path.is_file() and path.suffix.lower() in suffixes
                 and path.stem.casefold() == expected_stem),
                key=lambda path: path.name.lower(),
            )
            if paths:
                candidates.append({
                    "name": "data_intake", "source": "data_intake",
                    "root": str(intake_root), "paths": paths,
                })
        roots = {
            "scheduled_inbox": str(inbox_day_root),
            "data_intake": str(intake_root),
        }
        return candidates, roots

    @staticmethod
    def _same_day_qfq_contract(connection, day: str) -> str | None:
        from data_store.source_rights_gate import check_source_rights

        stamp = date.fromisoformat(day).isoformat()
        rows = connection.execute(
            """SELECT DISTINCT adjustment_contract_id FROM ohlcv_observation_batch
               WHERE source='tongdaxin_terminal' AND dataset='ohlcv' AND frequency='1d'
                 AND fetch_status='success' AND adjustment_contract_status='known'
                 AND observed_end>=? AND adjustment_contract_id IS NOT NULL
                 AND json_extract(adjustment_contract_json,'$.adjustment_mode')='qfq'
                 AND json_extract(adjustment_contract_json,'$.basis_reference')=?
                 AND json_extract(adjustment_contract_json,'$.parameters.adjustment_anchor_date')=?
               LIMIT 2""", (stamp, f"front_adjusted_as_of_{stamp}", stamp),
        ).fetchall()
        if len(rows) != 1:
            return None
        rights = check_source_rights("tongdaxin_terminal", "ohlcv", "current_review", frequency="1d")
        return str(rows[0][0]) if rights.allowed else None

    def acquire(self, dataset: str, request: dict[str, Any]) -> AcquisitionBatch:
        if dataset != "capital_flow":
            return AcquisitionBatch(self.source_id, dataset, "unsupported", error="dataset_not_supported")
        from data_store.pingan_capital_flow_source import (
            PingAnFlowExportError,
            parse_terminal_flow_export,
            require_current_review_access,
        )
        day = str(request.get("trade_date") or "").replace("-", "")
        if len(day) != 8 or not day.isdigit():
            return AcquisitionBatch(self.source_id, dataset, "unavailable", error="invalid_trade_date")
        try:
            decision = require_current_review_access()
        except PermissionError as exc:
            return AcquisitionBatch(
                self.source_id, dataset, "blocked_source_rights",
                metadata={"trade_date": day}, error=getattr(exc, "reason_code", str(exc)),
            )

        candidates, roots = self._candidate_batches(day)
        if not candidates:
            roots_exist = any(Path(root).is_dir() for root in roots.values())
            return AcquisitionBatch(
                self.source_id, dataset, "empty" if roots_exist else "unavailable",
                metadata={
                    "trade_date": day, "inbox_roots": roots, "batch_count": 0,
                    "missing_export_directory": not roots_exist,
                    "expected_export_formats": [".xls", ".tsv", ".txt"],
                },
                error=None if roots_exist else "pingan_terminal_export_missing_for_trade_date",
            )
        if len(candidates) != 1:
            return AcquisitionBatch(
                self.source_id, dataset, "unavailable",
                metadata={"trade_date": day, "inbox_roots": roots,
                          "batch_count": len(candidates),
                          "candidate_sources": [item["source"] for item in candidates]},
                error="ambiguous_multiple_capital_flow_batches",
            )

        selected = candidates[0]
        batch_name, paths = selected["name"], selected["paths"]
        from data_store.official_calendar import calendar_rows
        from data_store.connection import get_conn

        sh = ZoneInfo("Asia/Shanghai")
        target = date.fromisoformat(day)
        calendar, _ = calendar_rows(target.isoformat(), (target + timedelta(days=14)).isoformat())
        next_open = next((key for key, opened in calendar[1:] if opened), None)
        if not calendar or calendar[0] != (day, 1) or not next_open:
            return AcquisitionBatch(
                self.source_id, dataset, "unavailable", metadata={"trade_date": day},
                error="capital_flow_capture_window_calendar_unavailable",
            )
        close = datetime.combine(target, time(15, 5), sh)
        cutoff = datetime.combine(date.fromisoformat(next_open), time(9, 15), sh)
        captured_by_path = {path: datetime.fromtimestamp(path.stat().st_mtime, sh) for path in paths}
        outside_window = [path.name for path, stamp in captured_by_path.items() if not close <= stamp < cutoff]
        if outside_window:
            return AcquisitionBatch(
                self.source_id, dataset, "unavailable",
                metadata={"trade_date": day, "batch_name": batch_name, "files": outside_window,
                          "window_start": close.isoformat(), "window_end_exclusive": cutoff.isoformat()},
                error="capital_flow_export_outside_post_close_capture_window",
            )

        connection = get_conn()
        qfq_contract = self._same_day_qfq_contract(connection, day)
        if qfq_contract is None and any(stamp.date() != target for stamp in captured_by_path.values()):
            return AcquisitionBatch(
                self.source_id, dataset, "unavailable", metadata={"trade_date": day, "batch_name": batch_name},
                error="late_capital_flow_export_requires_same_day_qfq_contract",
            )
        merged: dict[str, dict[str, Any]] = {}
        conflicts: set[str] = set()
        reports = []
        for path in paths:
            try:
                records, report = parse_terminal_flow_export(
                    path, day, connection=connection, tdx_qfq_contract_id=qfq_contract,
                )
            except (PingAnFlowExportError, OSError, ValueError) as exc:
                reports.append({"file": path.name, "path": str(path),
                                "status": "rejected", "error": str(exc)})
                continue
            reports.append({"file": path.name, "path": str(path), "status": "parsed", **report})
            quote_evidence = report.get("quote_evidence") or {}
            for row in records:
                row = {
                    **row,
                    "terminal_file_sha256": report["file_sha256"],
                    "terminal_file_name": report["file_name"],
                    "terminal_flow_captured_at": captured_by_path[path].isoformat(timespec="seconds"),
                    "terminal_provider_published_at": None,
                    "terminal_quote_verification_method": quote_evidence.get(
                        "verification_method", "local_market_daily_close_and_pct_change",
                    ),
                    "terminal_quote_adjustment_contract_id": quote_evidence.get("adjustment_contract_id"),
                }
                code = str(row.get("ts_code") or "")
                if code in conflicts:
                    continue
                previous = merged.get(code)
                if previous is None:
                    merged[code] = row
                elif all(previous.get(key) == row.get(key) for key in (
                    "name", "close", "pct_change", "net_amount", "net_amount_rate",
                    "buy_lg_amount", "buy_lg_amount_rate",
                    "buy_md_amount", "buy_md_amount_rate",
                    "buy_sm_amount", "buy_sm_amount_rate",
                )):
                    continue
                else:
                    merged.pop(code, None)
                    conflicts.add(code)

        metadata = {
            "trade_date": day, "batch_name": batch_name,
            "input_source": selected["source"], "input_root": selected["root"],
            "source_paths": [str(path) for path in paths],
            "source_access_decision": decision.reason_code,
            "files": [{"name": report["file"], "path": report["path"],
                       "sha256": report["file_sha256"],
                       "bytes": report["file_bytes"]} for report in reports if report["status"] == "parsed"],
            "file_reports": reports,
            "conflicting_duplicate_codes": sorted(conflicts),
            "scope": "shanghai_shenzhen_mainboard_non_st",
            "time_semantics": "trade_date_verified_against_local_close;capture_before_next_opening_auction",
        }
        accepted = sorted(merged.values(), key=lambda row: str(row.get("ts_code") or ""))
        rejected_files = sum(report.get("status") == "rejected" for report in reports)
        status = "ready" if accepted and not rejected_files and not conflicts else "partial" if accepted else "unavailable"
        return AcquisitionBatch(self.source_id, dataset, status, accepted, metadata,
                                None if accepted else "no_valid_capital_flow_rows")

    @classmethod
    def finalize_imported_exports(cls, batch: dict[str, Any], persistence: dict[str, Any],
                                  *, expected_rows: int) -> dict[str, Any]:
        """Keep a small lineage manifest, then remove only hash-matching imported exports."""
        metadata = batch.get("metadata") if isinstance(batch, dict) else None
        if (not isinstance(metadata, dict) or batch.get("status") != "ready"
                or persistence.get("status") != "ready"
                or int(persistence.get("rows_processed") or 0) != int(expected_rows)
                or int(persistence.get("conflicting_existing_count") or 0) != 0):
            return {"status": "retained", "reason": "database_import_not_fully_verified"}

        files = metadata.get("files") or []
        paths = metadata.get("source_paths") or []
        if not files or len(files) != len(paths):
            return {"status": "retained", "reason": "source_file_manifest_incomplete"}

        allowed_roots = [cls._inbox_root().resolve(), cls._intake_root().resolve()]
        verified_files = []
        for item in files:
            try:
                path = Path(item["path"]).resolve(strict=True)
                if not any(path.is_relative_to(root) for root in allowed_roots):
                    return {"status": "retained", "reason": "source_path_outside_intake"}
                digest = hashlib.sha256(path.read_bytes()).hexdigest()
                if digest != str(item.get("sha256") or ""):
                    return {"status": "retained", "reason": "source_file_hash_changed"}
                verified_files.append((path, digest))
            except (KeyError, OSError, TypeError, ValueError):
                return {"status": "retained", "reason": "source_file_unavailable"}
        if {str(path) for path, _ in verified_files} != {str(Path(path).resolve()) for path in paths}:
            return {"status": "retained", "reason": "source_file_set_mismatch"}

        aggregate = hashlib.sha256("".join(sorted(digest for _, digest in verified_files)).encode("ascii")).hexdigest()[:12]
        manifest_root = cls._intake_root() / "manifests"
        manifest_root.mkdir(parents=True, exist_ok=True)
        day = str(metadata.get("trade_date") or "").replace("-", "")
        manifest_path = manifest_root / f"pingan_ingest_manifest_{day}_{aggregate}.json"
        rejection_reports = metadata.get("file_reports")
        unresolved_rejections = []
        if not isinstance(rejection_reports, list) or not rejection_reports:
            unresolved_rejections.append({"reason": "file_rejection_report_missing"})
        else:
            for report in rejection_reports:
                counts = (report.get("rejected_rows_by_reason")
                          if isinstance(report, dict) else None)
                if not isinstance(counts, dict):
                    unresolved_rejections.append({
                        "file": report.get("file") if isinstance(report, dict) else None,
                        "reason": "file_rejection_report_missing",
                    })
                    continue
                for reason, raw_count in counts.items():
                    try:
                        count = int(raw_count or 0)
                    except (TypeError, ValueError, OverflowError):
                        count = -1
                    if count <= 0:
                        continue
                    if reason in {"outside_shanghai_shenzhen_mainboard", "st_stock"}:
                        continue
                    unresolved_rejections.append({
                        "file": report.get("file"),
                        "reason": str(reason),
                        "count": count,
                    })

        manifest = {
            "schema_version": "pingan-flow-scheduled-ingest-v1",
            "status": "database_committed",
            "trade_date": metadata.get("trade_date"),
            "source_id": cls.source_id,
            "input_source": metadata.get("input_source"),
            "source_access_decision": metadata.get("source_access_decision"),
            "files": files,
            "scope": metadata.get("scope"),
            "time_semantics": metadata.get("time_semantics"),
            "file_reports": metadata.get("file_reports"),
            "persistence": persistence,
            "unresolved_in_scope_row_rejections": unresolved_rejections,
        }

        def write_manifest() -> None:
            temporary = manifest_path.with_suffix(manifest_path.suffix + ".tmp")
            temporary.write_text(json.dumps(manifest, ensure_ascii=False, sort_keys=True) + "\n",
                                 encoding="utf-8", newline="\n")
            temporary.replace(manifest_path)

        try:
            write_manifest()
        except OSError:
            return {"status": "retained", "reason": "lineage_manifest_write_failed"}

        if unresolved_rejections:
            manifest["source_cleanup"] = {
                "deleted": [], "failed": [],
                "retained": [str(path) for path, _digest in verified_files],
                "reason": "unresolved_in_scope_row_rejections",
            }
            manifest["status"] = "partial_rows_retained"
            try:
                write_manifest()
            except OSError:
                pass
            return {
                "status": "retained",
                "reason": "unresolved_in_scope_row_rejections",
                "manifest": str(manifest_path),
                "unresolved_rejections": unresolved_rejections,
            }

        deleted = []
        failed = []
        for path, digest in verified_files:
            try:
                if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                    failed.append({"path": str(path), "reason": "source_file_hash_changed_before_delete"})
                    continue
                path.unlink()
                deleted.append(str(path))
            except OSError as exc:
                failed.append({"path": str(path), "reason": type(exc).__name__})
        manifest["source_cleanup"] = {"deleted": deleted, "failed": failed}
        manifest["status"] = "completed" if not failed else "partial_cleanup"
        try:
            write_manifest()
        except OSError:
            failed.append({"path": str(manifest_path), "reason": "cleanup_receipt_update_failed"})
        return {"status": "deleted" if not failed else "partial", "manifest": str(manifest_path),
                "deleted_count": len(deleted), "failed": failed}
