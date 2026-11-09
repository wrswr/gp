"""Read-only source/archive inventory helpers for the isolated T0 audit."""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from typing import Any, Iterable

from .contracts import canonical_json, sha256_json
from .store import KnowledgeGraphStore, StorageBoundaryError


def isolated_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _safe_file(root: Path, relative_path: str) -> Path:
    candidate = root / relative_path
    try:
        resolved = candidate.resolve(strict=True)
        resolved.relative_to(root.resolve(strict=True))
    except (OSError, ValueError) as exc:
        raise StorageBoundaryError("inventory_path_outside_or_missing_isolated_root") from exc
    current = root
    for part in Path(relative_path).parts:
        current = current / part
        if current.is_symlink():
            raise StorageBoundaryError("inventory_symlink_rejected")
    if not resolved.is_file():
        raise StorageBoundaryError("inventory_target_not_file")
    return resolved


def inventory_files(relative_paths: Iterable[str], *, root: Path | None = None) -> dict[str, Any]:
    """Hash an explicit allowlist; never recursively crawl production/data roots."""
    base = (root or isolated_root()).resolve(strict=True)
    entries, errors = [], Counter()
    requested = list(relative_paths)
    for relative_path in requested:
        if not isinstance(relative_path, str) or not relative_path or Path(relative_path).is_absolute() or ".." in Path(relative_path).parts:
            errors["unsafe_path"] += 1
            continue
        try:
            path = _safe_file(base, relative_path)
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            entries.append({"path": relative_path.replace("\\", "/"), "size_bytes": path.stat().st_size, "sha256": digest})
        except (OSError, StorageBoundaryError):
            errors["missing_or_rejected"] += 1
    entries.sort(key=lambda item: item["path"])
    return {
        "status": "complete" if not errors else "partial",
        "root": str(base), "requested": len(requested), "hashed": len(entries),
        "missing_or_rejected": sum(errors.values()), "errors": dict(sorted(errors.items())),
        "entries": entries, "manifest_sha256": sha256_json(entries),
    }


def inventory_tree(relative_root: str, *, root: Path | None = None, suffixes: set[str] | None = None, maximum_files: int = 200_000) -> dict[str, Any]:
    """Inventory an explicitly named isolated archive tree without modifying it."""
    base = (root or isolated_root()).resolve(strict=True)
    if not isinstance(relative_root, str) or Path(relative_root).is_absolute() or ".." in Path(relative_root).parts:
        raise StorageBoundaryError("unsafe_inventory_root")
    directory = base / relative_root
    try:
        directory.resolve(strict=True).relative_to(base)
    except (OSError, ValueError) as exc:
        raise StorageBoundaryError("inventory_root_outside_or_missing_isolated_root") from exc
    KnowledgeGraphStore._reject_symlink_components(directory)
    suffixes = {item.lower() for item in suffixes} if suffixes else None
    entries, errors = [], Counter()
    for path in sorted(directory.rglob("*")):
        if path.is_symlink():
            errors["symlink_skipped"] += 1
            continue
        if not path.is_file() or (suffixes is not None and path.suffix.lower() not in suffixes):
            continue
        if len(entries) >= maximum_files:
            errors["maximum_file_limit_reached"] += 1
            break
        try:
            KnowledgeGraphStore._reject_symlink_components(path)
            relative = path.relative_to(base).as_posix()
            entries.append({"path": relative, "size_bytes": path.stat().st_size, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()})
        except OSError:
            errors["unreadable_file"] += 1
    total_bytes = sum(item["size_bytes"] for item in entries)
    entries.sort(key=lambda item: item["path"])
    return {
        "status": "complete" if not errors else "partial", "root": relative_root,
        "file_count": len(entries), "total_bytes": total_bytes,
        "errors": dict(sorted(errors.items())), "entries": entries,
        "manifest_sha256": sha256_json(entries),
    }


def summarize_bar_coverage(rows: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Report observed coverage only; gaps require a separately sourced calendar."""
    groups: dict[tuple[str, str, str, str], list[dict[str, Any]]] = defaultdict(list)
    excluded: Counter[str] = Counter()
    requested = 0
    for row in rows:
        requested += 1
        if not isinstance(row, dict):
            excluded["row_not_object"] += 1
            continue
        required = ("code", "trade_date", "frequency", "source_id", "price_basis", "adjustment_version", "quality_status")
        if any(not isinstance(row.get(field), str) or not row[field] for field in required):
            excluded["coverage_identity_missing"] += 1
            continue
        if row["quality_status"] != "valid" or row.get("trade_status") != "traded":
            excluded["not_valid_traded_bar"] += 1
            continue
        groups[(row["code"], row["frequency"], row["source_id"], row["price_basis"])].append(row)
    coverage = []
    for (code, frequency, source_id, price_basis), items in sorted(groups.items()):
        days = sorted({row["trade_date"] for row in items})
        coverage.append({
            "code": code, "frequency": frequency, "source_id": source_id, "price_basis": price_basis,
            "adjustment_versions": sorted({row.get("adjustment_version", "unknown") for row in items}),
            "valid_rows": len(items), "unique_trade_dates": len(days),
            "first_date": days[0] if days else None, "last_date": days[-1] if days else None,
            "missing_sessions": "unknown_without_trusted_exchange_calendar",
        })
    return {
        "status": "complete", "requested_rows": requested,
        "accepted_rows": sum(item["valid_rows"] for item in coverage),
        "excluded_rows": requested - sum(item["valid_rows"] for item in coverage),
        "excluded": dict(sorted(excluded.items())), "coverage": coverage,
        "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
    }


def write_immutable_manifest(manifest: dict[str, Any], *, relative_directory: str = "lab_tmp/knowledge_graph/audits") -> Path:
    """Write a content-addressed inventory only below the isolated lab root."""
    base = isolated_root().resolve(strict=True)
    output_dir = base / relative_directory
    try:
        output_dir.resolve(strict=False).relative_to(base)
    except ValueError as exc:
        raise StorageBoundaryError("manifest_output_outside_isolated_root") from exc
    KnowledgeGraphStore._reject_symlink_components(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    body = dict(manifest)
    body["manifest_record_sha256"] = sha256_json(manifest)
    target = output_dir / f"inventory-{body['manifest_record_sha256']}.json"
    serialized = canonical_json(body)
    try:
        with target.open("x", encoding="utf-8", newline="\n") as handle:
            handle.write(serialized)
    except FileExistsError:
        if target.read_text(encoding="utf-8") != serialized:
            raise StorageBoundaryError("inventory_manifest_hash_collision")
    return target
