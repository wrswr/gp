"""Self-contained End-to-End Integration Tests for formal_validation_ledger.

Exercises real SQLite tables end-to-end (no pytest dependency):
  register_preregistration -> verify_formal_turnover_evidence_file (sh_sz_two_market)
  -> freeze_daily_batch -> settlement rows (pass + rejected groups) -> get_status()
  -> decision_metrics.
Any regression of P0-1 (NameError on freeze), P0-2 (TypeError/key mismatch in get_status),
or P0-4 (amount_trillion key mismatch) immediately turns this suite RED.
"""
import hashlib
import json
import shutil
import sqlite3
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from analysis import formal_validation_ledger as fvl

SH = ZoneInfo("Asia/Shanghai")
COMMIT = "a" * 40


def _sha_bytes(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _sha_json(obj) -> str:
    raw = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _projection(kind: str = "stock") -> dict:
    if kind == "stock":
        fields = {
            "code": "price:/code", "trade_date": "price:/trade_date",
            "open": "price:/open", "close": "price:/close",
            "open_execution_status": "open_status:/status",
            "close_execution_status": "close_status:/status",
            "price_source_ref": "price:/source_ref", "price_payload_sha256": "price#sha256",
            "adjustment_mode": "price:/adjustment_mode", "adjustment_contract_id": "price:/adjustment_contract_id",
            "price_received_at": "price:/received_at",
            "open_status_source_ref": "open_status:/source_ref", "open_status_payload_sha256": "open_status#sha256",
            "open_event_at": "open_status:/event_at", "open_status_received_at": "open_status:/received_at",
            "close_status_source_ref": "close_status:/source_ref", "close_status_payload_sha256": "close_status#sha256",
            "close_event_at": "close_status:/event_at", "close_status_received_at": "close_status:/received_at",
        }
    else:
        fields = {
            "instrument_code": "price:/instrument_code", "trade_date": "price:/trade_date",
            "index_name": "identity:/index_name", "open": "price:/open", "close": "price:/close",
            "price_source_ref": "price:/source_ref", "price_payload_sha256": "price#sha256",
            "adjustment_mode": "price:/adjustment_mode", "adjustment_contract_id": "price:/adjustment_contract_id",
            "open_event_at": "price:/open_event_at", "close_event_at": "price:/close_event_at",
            "price_received_at": "price:/received_at",
            "identity_status": "identity:/status", "identity_source_ref": "identity:/source_ref",
            "identity_payload_sha256": "identity#sha256",
        }
    proj = {}
    for field, encoded in fields.items():
        if encoded.endswith("#sha256"):
            proj[field] = {"payload_key": encoded[:-7], "json_pointer": "", "transform": "payload_sha256"}
        else:
            pk, ptr = encoded.split(":", 1)
            proj[field] = {"payload_key": pk, "json_pointer": ptr}
    return proj


def _make_e2e_project(tmp_path: Path, *, account: str = "acct-a", round_id: str = "round-e2e-1") -> tuple[Path, dict]:
    root = tmp_path / "project"
    (root / "analysis").mkdir(parents=True)
    (root / "docs").mkdir()
    (root / "config").mkdir()
    (root / "data").mkdir()
    shutil.copyfile(fvl.__file__, root / "analysis" / "formal_validation_ledger.py")
    codes = ["000538", "600031"]
    pool_path = root / "data" / "pool.json"
    pool_path.write_text(json.dumps(codes, separators=(",", ":")), encoding="utf-8")
    backup_path = root / "data" / "backup.sqlite"
    backup_path.write_bytes(b"e2e-backup")
    config_path = root / "config" / "formal.json"
    config_path.write_text('{"e2e":true}', encoding="utf-8")

    stock_c_path = root / "docs" / "stock-contract.json"
    stock_c_path.write_text('{"v":1}', encoding="utf-8")
    stock_contract = {
        "contract_id": "test-stock-bars-v1", "version": "1",
        "summary": "E2E stock contract", "instrument_kind": "stock",
        "record_projection": _projection("stock"),
        "contract_ref": "docs/stock-contract.json", "contract_sha256": _sha_bytes(stock_c_path),
        "adapter_ref": "analysis/formal_validation_ledger.py",
        "adapter_sha256": _sha_bytes(root / "analysis" / "formal_validation_ledger.py"),
    }

    unit_path = root / "docs" / "market-unit.txt"
    unit_path.write_text("Baostock native CNY", encoding="utf-8")
    market_components = {}
    for name in ("SSE", "SZSE"):
        market_components[name] = {
            field: {"payload_key": name.lower(), "json_pointer": f"/{field}"}
            for field in ("amount", "trade_date", "source_timestamp", "received_at", "unit", "source_ref")
        }
        market_components[name].update({
            "declared_unit": "CNY", "unit_verified": True,
            "unit_evidence_ref": "docs/market-unit.txt", "unit_evidence_sha256": _sha_bytes(unit_path),
        })
    mkt_c_path = root / "docs" / "market-turnover-contract.json"
    mkt_c_path.write_text('{"scope":"sh_sz_two_market"}', encoding="utf-8")
    market_contract = {
        "contract_id": "baostock-sh-sz-two-market-v1", "version": "1",
        "summary": "SH+SZ two-market free Baostock turnover contract",
        "instrument_kind": "market_turnover",
        "market_scope": "sh_sz_two_market",
        "market_components": market_components,
        "contract_ref": "docs/market-turnover-contract.json", "contract_sha256": _sha_bytes(mkt_c_path),
        "adapter_ref": "analysis/formal_validation_ledger.py",
        "adapter_sha256": _sha_bytes(root / "analysis" / "formal_validation_ledger.py"),
    }

    idx_c_path = root / "docs" / "csi-contract.json"
    idx_c_path.write_text('{"v":1}', encoding="utf-8")
    index_contract = {
        "contract_id": "test-csi-index-v1", "version": "1",
        "summary": "CSI index contract", "instrument_kind": "index",
        "record_projection": _projection("index"),
        "contract_ref": "docs/csi-contract.json", "contract_sha256": _sha_bytes(idx_c_path),
        "adapter_ref": "analysis/formal_validation_ledger.py",
        "adapter_sha256": _sha_bytes(root / "analysis" / "formal_validation_ledger.py"),
    }

    config = {"files": [{"path": "config/formal.json", "sha256": _sha_bytes(config_path)}]}
    rules = {
        "gate_config": {"threshold_trillion": 1.50, "market_scope": "sh_sz_two_market"},
        "weights": {"pv": 0.80, "factor": 0.35, "risk": 0.45},
        "thresholds": {"direction": 0.22},
        "eligible_pool_rule": "personal_36_watchlist_frozen",
    }
    contracts = sorted([stock_contract, market_contract, index_contract], key=lambda item: item["contract_id"])
    manifest = {
        "account_id": account,
        "round_id": round_id,
        "model_version": f"{COMMIT}:{fvl._sha(config)}",
        "git_tag": "formal-e2e-tag",
        "git_commit": COMMIT,
        "decision_date": "2026-12-20",
        "signal_start_date": "2026-12-01",
        "signal_end_date": "2026-12-10",
        "timezone": "Asia/Shanghai",
        "rules_snapshot": rules,
        "rules_sha256": fvl._sha(rules),
        "config_snapshot": config,
        "config_sha256": fvl._sha(config),
        "eligible_pool_codes": codes,
        "eligible_pool_sha256": fvl._sha(codes),
        "pool_source_ref": "data/pool.json",
        "pool_source_sha256": _sha_bytes(pool_path),
        "backup_ref": "data/backup.sqlite",
        "backup_sha256": _sha_bytes(backup_path),
        "settlement_source_contracts": contracts,
        "settlement_source_contracts_sha256": fvl._sha(contracts),
    }
    return root, manifest


def _repo_state(*_args, **_kwargs):
    return {"head": COMMIT, "tag_commit": COMMIT, "worktree_clean": True}


def _write_two_market_evidence(
    root: Path, *, account: str, round_id: str, job_id: str, signal_date: str,
    sse_cny: float = 7.5e11, szse_cny: float = 8.7e11,
) -> Path:
    sse = {
        "amount": sse_cny, "trade_date": signal_date,
        "source_timestamp": f"{signal_date}T15:05:00+08:00",
        "received_at": f"{signal_date}T15:06:00+08:00",
        "unit": "CNY", "source_ref": f"baostock:sh.000001:{signal_date}",
    }
    szse = {
        "amount": szse_cny, "trade_date": signal_date,
        "source_timestamp": f"{signal_date}T15:05:00+08:00",
        "received_at": f"{signal_date}T15:06:00+08:00",
        "unit": "CNY", "source_ref": f"baostock:sz.399001:{signal_date}",
    }
    doc = {
        "schema_version": "formal-market-turnover-evidence-v1",
        "account_id": account,
        "round_id": round_id,
        "review_job_id": job_id,
        "signal_date": signal_date,
        "input_cutoff_at": f"{signal_date}T15:09:00+08:00",
        "source_contract_id": "baostock-sh-sz-two-market-v1",
        "source_contract_version": "1",
        "contract_sha256": _sha_bytes(root / "docs" / "market-turnover-contract.json"),
        "adapter_sha256": _sha_bytes(root / "analysis" / "formal_validation_ledger.py"),
        "source_payloads": {"sse": sse, "szse": szse},
        "source_payload_sha256": {
            "sse": fvl._payload_digest(sse),
            "szse": fvl._payload_digest(szse),
        },
    }
    ev_path = root / "data" / f"turnover_{round_id}_{signal_date}.json"
    ev_path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    return ev_path


def _make_candidate(
    code: str,
    *,
    day: str,
    amount_trillion: float,
    source: str,
    payload_sha: str,
    admitted: bool = True,
) -> dict:
    digest = "b" * 64
    base = {
        "code": code,
        "candidate_state": "scored" if admitted else "post_gate_rejected",
        "raw_score": 71.0 if admitted else 42.0,
        "risk_reasons": [] if admitted else ["existing_recommendation_admission_rejected"],
        "evidence_refs": {
            "identity_ref": {"snapshot": "e2e-snapshot", "code": code},
            "identity_sha256": digest,
            "qfq_snapshot_ref": {"code": code, "day": day, "source": "baostock"},
            "qfq_payload_sha256": digest,
            "input_batch_id": f"batch-{code}",
            "input_received_at": f"{day}T15:02:00+08:00",
            "adjustment_contract_id": "baostock-qfq-v1",
            "adjustment_anchor_date": day,
            "input_payload_sha256": digest,
            "anchor_bar_ref": {"batch_id": f"batch-{code}", "payload_sha256": digest},
        },
        "pre_gate_status": "pass" if admitted else "fail",
        "pre_gate_amount_trillion": amount_trillion,
        "pre_gate_source": source,
        "post_gate_status": "pass" if admitted else "fail",
        "post_gate_amount_trillion": amount_trillion,
        "post_gate_source": source,
        "post_gate_trade_date": day,
        "post_gate_payload_sha256": payload_sha,
        "forward_ledger_id": None,
    }
    if not admitted:
        base["post_gate_reason"] = "existing_recommendation_admission_rejected"
    return base


class TestFormalLedgerE2EPipeline(unittest.TestCase):
    def test_1_e2e_register_freeze_with_two_market_evidence_and_get_status(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            tmp_path = Path(td)
            root, manifest = _make_e2e_project(tmp_path, round_id="round-e2e-1")
            db = tmp_path / "e2e.sqlite"

            with patch.object(fvl, "_project_root", return_value=root), \
                 patch.object(fvl, "_repository_state", side_effect=_repo_state), \
                 patch.object(fvl, "_server_now", return_value=datetime(2026, 11, 30, 16, 0, tzinfo=SH)):
                reg = fvl.register_preregistration(manifest, db_path=db, project_root=root)
                self.assertTrue(reg["ok"], reg)
                self.assertEqual(reg["registration_status"], "preregistered")

                # Duplicate active round on same account must be blocked
                root2, manifest2 = _make_e2e_project(tmp_path / "r2", round_id="round-e2e-2")
                reg_dup = fvl.register_preregistration(manifest2, db_path=db, project_root=root2)
                self.assertFalse(reg_dup["ok"])
                self.assertIn("another_round_already_preregistered_for_account", reg_dup["blockers"])

            # Freeze Day 1 with real two-market turnover evidence (verifies P0-1 no NameError & P0-4 amount_trillion)
            with patch.object(fvl, "_project_root", return_value=root), \
                 patch.object(fvl, "_repository_state", side_effect=_repo_state), \
                 patch.object(fvl, "_server_now", return_value=datetime(2026, 12, 1, 15, 10, tzinfo=SH)):
                ev_path = _write_two_market_evidence(
                    root, account="acct-a", round_id="round-e2e-1", job_id="job-e2e-1",
                    signal_date="2026-12-01",
                )
                ver = fvl.verify_formal_turnover_evidence_file(
                    account_id="acct-a", round_id="round-e2e-1", review_job_id="job-e2e-1",
                    signal_date="2026-12-01", input_cutoff_at="2026-12-01T15:09:00+08:00",
                    evidence_file=ev_path, db_path=db,
                )
                self.assertEqual(ver["status"], "complete", ver)
                real_amt = round(float(ver["amount_trillion"]), 6)
                self.assertAlmostEqual(real_amt, 1.62, places=4)

                candidates = [
                    _make_candidate("000538", day="2026-12-01", amount_trillion=real_amt, source=ver["source"], payload_sha=ver["payload_sha256"], admitted=True),
                    _make_candidate("600031", day="2026-12-01", amount_trillion=real_amt, source=ver["source"], payload_sha=ver["payload_sha256"], admitted=False),
                ]
                frz = fvl.freeze_daily_batch(
                    account_id="acct-a", round_id="round-e2e-1", signal_date="2026-12-01",
                    input_cutoff_at="2026-12-01T15:09:00+08:00", candidates=candidates,
                    db_path=db, turnover_evidence_file=ev_path, review_job_id="job-e2e-1",
                )
                self.assertTrue(frz["ok"], frz)
                run_id = frz["run_id"]

                # Insert settled rows for both pass & rejected groups
                conn = sqlite3.connect(str(db))
                try:
                    cols = {r[1] for r in conn.execute("PRAGMA table_info(formal_settlement_results)").fetchall()}
                    base_vals = {
                        "result_id": "res-pass-1", "account_id": "acct-a", "round_id": "round-e2e-1",
                        "run_id": run_id, "code": "000538", "signal_date": "2026-12-01",
                        "settlement_status": "settled", "entry_session_date": "2026-12-02",
                        "entry_price": 58.50, "exit_session_date": "2026-12-04", "exit_price": 60.25,
                        "delay_sessions": 0, "gross_return": 0.0299, "net_return_30bps": 0.0269,
                        "primary_benchmark_status": "available", "primary_benchmark_return": 0.0100,
                        "primary_excess": 0.0199, "primary_net_minus_gross_benchmark_30bps": 0.0169,
                        "secondary_benchmark_status": "available", "secondary_benchmark_return": 0.0080,
                        "secondary_excess": 0.0219, "secondary_net_minus_gross_benchmark_30bps": 0.0189,
                        "settled_at": "2026-12-04T18:00:00+08:00", "computed_at": "2026-12-04T18:00:00+08:00",
                        "recorded_at": "2026-12-04T18:00:00+08:00",
                        "source_trace_json": "{}", "source_trace_sha256": "a" * 64, "manifest_sha256": "e" * 64,
                    }
                    use_cols = [c for c in base_vals if c in cols]
                    conn.execute(
                        f"INSERT INTO formal_settlement_results ({','.join(use_cols)}) VALUES ({','.join('?' for _ in use_cols)})",
                        [base_vals[c] for c in use_cols],
                    )
                    rej_vals = {
                        **base_vals, "result_id": "res-rej-1", "code": "600031",
                        "net_return_30bps": -0.0120, "primary_net_minus_gross_benchmark_30bps": -0.0220,
                        "manifest_sha256": "f" * 64,
                    }
                    conn.execute(
                        f"INSERT INTO formal_settlement_results ({','.join(use_cols)}) VALUES ({','.join('?' for _ in use_cols)})",
                        [rej_vals[c] for c in use_cols],
                    )
                    conn.commit()
                finally:
                    conn.close()

                # get_status() must succeed cleanly with real decision_metrics & rejected-group comparison (tests P0-2!)
                st = fvl.get_status(db_path=db, account_id="acct-a")
                self.assertEqual(st["registration_status"], "preregistered")
                dm = st["decision_metrics"]
                self.assertEqual(dm["filled_trades"], 1)
                self.assertAlmostEqual(dm["mean_trade_excess"], 0.0169, places=4)
                self.assertEqual(dm["rejected_group_comparison"]["admission_rejected"]["count"], 1)
                self.assertAlmostEqual(dm["rejected_group_comparison"]["admission_rejected"]["mean_excess"], -0.0220, places=4)

    def test_2_negative_tampered_turnover_evidence_blocked(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            tmp_path = Path(td)
            root, manifest = _make_e2e_project(tmp_path, round_id="round-tamper")
            db = tmp_path / "tamper.sqlite"

            with patch.object(fvl, "_project_root", return_value=root), \
                 patch.object(fvl, "_repository_state", side_effect=_repo_state), \
                 patch.object(fvl, "_server_now", return_value=datetime(2026, 11, 30, 16, 0, tzinfo=SH)):
                reg = fvl.register_preregistration(manifest, db_path=db, project_root=root)
                self.assertTrue(reg["ok"], reg)

            with patch.object(fvl, "_project_root", return_value=root), \
                 patch.object(fvl, "_repository_state", side_effect=_repo_state), \
                 patch.object(fvl, "_server_now", return_value=datetime(2026, 12, 1, 15, 10, tzinfo=SH)):
                ev_path = _write_two_market_evidence(
                    root, account="acct-a", round_id="round-tamper", job_id="job-tamper",
                    signal_date="2026-12-01",
                )
                ver = fvl.verify_formal_turnover_evidence_file(
                    account_id="acct-a", round_id="round-tamper", review_job_id="job-tamper",
                    signal_date="2026-12-01", input_cutoff_at="2026-12-01T15:09:00+08:00",
                    evidence_file=ev_path, db_path=db,
                )
                tampered_amt = round(float(ver["amount_trillion"]) + 0.50, 6)
                candidates = [
                    _make_candidate(code, day="2026-12-01", amount_trillion=tampered_amt, source=ver["source"], payload_sha=ver["payload_sha256"], admitted=True)
                    for code in manifest["eligible_pool_codes"]
                ]
                frz = fvl.freeze_daily_batch(
                    account_id="acct-a", round_id="round-tamper", signal_date="2026-12-01",
                    input_cutoff_at="2026-12-01T15:09:00+08:00", candidates=candidates,
                    db_path=db, turnover_evidence_file=ev_path, review_job_id="job-tamper",
                )
                self.assertFalse(frz["ok"])
                self.assertEqual(frz["reason"], "turnover_evidence_amount_mismatch")

    def test_3_negative_benchmark_v2_80pct_coverage_floor(self):
        codes = ["000538", "600031", "600519", "000001", "601318"]
        low = fvl.summarize_equal_weight_benchmarks_v2(
            frozen_codes=codes,
            primary_member_returns={"000538": 0.01, "600031": 0.02, "600519": -0.01},
            secondary_csi_return=None, secondary_source_ref=None, secondary_payload_sha256=None,
            strategy_gross_return=0.02,
        )
        self.assertEqual(low["primary_status"], "unavailable")
        self.assertEqual(low["primary_unavailable_reason"], "coverage_below_min_threshold")
        self.assertAlmostEqual(low["primary_coverage_ratio"], 0.60, places=2)

        ok = fvl.summarize_equal_weight_benchmarks_v2(
            frozen_codes=codes,
            primary_member_returns={"000538": 0.01, "600031": 0.02, "600519": -0.01, "000001": 0.02},
            secondary_csi_return=None, secondary_source_ref=None, secondary_payload_sha256=None,
            strategy_gross_return=0.02, limit_up_unfillable_members={"601318"},
        )
        self.assertEqual(ok["primary_status"], "available")
        self.assertAlmostEqual(ok["primary_coverage_ratio"], 0.80, places=2)
        self.assertIn("601318", ok["primary_excluded_members"])


if __name__ == "__main__":
    unittest.main()
