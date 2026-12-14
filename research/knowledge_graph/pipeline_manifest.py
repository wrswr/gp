"""Shared source manifest for the isolated research pipeline.

The manifest is deliberately dependency-free and fail-closed. It binds
research forecasts and fitted candidate models to the exact local code set;
it does not establish historical point-in-time code availability by itself.
"""
from __future__ import annotations

import hashlib
from pathlib import Path, PurePosixPath
from typing import Any

from .contracts import sha256_json


PIPELINE_VERSION = "kg-daily-candidate-v2"
PIPELINE_SOURCE_FILES = (
    "research/knowledge_graph/contracts.py",
    "research/knowledge_graph/service.py",
    "research/knowledge_graph/forecast.py",
    "research/knowledge_graph/factor_model.py",
    "research/knowledge_graph/factor_catalog.py",
    "research/knowledge_graph/factor_observation.py",
    "research/knowledge_graph/feature_preprocessing.py",
    "research/knowledge_graph/extraction.py",
    "research/knowledge_graph/entity_resolution.py",
    "research/knowledge_graph/retrieval.py",
    "research/knowledge_graph/case_indexes.py",
    "research/knowledge_graph/vector_index.py",
    "research/knowledge_graph/permissions.py",
    "research/knowledge_graph/source_adapter.py",
    "research/knowledge_graph/windows.py",
    "research/knowledge_graph/labels.py",
    "research/knowledge_graph/evaluation.py",
    "research/knowledge_graph/trial_protocol.py",
    "research/knowledge_graph/store.py",
    "research/knowledge_graph/api.py",
    "research/knowledge_graph/view.py",
    "research/knowledge_graph/pipeline_manifest.py",
    "research/knowledge_graph/lab_app.py",
    "research/knowledge_graph/requirements-research.txt",
    "analysis/daily_forecast_service.py",
    "analysis/formal_factor_mapping.py",
    "analysis/factors/daily.py",
    "analysis/factors/registry.py",
)


def pipeline_code_manifest() -> dict[str, Any]:
    """Hash the executable research pipeline, rejecting missing/linked files."""
    root = Path(__file__).resolve().parents[2]
    files = []
    failures: dict[str, str] = {}
    for relative in PIPELINE_SOURCE_FILES:
        rel = PurePosixPath(relative)
        path = root.joinpath(*rel.parts)
        cursor = root
        has_symlink = False
        for part in rel.parts:
            cursor = cursor / part
            has_symlink = has_symlink or cursor.is_symlink()
        if has_symlink:
            failures[relative] = "pipeline_source_symlink_not_allowed"
            continue
        try:
            resolved = path.resolve(strict=True)
            resolved.relative_to(root)
            if not resolved.is_file():
                raise OSError("not_a_regular_file")
            digest = hashlib.sha256(resolved.read_bytes()).hexdigest()
        except (OSError, ValueError):
            failures[relative] = "pipeline_source_missing_or_outside_root"
            continue
        files.append({"path": relative, "sha256": digest})
    files.sort(key=lambda item: item["path"])
    manifest_body = {"version": PIPELINE_VERSION, "files": files}
    complete = len(files) == len(PIPELINE_SOURCE_FILES) and not failures
    return {
        "status": "complete" if complete else "unavailable",
        "pipeline_version": PIPELINE_VERSION,
        "pipeline_code_sha256": sha256_json(manifest_body) if complete else None,
        "files": files,
        "expected_file_count": len(PIPELINE_SOURCE_FILES),
        "hashed_file_count": len(files),
        "failures": dict(sorted(failures.items())),
    }
