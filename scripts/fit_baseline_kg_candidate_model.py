#!/usr/bin/env python3
"""Deprecated compatibility entry point for T4 ledger-based candidate fitting.

This command intentionally does not build labels from ``ohlcv`` or append a
trial/model directly. T4 fitting is allowed only through
``KnowledgeGraphResearchService.fit_trial_candidate`` so the immutable
forecast-snapshot, matured-label, factor-observation, and factor-definition
ledger is assembled and checked by the project contract.

Usage:
    python scripts/fit_baseline_kg_candidate_model.py <frozen_trial_version_id>
"""
from __future__ import annotations

import argparse
import json
import sys

from webui.services.paths import user_root


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trial_version_id", help="ID of a frozen, preregistered T4 trial spec")
    args = parser.parse_args(argv)

    from research.knowledge_graph.service import KnowledgeGraphResearchService
    from research.knowledge_graph.store import KnowledgeGraphStore

    root = user_root()
    store = KnowledgeGraphStore(
        root / "research" / "knowledge_graph",
        allowed_root=root / "research",
    )
    result = KnowledgeGraphResearchService(store).fit_trial_candidate(args.trial_version_id)
    print(json.dumps(result, ensure_ascii=False, sort_keys=True, default=str))
    return 0 if result.get("status") == "candidate" else 2


if __name__ == "__main__":
    raise SystemExit(main())
