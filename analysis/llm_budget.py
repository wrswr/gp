"""Persistent, conservative budget ledger for quick-review model calls.

Defaults are operational safeguards, not customer-approved spending policy.
Rates and currency must be explicitly supplied by the active model config.
"""
from __future__ import annotations

from datetime import datetime
from hashlib import sha256
import json
import sqlite3
import uuid
from zoneinfo import ZoneInfo

DEFAULT_POLICY = {
    "policy_version": "quick-review-budget-default-v2-unapproved",
    "currency": "USD",
    "max_input_tokens": 2600,
    "max_output_tokens": 700,
    "max_call_amount": 0.05,
    "max_daily_amount": 1.00,
    "timeout_seconds": 6,
    "max_total_call_seconds": 12,
}
_HARD_CEILINGS = {
    "max_input_tokens": 2600, "max_output_tokens": 700,
    "max_call_amount": 0.05, "max_daily_amount": 1.00,
    "timeout_seconds": 6,
    "max_total_call_seconds": 12,
}
_TZ = ZoneInfo("Asia/Shanghai")


class BudgetDenied(RuntimeError):
    pass


def _connection():
    from data_store.connection import db_path
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=10, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=10000")
    conn.execute("""CREATE TABLE IF NOT EXISTS llm_budget_reservation (
        reservation_id TEXT PRIMARY KEY,
        budget_day TEXT NOT NULL,
        model_key TEXT NOT NULL,
        currency TEXT,
        price_version TEXT,
        price_evidence_ref TEXT,
        policy_version TEXT NOT NULL,
        policy_source TEXT NOT NULL,
        policy_json TEXT NOT NULL,
        reserved_amount REAL,
        actual_amount REAL,
        overage_amount REAL NOT NULL DEFAULT 0,
        status TEXT NOT NULL CHECK(status IN ('reserved','settled','unknown','blocked')),
        input_price_per_1k REAL,
        output_price_per_1k REAL,
        input_tokens_reserved INTEGER,
        output_tokens_reserved INTEGER,
        input_token_estimate INTEGER,
        token_estimator TEXT,
        usage_json TEXT,
        reason TEXT,
        request_sha256 TEXT,
        created_at TEXT NOT NULL,
        settled_at TEXT
    )""")
    existing_columns = {row["name"] for row in conn.execute(
        "PRAGMA table_info(llm_budget_reservation)").fetchall()}
    for column, declaration in {
        "price_evidence_ref": "TEXT",
        "policy_source": "TEXT NOT NULL DEFAULT 'legacy_unknown'",
        "policy_json": "TEXT NOT NULL DEFAULT '{}'",
        "input_token_estimate": "INTEGER",
        "token_estimator": "TEXT",
        "overage_amount": "REAL NOT NULL DEFAULT 0",
    }.items():
        if column not in existing_columns:
            conn.execute(f"ALTER TABLE llm_budget_reservation ADD COLUMN {column} {declaration}")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_llm_budget_day_model "
                 "ON llm_budget_reservation(budget_day, model_key, currency, status)")
    return conn


def _policy(llm_config) -> dict:
    configured = (llm_config.config.get("quick_review_budget", {})
                  if isinstance(getattr(llm_config, "config", None), dict) else {})
    policy = dict(DEFAULT_POLICY)
    if isinstance(configured, dict):
        for key in _HARD_CEILINGS:
            if key in configured:
                try:
                    value = float(configured[key])
                    if value <= 0 or value > _HARD_CEILINGS[key]:
                        raise ValueError
                    policy[key] = int(value) if key.endswith("tokens") or key.endswith("seconds") else value
                except (TypeError, ValueError):
                    raise BudgetDenied(f"预算策略字段无效: {key}")
        if configured.get("policy_version"):
            policy["policy_version"] = str(configured["policy_version"])[:100]
        if configured.get("currency"):
            policy["currency"] = str(configured["currency"]).strip().upper()[:8]
    policy["policy_source"] = "configured" if configured else "default_unapproved"
    return policy


def reserve(model: str, prompt: str, model_config: dict, llm_config=None) -> dict:
    """Atomically reserve cost where provider token billing caps are documented."""
    policy = _policy(llm_config)
    input_token_estimate = max(1, (len(prompt.encode("utf-8")) + 1) // 2)
    input_tokens_reserved = int(policy["max_input_tokens"])
    output_tokens = int(policy["max_output_tokens"])
    if input_token_estimate > policy["max_input_tokens"]:
        raise BudgetDenied("输入超过快评token预算")

    now = datetime.now(_TZ)
    budget_day = now.date().isoformat()
    created = now.isoformat(timespec="microseconds")
    reservation_id = str(uuid.uuid4())
    price_version = str(model_config.get("price_version") or "")[:100]
    price_evidence_ref = str(model_config.get("price_evidence_ref") or "").strip()[:500]
    currency = str(model_config.get("price_currency") or "").strip().upper()[:8]
    try:
        input_rate = float(model_config["price_input_per_1k"])
        output_rate = float(model_config["price_output_per_1k"])
        input_limit_confirmed = model_config.get("quick_review_max_input_tokens")
        billed_output_limit = model_config.get("quick_review_max_billed_output_tokens")
        billing_scope = model_config.get("quick_review_billing_scope")
        if (input_rate < 0 or output_rate < 0 or not currency
                or not price_evidence_ref
                or not isinstance(input_limit_confirmed, int)
                or input_limit_confirmed < input_tokens_reserved
                or not isinstance(billed_output_limit, int)
                or billed_output_limit < output_tokens
                or billing_scope != "input_output_including_reasoning"):
            raise ValueError
        if not price_version:
            price_version = "config-sha256:" + sha256(
                json.dumps({"input": input_rate, "output": output_rate,
                            "currency": currency, "input_cap": input_tokens_reserved,
                            "output_cap": output_tokens, "billing_scope": billing_scope,
                            "evidence_ref": price_evidence_ref}, sort_keys=True).encode()
            ).hexdigest()
    except (KeyError, TypeError, ValueError):
        conn = _connection()
        try:
            conn.execute("""INSERT INTO llm_budget_reservation (
                reservation_id,budget_day,model_key,currency,price_version,
                price_evidence_ref,policy_version,policy_source,policy_json,reserved_amount,status,
                reason,request_sha256,created_at
                ) VALUES (?,?,?,?,?,?,?,?, ?,NULL,'blocked',?,?,?)""",
                (reservation_id, budget_day, model, currency or None, price_version or None,
                 price_evidence_ref or None,
                 policy["policy_version"], policy["policy_source"],
                 json.dumps(policy, sort_keys=True, separators=(",", ":")),
                "price_currency_or_billing_cap_unknown",
                 sha256(prompt.encode("utf-8")).hexdigest(), created))
        finally:
            conn.close()
        raise BudgetDenied("供应商价格或币种未知，费用预留上界不可证明")

    if currency != policy["currency"]:
        raise BudgetDenied("价格币种与预算策略币种不一致")
    worst = (input_tokens_reserved * input_rate + output_tokens * output_rate) / 1000
    if worst > policy["max_call_amount"]:
        raise BudgetDenied("单次快评费用预算不足")

    conn = _connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("""SELECT COALESCE(SUM(
            CASE WHEN status='settled' THEN actual_amount ELSE reserved_amount END
            ),0) AS used FROM llm_budget_reservation
            WHERE budget_day=? AND currency=?
              AND status IN ('reserved','settled','unknown')""",
            (budget_day, currency)).fetchone()
        used = float(row["used"] or 0)
        if used + worst > policy["max_daily_amount"]:
            conn.rollback()
            raise BudgetDenied("当日快评预算余额不足")
        conn.execute("""INSERT INTO llm_budget_reservation (
            reservation_id,budget_day,model_key,currency,price_version,
            price_evidence_ref,policy_version,policy_source,policy_json,reserved_amount,status,input_price_per_1k,
            output_price_per_1k,input_tokens_reserved,output_tokens_reserved,input_token_estimate,token_estimator,
            request_sha256,created_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,'reserved',?,?,?,?,?,?,?,?)""",
            (reservation_id, budget_day, model, currency, price_version, price_evidence_ref,
             policy["policy_version"], policy["policy_source"],
             json.dumps(policy, sort_keys=True, separators=(",", ":")),
             worst, input_rate, output_rate,
             input_tokens_reserved, output_tokens, input_token_estimate,
             "utf8_length_div2_estimate_v1", sha256(prompt.encode("utf-8")).hexdigest(), created))
        conn.commit()
    except Exception:
        if conn.in_transaction:
            conn.rollback()
        raise
    finally:
        conn.close()
    return {"reservation_id": reservation_id, "reserved_amount": worst,
            "budget_day": budget_day, "model_key": model,
            "currency": currency, "price_version": price_version,
            "price_evidence_ref": price_evidence_ref,
            "policy_version": policy["policy_version"],
            "policy_source": policy["policy_source"],
            "input_rate": input_rate, "output_rate": output_rate,
            "input_tokens_reserved": input_tokens_reserved,
            "output_tokens_reserved": output_tokens,
            "input_token_estimate": input_token_estimate,
            "token_estimator": "utf8_length_div2_estimate_v1",
            "billing_scope": "input_output_including_reasoning",
            "timeout_seconds": policy["timeout_seconds"],
            "max_total_call_seconds": policy["max_total_call_seconds"]}


def settle(reservation: dict, usage: dict | None) -> dict:
    """Settle known usage; missing usage remains an auditable charged reservation."""
    input_tokens = usage.get("prompt_tokens", usage.get("input_tokens")) if isinstance(usage, dict) else None
    output_tokens = usage.get("completion_tokens", usage.get("output_tokens")) if isinstance(usage, dict) else None
    now = datetime.now(_TZ).isoformat(timespec="microseconds")
    conn = _connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT status,reserved_amount FROM llm_budget_reservation WHERE reservation_id=?",
                           (reservation["reservation_id"],)).fetchone()
        if row is None:
            raise RuntimeError("预算预留台账记录缺失")
        if row["status"] != "reserved":
            conn.rollback()
            raise RuntimeError("预算预留已结算或状态未知")
        if not isinstance(input_tokens, (int, float)) or not isinstance(output_tokens, (int, float)):
            conn.execute("UPDATE llm_budget_reservation SET status='unknown',usage_json=?,settled_at=? "
                         "WHERE reservation_id=?",
                         (json.dumps(usage, ensure_ascii=False, default=str) if usage is not None else None,
                          now, reservation["reservation_id"]))
            conn.commit()
            return {"status": "unknown", "reserved_amount": row["reserved_amount"],
                    "actual_amount": None, "currency": reservation["currency"],
                    "budget_day": reservation["budget_day"], "model_key": reservation["model_key"],
                    "price_version": reservation["price_version"],
                    "price_evidence_ref": reservation["price_evidence_ref"],
                    "policy_version": reservation["policy_version"]}
        if input_tokens < 0 or output_tokens < 0:
            raise ValueError("provider usage不能为负值")
        actual = (input_tokens * reservation["input_rate"] +
                  output_tokens * reservation["output_rate"]) / 1000
        overage = max(0.0, actual - float(row["reserved_amount"] or 0))
        over_reservation = overage > 0
        conn.execute("UPDATE llm_budget_reservation SET status='settled',actual_amount=?,overage_amount=?,usage_json=?,settled_at=?,reason=? "
                     "WHERE reservation_id=?",
                     (actual, overage, json.dumps(usage, ensure_ascii=False, default=str), now,
                      "provider_usage_exceeded_reserved_bound" if over_reservation else None,
                      reservation["reservation_id"]))
        conn.commit()
        return {"status": "known", "reserved_amount": row["reserved_amount"],
                "actual_amount": actual, "currency": reservation["currency"],
                "overage_amount": overage,
                "budget_day": reservation["budget_day"], "model_key": reservation["model_key"],
                "price_version": reservation["price_version"],
                "price_evidence_ref": reservation["price_evidence_ref"],
                "policy_version": reservation["policy_version"],
                "input_tokens": int(input_tokens), "output_tokens": int(output_tokens),
                "over_reservation": over_reservation}
    except Exception:
        if conn.in_transaction:
            conn.rollback()
        raise
    finally:
        conn.close()
