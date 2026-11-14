"""Manage factor approvals from a shell with access to the research ledger."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from .service import KnowledgeGraphResearchService
from .store import KnowledgeGraphStore, StorageBoundaryError


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--allowed-root", type=Path, required=True)
    parser.add_argument("--research-root", type=Path, required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("status")
    evidence = commands.add_parser("evidence")
    evidence.add_argument("evaluation_id")
    inspect = commands.add_parser("approval")
    inspect.add_argument("approval_id")
    approve = commands.add_parser("approve")
    approve.add_argument("evaluation_id")
    approve.add_argument("--reviewer", required=True)
    approve.add_argument("--reason", required=True)
    for name, argument in (("release", "approval_id"), ("rollback", "rollback_to")):
        change = commands.add_parser(name)
        change.add_argument(argument, type=int if name == "rollback" else str)
        change.add_argument("--expected-revision", required=True, type=int)
        change.add_argument("--operator", required=True)
        change.add_argument("--reason", required=True)
    args = parser.parse_args()
    record_id = getattr(args, "approval_id", getattr(args, "evaluation_id", None))
    if record_id is not None and (len(record_id) != 64 or any(c not in "0123456789abcdef" for c in record_id)):
        parser.error("record ID must be a lowercase SHA-256 digest")

    try:
        store = KnowledgeGraphStore(args.research_root, allowed_root=args.allowed_root)
    except (StorageBoundaryError, OSError) as exc:
        parser.error(str(exc))
    service = KnowledgeGraphResearchService(store)
    if args.command == "status":
        result = service.get_daily_factor_release()
    elif args.command == "approve":
        result = service.record_factor_promotion_approval(
            args.evaluation_id, reviewer_ref=args.reviewer, reason=args.reason,
        )
    elif args.command == "approval":
        result = service.get_factor_promotion_approval(record_id)
    elif args.command in {"release", "rollback"}:
        result = service.change_daily_factor_release(
            expected_revision=args.expected_revision, operator_ref=args.operator, reason=args.reason,
            approval_id=record_id, rollback_to=getattr(args, "rollback_to", None),
        )
    else:
        result = service.get_factor_promotion_evidence(args.evaluation_id)
    print(json.dumps(result, ensure_ascii=True, indent=2))
    return 0 if result["status"] in {"eligible_for_approval", "approved", "recorded", "baseline", "released"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
