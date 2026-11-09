"""Fail-closed preflight for isolated synthetic C6 F3 fixtures.

This is deliberately not a model runner: it performs no Qlib import, Docker
invocation, data-store access, network access, or filesystem writes.  Its
receipt is evidence that the synthetic inputs passed the existing F2 draft
contract validator, not evidence of forecast quality or real-data validity.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import stat
from typing import Any, Mapping, Sequence

from research import c6_prospective_forecast_contract as contract


# This preflight is intentionally pinned to one reviewed, deterministic unit
# fixture. A `dataset_kind=development` declaration by itself is not proof
# that the supplied rows are synthetic.
_ALLOWLISTED_SYNTHETIC_FIXTURES = {
    (
        "fd63a8264b877e91a63d7d1b2623ce09b9508d3dda385e4d53f84b4b48dcfa53",
        "bffa8f39b3d10f7160d70c1b382c7dbdff2c83c9fdd79efe9b01d0a29a2373c1",
    ),
}
_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)


class F3PreflightError(ValueError):
    """Stable, machine-readable refusal from the synthetic-only preflight."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def _inside(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


def _link_like(path: Path) -> bool:
    try:
        if path.is_symlink():
            return True
        attributes = getattr(path.lstat(), "st_file_attributes", 0)
        return bool(attributes & _REPARSE_POINT)
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise F3PreflightError("path_inspection_failed") from exc


def _resolved_existing_dir(value: str | Path, code: str) -> Path:
    path = Path(value)
    try:
        resolved = path.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise F3PreflightError(code) from exc
    if not resolved.is_dir():
        raise F3PreflightError(code)
    # Reject symlinked path components, even where resolve() lands within root.
    absolute = Path(path.absolute())
    probe = Path(absolute.anchor)
    for part in absolute.parts[1:]:
        probe = probe / part
        try:
            if _link_like(probe):
                raise F3PreflightError("symlink_path_forbidden")
        except OSError as exc:
            raise F3PreflightError("path_inspection_failed") from exc
    return resolved


def validate_synthetic_preflight(
    manifest: Mapping[str, Any],
    rows: Sequence[Mapping[str, Any]],
    *,
    workspace_root: str | Path,
    fixture_root: str | Path,
    output_root: str | Path,
) -> dict[str, Any]:
    """Validate synthetic F2 inputs and isolated paths without executing them.

    ``fixture_root`` and ``output_root`` must be contained under the supplied
    isolated ``workspace_root``.  The output must be a fresh, non-existent
    ``runs/<run_id>`` directory. The function never creates any directory.
    """
    try:
        frozen = contract.validate_manifest(manifest)
        # validate_rows normalizes the original schema itself; feeding it the
        # normalized manifest would re-submit derived internal fields.
        denominator = contract.validate_rows(manifest, rows)
    except contract.ForecastContractError as exc:
        raise F3PreflightError(f"f2_contract:{exc.code}") from exc

    if frozen["dataset_kind"] != "development":
        raise F3PreflightError("synthetic_only_dataset_kind_required")

    fixture_binding = (contract.sha256_json(dict(manifest)),
                       denominator["rows_sha256"])
    if fixture_binding not in _ALLOWLISTED_SYNTHETIC_FIXTURES:
        raise F3PreflightError("synthetic_fixture_not_allowlisted")

    root = _resolved_existing_dir(workspace_root, "workspace_root_invalid")
    fixtures = _resolved_existing_dir(fixture_root, "fixture_root_invalid")
    if not _inside(fixtures, root):
        raise F3PreflightError("fixture_root_outside_workspace")

    out = Path(output_root).absolute()
    if out.exists() or out.is_symlink():
        raise F3PreflightError("output_root_not_fresh")
    runs_dir = _resolved_existing_dir(root / "runs", "runs_root_invalid")
    if not _inside(runs_dir, root):
        raise F3PreflightError("runs_root_outside_workspace")
    expected_parent = runs_dir
    # Inspect the caller-supplied parent before resolving it. Otherwise a
    # symlink alias pointing back to the approved runs directory would pass
    # the resolved-path equality test while the receipt retained the alias.
    parent = _resolved_existing_dir(out.parent, "output_parent_invalid")
    if parent != expected_parent or out.name != frozen["run_id"]:
        raise F3PreflightError("output_root_not_bound_to_run")
    if _inside(out, fixtures) or _inside(fixtures, out):
        raise F3PreflightError("fixture_output_overlap")

    manifest_hash = contract.sha256_json(dict(manifest))
    rows_hash = denominator["rows_sha256"]
    binding = {
        "run_id": frozen["run_id"],
        "dataset_kind": frozen["dataset_kind"],
        "manifest_sha256": manifest_hash,
        "rows_sha256": rows_hash,
        "workspace_root": str(root),
        "fixture_root": str(fixtures),
        "output_root": str(out),
        "denominator": denominator,
        "execution_performed": False,
        "container_start_approved": False,
        "real_data_accepted": False,
        "forecast_effect": "not_confirmed",
        "prohibited_artifacts": [],
    }
    binding["preflight_sha256"] = hashlib.sha256(
        contract.canonical_json(binding).encode("utf-8")
    ).hexdigest()
    return binding
