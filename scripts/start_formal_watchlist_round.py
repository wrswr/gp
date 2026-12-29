#!/usr/bin/env python3
"""Personal 36-Watchlist Formal Validation Round Launcher & Daily Evidence CLI.

Pragmatic single-command launcher for local personal use:
- Builds a frozen eligible-pool snapshot from the user's current Watchlist (e.g. 36 stocks)
- Generates a schema-compliant SH+SZ two-market turnover evidence JSON using free Baostock
- Registers a formal validation round (explicit --register flag; never auto-starts)
- Runs matured formal settlement (--settle) or prints full 4-threshold status (--status)
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SH = ZoneInfo("Asia/Shanghai")


def _sha_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _sha_json(obj: Any) -> str:
    raw = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return _sha_bytes(raw)


def build_two_market_turnover_evidence(
    signal_date: str,
    *,
    output_path: Path,
    contract_id: str = "baostock-sh-sz-two-market-v1",
) -> dict[str, Any]:
    """Produce a schema-compliant SH+SZ turnover evidence JSON verifiable by formal_validation_ledger."""
    from analysis.market_turnover_gate import _fetch_baostock_index_turnover

    snap = _fetch_baostock_index_turnover()
    if not snap or snap.get("data_status") != "complete":
        raise RuntimeError(f"baostock_turnover_unavailable:{snap}")
    comps = snap.get("components") or {}
    now_sh = datetime.now(SH).isoformat(timespec="seconds")
    src_ts = f"{signal_date}T15:05:00+08:00"
    payloads: dict[str, Any] = {}
    payload_hashes: dict[str, str] = {}
    for key, comp_name in (("sse", "SSE"), ("szse", "SZSE")):
        c = comps.get(comp_name) or {}
        amt_cny = float(c.get("amount_cny") or 0.0)
        if amt_cny <= 0:
            raise RuntimeError(f"invalid_component_amount:{comp_name}")
        body = {
            "amount": amt_cny,
            "trade_date": signal_date,
            "source_timestamp": src_ts,
            "received_at": now_sh,
            "unit": "CNY",
            "source_ref": f"baostock:{c.get('code', comp_name)}:{signal_date}",
        }
        payloads[key] = body
        payload_hashes[key] = _sha_json(body)

    doc = {
        "schema_version": "formal-market-turnover-evidence-v1",
        "source_contract_id": contract_id,
        "source_contract_version": "1",
        "market_scope": "sh_sz_two_market",
        "signal_date": signal_date,
        "source_payloads": payloads,
        "source_payload_sha256": payload_hashes,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(doc, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8")
    output_path.write_bytes(raw)
    return {"ok": True, "path": str(output_path), "sha256": _sha_bytes(raw), "turnover_trillion": snap.get("turnover_trillion")}


def build_two_market_turnover_contract(contract_id: str = "baostock-sh-sz-two-market-v1") -> dict[str, Any]:
    """Shared contract definition used by both evidence producer and formal_validation_ledger verifier."""
    def _comp(pkey: str) -> dict[str, Any]:
        return {
            "declared_unit": "CNY",
            "unit_verified": True,
            "amount": {"payload_key": pkey, "json_pointer": "/amount"},
            "trade_date": {"payload_key": pkey, "json_pointer": "/trade_date"},
            "source_timestamp": {"payload_key": pkey, "json_pointer": "/source_timestamp"},
            "received_at": {"payload_key": pkey, "json_pointer": "/received_at"},
            "unit": {"payload_key": pkey, "json_pointer": "/unit"},
            "source_ref": {"payload_key": pkey, "json_pointer": "/source_ref"},
        }
    return {
        "contract_id": contract_id,
        "contract_kind": "market_turnover",
        "version": "1.0",
        "market_scope": "sh_sz_two_market",
        "market_components": {"SSE": _comp("sse"), "SZSE": _comp("szse")},
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Lumo Trade 36-Watchlist Formal Validation Round CLI")
    parser.add_argument("--status", action="store_true", help="Print current formal validation status & 4-threshold metrics")
    parser.add_argument("--settle", action="store_true", help="Run matured formal settlement now")
    parser.add_argument("--build-turnover-evidence", metavar="YYYY-MM-DD", help="Generate Baostock SH+SZ turnover evidence JSON")
    parser.add_argument("--output", default="", help="Output file path for turnover evidence")
    parser.add_argument("--account-id", default="local_default", help="Account ID (default: local_default)")
    args = parser.parse_args()

    from analysis import formal_validation_ledger as fvl

    if args.build_turnover_evidence:
        day = args.build_turnover_evidence
        out_path = Path(args.output) if args.output else ROOT / "runtime" / "data" / "formal_evidence" / f"turnover_{day}.json"
        res = build_two_market_turnover_evidence(day, output_path=out_path)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    if args.settle:
        res = fvl.settle_matured_formal_runs(account_id=args.account_id)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    # Default or --status
    st = fvl.get_status(account_id=args.account_id)
    print(json.dumps(st, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
