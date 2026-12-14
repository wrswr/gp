from __future__ import annotations

import hashlib
import json
import math
import re
from collections import defaultdict
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from data_store.connection import get_conn, readonly_conn, sqlite_write_scope

SOURCE_ID = "eastmoney_efinance"
DETAIL_LEVEL = "daily_main_order_net_only; no order-size buckets; no investor-identity evidence"


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False, default=str)


def _sha256(value) -> str:
    return hashlib.sha256(_json(value).encode("utf-8")).hexdigest()


def validate_eastmoney_order_size_row(payload: dict, *, as_of=None) -> dict:
    """Validate one persisted order-size version using serving-consumer rules.

    This deliberately does not impose the live reader's 15-day freshness
    window; archival audits need to validate historical rows without pretending
    that old data is fresh for today's review.
    """
    from data_store.security_identity_adapter import _normalize_ts_code

    reasons = []
    now = as_of or datetime.now(ZoneInfo("Asia/Shanghai"))
    if now.tzinfo is None:
        now = now.replace(tzinfo=ZoneInfo("Asia/Shanghai"))
    try:
        captured = datetime.fromisoformat(str(payload.get("captured_at") or "").replace("Z", "+00:00"))
        if captured.tzinfo is None:
            captured = captured.replace(tzinfo=ZoneInfo("Asia/Shanghai"))
        else:
            captured = captured.astimezone(ZoneInfo("Asia/Shanghai"))
        if captured > now:
            reasons.append("captured_at_in_future")
    except (TypeError, ValueError, OverflowError):
        captured = None
        reasons.append("captured_at_invalid")

    source_id = str(payload.get("source_id") or "")
    code = _normalize_ts_code(payload.get("ts_code"))
    trade_date = str(payload.get("trade_date") or "")[:10]
    if source_id != SOURCE_ID:
        reasons.append("source_id_mismatch")
    if not code or not trade_date or len(trade_date) != 10:
        reasons.append("instrument_or_trade_date_invalid")
    if not str(payload.get("source_url") or "").startswith("https://"):
        reasons.append("source_url_invalid")

    try:
        quality = json.loads(payload.get("quality_json") or "{}")
        raw_fields = json.loads(payload.get("raw_fields_json") or "{}")
    except (TypeError, ValueError, json.JSONDecodeError):
        quality, raw_fields = {}, {}
        reasons.append("lineage_json_invalid")
    adapter_record = raw_fields.get("adapter_record") if isinstance(raw_fields, dict) else None
    raw = raw_fields.get("provider_raw_record") if isinstance(raw_fields, dict) else None
    if quality.get("status") != "accepted_provider_order_size_proxy":
        reasons.append("quality_status_not_accepted")
    if quality.get("provider_source") != SOURCE_ID:
        reasons.append("quality_source_mismatch")
    if quality.get("canonical_amount_unit") != "CNY":
        reasons.append("amount_unit_not_cny")
    if quality.get("investor_identity_observed") is not False:
        reasons.append("investor_identity_semantics_invalid")
    if not isinstance(adapter_record, dict) or not isinstance(raw, dict):
        reasons.append("raw_lineage_missing")
    else:
        if _normalize_ts_code(adapter_record.get("ts_code")) != code:
            reasons.append("lineage_instrument_mismatch")
        if str(adapter_record.get("trade_date") or "")[:10] != trade_date:
            reasons.append("lineage_trade_date_mismatch")
        if str(adapter_record.get("source_id") or "") != SOURCE_ID:
            reasons.append("lineage_source_mismatch")
        if str(adapter_record.get("source_url") or "") != str(payload.get("source_url") or ""):
            reasons.append("lineage_source_url_mismatch")
        if str(adapter_record.get("captured_at") or "") != str(payload.get("captured_at") or ""):
            reasons.append("lineage_capture_time_mismatch")
        expected_method = str(adapter_record.get("flow_basis") or adapter_record.get("method") or "")
        if expected_method != str(payload.get("method") or ""):
            reasons.append("lineage_method_mismatch")
        if str(adapter_record.get("amount_unit") or "").upper() != "CNY":
            reasons.append("lineage_amount_unit_mismatch")
        if _sha256(_observation_payload(adapter_record, raw)) != str(payload.get("raw_row_sha256") or ""):
            reasons.append("raw_row_hash_mismatch")

    try:
        table_values = {
            key: float(payload[key]) for key in (
                "main_net_cny", "super_large_net_cny", "large_net_cny",
                "medium_net_cny", "small_net_cny",
            )
        }
        if not all(math.isfinite(value) for value in table_values.values()):
            raise ValueError("nonfinite")
    except (KeyError, TypeError, ValueError, OverflowError):
        table_values = {}
        reasons.append("bucket_values_invalid")
    if table_values and abs(
        table_values["main_net_cny"]
        - table_values["super_large_net_cny"]
        - table_values["large_net_cny"]
    ) > 2.01:
        reasons.append("main_net_bucket_reconciliation_failed")
    if table_values and isinstance(adapter_record, dict):
        record_fields = {
            "main_net_cny": "net_flow_amount_cny",
            "super_large_net_cny": "buy_super_large_net_cny",
            "large_net_cny": "buy_large_net_cny",
            "medium_net_cny": "buy_medium_net_cny",
            "small_net_cny": "buy_small_net_cny",
        }
        for column, field in record_fields.items():
            try:
                value = float(adapter_record[field])
            except (KeyError, TypeError, ValueError, OverflowError):
                reasons.append("lineage_bucket_value_missing")
                break
            if not math.isfinite(value) or not math.isclose(
                value, table_values[column], rel_tol=0.0, abs_tol=0.01,
            ):
                reasons.append("lineage_bucket_value_mismatch")
                break

    return {
        "usable": not reasons,
        "reason_codes": sorted(set(reasons)),
        "captured_at_datetime": captured,
    }


def validate_eastmoney_main_flow_row(payload: dict, *, as_of=None) -> dict:
    """Validate one archived main-net row and its exact adapter lineage."""
    from data_store.security_identity_adapter import _normalize_ts_code

    reasons = []
    now = as_of or datetime.now(ZoneInfo("Asia/Shanghai"))
    if now.tzinfo is None:
        now = now.replace(tzinfo=ZoneInfo("Asia/Shanghai"))
    try:
        captured = datetime.fromisoformat(str(payload.get("captured_at") or "").replace("Z", "+00:00"))
        if captured.tzinfo is None:
            captured = captured.replace(tzinfo=ZoneInfo("Asia/Shanghai"))
        else:
            captured = captured.astimezone(ZoneInfo("Asia/Shanghai"))
        if captured > now:
            reasons.append("captured_at_in_future")
    except (TypeError, ValueError, OverflowError):
        captured = None
        reasons.append("captured_at_invalid")
    if payload.get("source_id") != SOURCE_ID:
        reasons.append("source_id_mismatch")
    if payload.get("trade_date_basis") != "provider_reported_trade_date":
        reasons.append("trade_date_basis_invalid")
    if not str(payload.get("source_url") or "").startswith("https://"):
        reasons.append("source_url_invalid")
    for key in ("raw_row_sha256", "source_page_sha256"):
        if not re.fullmatch(r"[0-9a-f]{64}", str(payload.get(key) or "")):
            reasons.append(f"{key}_invalid")
    try:
        amount = float(payload.get("net_amount_cny"))
        quality = json.loads(payload.get("quality_json") or "{}")
        raw_fields = json.loads(payload.get("raw_fields_json") or "{}")
    except (TypeError, ValueError, OverflowError, json.JSONDecodeError):
        amount, quality, raw_fields = math.nan, {}, {}
        reasons.append("main_observation_payload_invalid")
    if not math.isfinite(amount):
        reasons.append("main_amount_invalid")
    if (quality.get("status") != "accepted_for_source_archive_only"
            or quality.get("not_consumed_by_market_flow_daily") is not True
            or quality.get("canonical_amount_unit") != "CNY"
            or quality.get("upstream_http_body_captured") is not False):
        reasons.append("main_quality_contract_invalid")
    adapter_record = raw_fields.get("adapter_record") if isinstance(raw_fields, dict) else None
    raw = raw_fields.get("provider_raw_record") if isinstance(raw_fields, dict) else None
    if not isinstance(adapter_record, dict) or not isinstance(raw, dict):
        reasons.append("main_raw_lineage_missing")
    else:
        if _normalize_ts_code(adapter_record.get("ts_code")) != _normalize_ts_code(payload.get("ts_code")):
            reasons.append("main_lineage_instrument_mismatch")
        if str(adapter_record.get("trade_date") or "")[:10] != str(payload.get("trade_date") or "")[:10]:
            reasons.append("main_lineage_trade_date_mismatch")
        if adapter_record.get("source_id") != SOURCE_ID or adapter_record.get("amount_unit") != "CNY":
            reasons.append("main_lineage_contract_invalid")
        if str(adapter_record.get("source_url") or "") != str(payload.get("source_url") or ""):
            reasons.append("main_lineage_source_url_mismatch")
        if str(adapter_record.get("captured_at") or "") != str(payload.get("captured_at") or ""):
            reasons.append("main_lineage_capture_time_mismatch")
        try:
            adapter_amount = float(adapter_record.get("net_flow_amount_cny"))
        except (TypeError, ValueError, OverflowError):
            adapter_amount = math.nan
        if (not math.isfinite(adapter_amount)
                or not math.isclose(adapter_amount, amount, rel_tol=0.0, abs_tol=0.01)):
            reasons.append("main_lineage_amount_mismatch")
        if _sha256(_observation_payload(adapter_record, raw)) != str(payload.get("raw_row_sha256") or ""):
            reasons.append("main_raw_row_hash_mismatch")
    return {
        "usable": not reasons,
        "reason_codes": sorted(set(reasons)),
        "captured_at_datetime": captured,
        "net_amount_cny": amount if math.isfinite(amount) else None,
    }


def evaluate_eastmoney_order_size_versions(
    rows: list[dict], *, as_of=None, expected_main_net_cny=None,
) -> dict:
    """Separate any historically qualified version from the current latest.

    A newer invalid revision does not make an older valid row the effective
    version. Different payloads captured at the same timestamp are ambiguous
    and therefore cannot be consumed as a deterministic latest value.
    """
    checked = []
    for row in rows:
        validation = validate_eastmoney_order_size_row(row, as_of=as_of)
        if expected_main_net_cny is not None:
            try:
                expected_main = float(expected_main_net_cny)
                stored_main = float(row.get("main_net_cny"))
                if (not math.isfinite(expected_main) or not math.isfinite(stored_main)
                        or not math.isclose(expected_main, stored_main, rel_tol=0.0, abs_tol=0.01)):
                    validation["usable"] = False
                    validation["reason_codes"] = sorted(set(
                        list(validation["reason_codes"]) + ["main_net_observation_mismatch"]
                    ))
            except (TypeError, ValueError, OverflowError):
                validation["usable"] = False
                validation["reason_codes"] = sorted(set(
                    list(validation["reason_codes"]) + ["main_net_observation_invalid"]
                ))
        checked.append((row, validation))
    history_qualified = any(result["usable"] for _, result in checked)
    if not checked:
        return {
            "history_qualified": False, "latest_usable": False,
            "latest_row": None, "latest_reason_codes": ["no_versions"],
            "latest_capture_ambiguous": False,
        }
    if any(result["captured_at_datetime"] is None for _, result in checked):
        return {
            "history_qualified": history_qualified, "latest_usable": False,
            "latest_row": None, "latest_reason_codes": ["version_time_unorderable"],
            "latest_capture_ambiguous": False,
        }
    latest_at = max(result["captured_at_datetime"] for _, result in checked)
    latest = [
        (row, result) for row, result in checked
        if result["captured_at_datetime"] == latest_at
    ]
    hashes = {str(row.get("raw_row_sha256") or "") for row, _ in latest}
    if len(hashes) > 1:
        return {
            "history_qualified": history_qualified, "latest_usable": False,
            "latest_row": None, "latest_reason_codes": ["latest_capture_timestamp_ambiguous"],
            "latest_capture_ambiguous": True,
            "latest_capture_at": latest_at.isoformat(timespec="seconds"),
            "latest_version_hashes": sorted(hashes),
        }
    latest_row, latest_validation = latest[0]
    return {
        "history_qualified": history_qualified,
        "latest_usable": bool(latest_validation["usable"]),
        "latest_row": latest_row if latest_validation["usable"] else None,
        "latest_reason_codes": latest_validation["reason_codes"],
        "latest_capture_ambiguous": False,
        "latest_capture_at": latest_at.isoformat(timespec="seconds"),
        "latest_version_hashes": sorted(hashes),
    }


def _observation_payload(item: dict, raw: dict) -> dict:
    """Return stable provider observation fields, excluding retrieval metadata."""
    source = raw if isinstance(raw, dict) and raw else item
    volatile = {"captured_at", "retrieved_at", "received_at", "request_id"}
    return {key: value for key, value in source.items() if key not in volatile}


def append_efinance_observations(records: list[dict]) -> dict:
    """Append provider-specific Eastmoney flow observations; never rewrite prior rows.

    efinance does not expose the upstream HTTP response body. The required page
    digest therefore hashes the exact provider-row set returned by the adapter,
    with that scope recorded in quality_json. This is not claimed to be a wire
    response/page capture.
    """
    from data_store.security_identity_adapter import _normalize_ts_code
    from data_store.stock_universe import is_current_stock_universe_member

    grouped = defaultdict(list)
    for item in records or []:
        if not isinstance(item, dict) or str(item.get("source_id") or "") != SOURCE_ID:
            continue
        code = _normalize_ts_code(item.get("ts_code"))
        name = str(item.get("name") or "").strip()
        trade_date = str(item.get("trade_date") or "")[:10]
        if (not code or len(trade_date) != 10 or
                not is_current_stock_universe_member(code, name)):
            continue
        try:
            amount = float(item.get("net_flow_amount_cny"))
        except (TypeError, ValueError, OverflowError):
            continue
        if not math.isfinite(amount):
            continue
        raw = item.get("raw_record") if isinstance(item.get("raw_record"), dict) else {}
        captured_at = str(item.get("captured_at") or "").strip()
        url = str(item.get("source_url") or "").strip()
        if not captured_at or not url.startswith("https://"):
            continue
        grouped[(SOURCE_ID, code, captured_at)].append(
            (trade_date, raw, item, amount, name, url)
        )

    rows = []
    for (source_id, code, captured_at), values in grouped.items():
        ordered = sorted(values, key=lambda row: row[0], reverse=True)
        response_record_set = [_observation_payload(row[2], row[1]) for row in ordered]
        page_digest = _sha256({"source_id": source_id, "ts_code": code,
                               "records": response_record_set})
        for rank, (trade_date, raw, item, amount, name, url) in enumerate(ordered, start=1):
            stable_observation = _observation_payload(item, raw)
            raw_digest = _sha256(stable_observation)
            provider_method = str(
                raw.get("method") or item.get("provider_method") or item.get("method")
                or "eastmoney_main_order_net"
            )
            quality = {
                "status": "accepted_for_source_archive_only",
                "not_consumed_by_market_flow_daily": True,
                "provider_source": SOURCE_ID,
                "provider_method": provider_method,
                "canonical_flow_basis": item.get("flow_basis"),
                "canonical_amount_unit": "CNY",
                "source_page_digest_scope": "adapter_returned_request_record_set",
                "source_page_digest_excludes_retrieval_metadata": True,
                "raw_row_digest_scope": "adapter_normalized_observation_without_retrieval_metadata",
                "upstream_http_body_captured": False,
                "rank_semantics": "recency_order_within_adapter_returned_stock_history",
                "limitations": [
                    "efinance提供的单股主力净流入代理；没有可识别的交易者身份",
                    "当前封装未暴露上游HTTP原始响应体；哈希覆盖适配器返回的原始字段记录集合",
                    "不含可靠的超大单/大单拆分字段；不写入平安口径主表",
                ],
            }
            raw_fields = {"provider_raw_record": raw, "adapter_record": item}
            rows.append({
                "source_id": source_id,
                "trade_date": trade_date,
                "ts_code": code,
                "name": name or None,
                "close_raw": None,
                "pct_change": None,
                "turnover_rate": None,
                "inflow_amount_cny": None,
                "outflow_amount_cny": None,
                "net_amount_cny": amount,
                "turnover_amount_cny": None,
                "method": provider_method,
                "detail_level": DETAIL_LEVEL,
                "price_basis": "not_applicable_non_price_observation",
                "trade_date_basis": "provider_reported_trade_date",
                "source_url": url,
                "source_page_number": 1,
                "source_rank": rank,
                "source_page_sha256": page_digest,
                "raw_row_sha256": raw_digest,
                "captured_at": captured_at,
                "provider_published_at": item.get("provider_published_at"),
                "raw_fields_json": _json(raw_fields),
                "quality_json": _json(quality),
            })

    if not rows:
        return {"inserted": 0, "identical_existing": 0, "conflicts": [], "candidate_rows": 0}

    fields = (
        "source_id", "trade_date", "ts_code", "name", "close_raw", "pct_change",
        "turnover_rate", "inflow_amount_cny", "outflow_amount_cny", "net_amount_cny",
        "turnover_amount_cny", "method", "detail_level", "price_basis", "trade_date_basis",
        "source_url", "source_page_number", "source_rank", "source_page_sha256",
        "raw_row_sha256", "captured_at", "provider_published_at", "raw_fields_json", "quality_json",
    )
    conn = get_conn()
    inserted = identical = 0
    conflicts = []
    accepted_bucket_rows = []
    with sqlite_write_scope(conn, operation="append_external_moneyflow_observations",
                            correlation_id=f"{SOURCE_ID}:{rows[0]['ts_code']}:{rows[0]['captured_at']}"):
        conn.execute("BEGIN IMMEDIATE")
        try:
            for row in rows:
                key = (row["source_id"], row["trade_date"], row["ts_code"])
                prior = conn.execute(
                    "SELECT raw_row_sha256,name,net_amount_cny,method,source_url,provider_published_at,raw_fields_json "
                    "FROM external_moneyflow_observation "
                    "WHERE source_id=? AND trade_date=? AND ts_code=?", key,
                ).fetchone()
                if prior and str(prior[0]) != row["raw_row_sha256"]:
                    same_main_observation = (
                        str(prior[1] or "") == str(row["name"] or "")
                        and prior[2] is not None
                        and math.isclose(float(prior[2]), float(row["net_amount_cny"]), rel_tol=0.0, abs_tol=0.01)
                        and str(prior[3] or "") == str(row["method"] or "")
                        and str(prior[4] or "") == str(row["source_url"] or "")
                        and str(prior[5] or "") == str(row["provider_published_at"] or "")
                    )
                    if same_main_observation:
                        # Order-size buckets have a separate multi-version table.
                        # A bucket-only revision is archived there and is not a
                        # conflict in the main-net observation contract.
                        identical += 1
                        accepted_bucket_rows.append(json.loads(row["raw_fields_json"]).get("adapter_record", {}))
                    else:
                        conflict = {
                            "source_id": key[0], "trade_date": key[1], "ts_code": key[2],
                            "existing_sha256": str(prior[0]),
                            "incoming_sha256": row["raw_row_sha256"],
                        }
                        conflicts.append(conflict)
                        conn.execute(
                            """INSERT OR IGNORE INTO external_moneyflow_conflict_observation
                               (source_id,trade_date,ts_code,existing_raw_row_sha256,
                                incoming_raw_row_sha256,conflict_reason,incoming_json,recorded_at)
                               VALUES(?,?,?,?,?,?,?,?)""",
                            (key[0], key[1], key[2], str(prior[0]), row["raw_row_sha256"],
                             "same_source_same_code_day_different_main_observation", row["raw_fields_json"],
                             datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(timespec="seconds")),
                        )
                elif prior:
                    identical += 1
                    accepted_bucket_rows.append(json.loads(row["raw_fields_json"]).get("adapter_record", {}))
                else:
                    conn.execute(
                        f"INSERT INTO external_moneyflow_observation({','.join(fields)}) "
                        f"VALUES({','.join('?' for _ in fields)})",
                        tuple(row[field] for field in fields),
                    )
                    inserted += 1
                    accepted_bucket_rows.append(json.loads(row["raw_fields_json"]).get("adapter_record", {}))
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
    # A conflicting main-flow revision is quarantined above. Do not let its
    # bucket values leak into the separate order-size view as if they matched
    # the preserved main-flow observation.
    order_size = append_efinance_order_size_observations(accepted_bucket_rows)
    return {"inserted": inserted, "identical_existing": identical,
            "conflicts": conflicts, "candidate_rows": len(rows), "order_size": order_size}


def append_efinance_order_size_observations(records: list[dict]) -> dict:
    """Append source-reported net buckets to a separate, immutable observation table.

    Different provider versions are retained by raw-row digest. Missing buckets
    are rejected, never synthesized, and no trader identity is inferred.
    """
    from data_store.security_identity_adapter import _normalize_ts_code
    from data_store.stock_universe import is_current_stock_universe_member

    fields = (
        "source_id", "trade_date", "ts_code", "main_net_cny", "super_large_net_cny",
        "large_net_cny", "medium_net_cny", "small_net_cny", "method", "source_url",
        "raw_row_sha256", "captured_at", "provider_published_at", "raw_fields_json", "quality_json",
    )
    rows = []
    rejected = 0
    for item in records or []:
        if not isinstance(item, dict) or str(item.get("source_id") or "") != SOURCE_ID:
            continue
        code = _normalize_ts_code(item.get("ts_code"))
        name = str(item.get("name") or "").strip()
        trade_date = str(item.get("trade_date") or "")[:10]
        raw = item.get("raw_record") if isinstance(item.get("raw_record"), dict) else {}
        url = str(item.get("source_url") or "").strip()
        captured_at = str(item.get("captured_at") or "").strip()
        if (not code or len(trade_date) != 10 or not is_current_stock_universe_member(code, name)
                or not captured_at or not url.startswith("https://")):
            rejected += 1
            continue
        normalized = {}
        for field, key in (
            ("main_net_cny", "net_flow_amount_cny"),
            ("super_large_net_cny", "buy_super_large_net_cny"),
            ("large_net_cny", "buy_large_net_cny"),
            ("medium_net_cny", "buy_medium_net_cny"),
            ("small_net_cny", "buy_small_net_cny"),
        ):
            try:
                value = float(item.get(key))
            except (TypeError, ValueError, OverflowError):
                value = math.nan
            if not math.isfinite(value):
                break
            normalized[field] = value
        if len(normalized) != 5:
            rejected += 1
            continue

        delta_main = normalized["main_net_cny"] - (
            normalized["super_large_net_cny"] + normalized["large_net_cny"]
        )
        delta_small = normalized["main_net_cny"] + normalized["medium_net_cny"] + normalized["small_net_cny"]
        quality = {
            "status": "accepted_provider_order_size_proxy" if abs(delta_main) <= 2.01 else "quarantined_bucket_sum_mismatch",
            "provider_source": SOURCE_ID,
            "canonical_amount_unit": "CNY",
            "bucket_semantics": "provider_reported_order_size_net_flow_not_buyer_identity",
            "investor_identity_observed": False,
            "main_net_reconciliation_delta_cny": delta_main,
            "main_net_reconciliation_tolerance_cny": 2.01,
            "medium_plus_small_reconciliation_delta_cny": delta_small,
            "medium_plus_small_is_diagnostic_only": True,
            "formal_usable_for_prediction": False,
            "raw_row_digest_scope": "adapter_normalized_observation_without_retrieval_metadata",
        }
        rows.append({
            "source_id": SOURCE_ID,
            "trade_date": trade_date,
            "ts_code": code,
            **normalized,
            "method": str(item.get("flow_basis") or item.get("method") or "provider_order_size_net_proxy"),
            "source_url": url,
            "raw_row_sha256": _sha256(_observation_payload(item, raw)),
            "captured_at": captured_at,
            "provider_published_at": item.get("provider_published_at"),
            "raw_fields_json": _json({"provider_raw_record": raw, "adapter_record": item}),
            "quality_json": _json(quality),
        })

    if not rows:
        return {"inserted": 0, "identical_existing": 0, "rejected": rejected, "candidate_rows": 0}
    conn = get_conn()
    inserted = identical = 0
    with sqlite_write_scope(conn, operation="append_external_moneyflow_order_size_observations",
                            correlation_id=f"{SOURCE_ID}:{rows[0]['ts_code']}:{rows[0]['captured_at']}"):
        conn.execute("BEGIN IMMEDIATE")
        try:
            for row in rows:
                cursor = conn.execute(
                    f"INSERT OR IGNORE INTO external_moneyflow_order_size_observation({','.join(fields)}) "
                    f"VALUES({','.join('?' for _ in fields)})",
                    tuple(row[field] for field in fields),
                )
                if cursor.rowcount:
                    inserted += 1
                else:
                    identical += 1
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
    return {"inserted": inserted, "identical_existing": identical,
            "rejected": rejected, "candidate_rows": len(rows)}


def get_eastmoney_order_size_observation(ts_code: str, as_of: str, max_age_days: int = 15) -> dict | None:
    """Return one rights-checked, source-consistent order-size observation."""
    from data_store.security_identity_adapter import _normalize_ts_code
    from data_store.source_rights_gate import SourceRightsBlocked, require_source_rights

    try:
        require_source_rights("eastmoney", "sentiment", "current_review", frequency="snapshot")
    except SourceRightsBlocked:
        return None
    code = _normalize_ts_code(ts_code)
    try:
        anchor = date.fromisoformat(str(as_of)[:10])
        age = int(max_age_days)
    except (TypeError, ValueError, OverflowError):
        return None
    if not code or age < 0 or anchor > datetime.now(ZoneInfo("Asia/Shanghai")).date():
        return None
    cutoff = (anchor - timedelta(days=age)).isoformat()
    try:
        with readonly_conn() as conn:
            if conn is None:
                return None
            cursor = conn.execute(
                """SELECT * FROM external_moneyflow_order_size_observation
                   WHERE source_id=? AND ts_code=? AND trade_date>=? AND trade_date<=?
                   ORDER BY trade_date DESC,captured_at DESC,raw_row_sha256 DESC""",
                (SOURCE_ID, code, cutoff, anchor.isoformat()),
            )
            fetched = cursor.fetchall()
            columns = [item[0] for item in cursor.description]
            latest_trade_date = (
                str(fetched[0]["trade_date"]) if fetched and hasattr(fetched[0], "keys")
                else str(fetched[0][columns.index("trade_date")]) if fetched else ""
            )
            net_row = conn.execute(
                """SELECT * FROM external_moneyflow_observation
                   WHERE source_id=? AND ts_code=? AND trade_date=?""",
                (SOURCE_ID, code, latest_trade_date),
            ).fetchone() if latest_trade_date else None
            main_columns = [item[0] for item in conn.execute(
                "SELECT * FROM external_moneyflow_observation LIMIT 0"
            ).description] if latest_trade_date else []
            tables = {row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )}
            has_conflict_table = "external_moneyflow_conflict_observation" in tables
            conflict_count = conn.execute(
                """SELECT COUNT(*) FROM external_moneyflow_conflict_observation
                   WHERE source_id=? AND ts_code=? AND trade_date=?""",
                (SOURCE_ID, code, latest_trade_date),
            ).fetchone()[0] if has_conflict_table and latest_trade_date else 0
    except Exception:
        return None
    if not fetched or net_row is None or conflict_count:
        return None
    net_payload = dict(net_row) if hasattr(net_row, "keys") else dict(zip(main_columns, net_row))
    net_validation = validate_eastmoney_main_flow_row(net_payload)
    if not net_validation["usable"]:
        return None
    payloads = [dict(row) if hasattr(row, "keys") else dict(zip(columns, row)) for row in fetched]
    latest_date = str(payloads[0].get("trade_date") or "")
    latest_day_rows = [row for row in payloads if str(row.get("trade_date") or "") == latest_date]
    version_result = evaluate_eastmoney_order_size_versions(
        latest_day_rows, expected_main_net_cny=net_validation["net_amount_cny"],
    )
    if not version_result["latest_usable"] or not isinstance(version_result.get("latest_row"), dict):
        return None
    payload = dict(version_result["latest_row"])
    for key in ("main_net_cny", "super_large_net_cny", "large_net_cny", "medium_net_cny", "small_net_cny"):
        payload[key] = float(payload[key])
    return {
        **payload,
        "data_source": SOURCE_ID,
        "data_as_of": payload["trade_date"],
        "data_status": "available",
        "amount_unit": "CNY",
        "measure_semantics": "provider_order_size_net_flow_proxy_not_investor_identity",
        "investor_identity_observed": False,
        "formal_usable_for_prediction": False,
        "reason_codes": ["provider_order_size_proxy", "not_investor_identity", "formal_prediction_excluded"],
    }


def get_eastmoney_current_review_window(ts_code: str, as_of: str, days: int = 5) -> dict | None:
    """Read a complete, single-source Eastmoney proxy window for the live page.

    These observations stay separate from ``market_flow_daily`` and are marked
    display-only. They have no provider publication timestamp and provide no
    order-size buckets or investor identity, so they must not enter backtests,
    training, or the model score.
    """
    from data_store.official_calendar import calendar_rows
    from data_store.security_identity_adapter import _normalize_ts_code
    from data_store.source_rights_gate import SourceRightsBlocked, require_source_rights

    try:
        require_source_rights("eastmoney", "sentiment", "current_review", frequency="snapshot")
    except SourceRightsBlocked as exc:
        return {
            "data_status": "unavailable",
            "value": None,
            "source": SOURCE_ID,
            "data_as_of": str(as_of or "")[:10] or None,
            "evidence_ids": [],
            "formal_usable_for_prediction": False,
            "reason_codes": [exc.reason_code],
            "days": days,
            "daily_records": [],
        }
    code = _normalize_ts_code(ts_code)
    try:
        anchor = date.fromisoformat(str(as_of)[:10])
        window_size = int(days)
    except (TypeError, ValueError, OverflowError):
        return None
    now = datetime.now(ZoneInfo("Asia/Shanghai"))
    if not code or window_size != 5 or anchor > now.date():
        return None

    cutoff = (anchor - timedelta(days=15)).isoformat()
    try:
        with readonly_conn() as conn:
            if conn is None:
                return None
            fetched = conn.execute(
                """SELECT trade_date, source_id, name, net_amount_cny, method,
                          detail_level, trade_date_basis, source_url,
                          source_page_sha256, raw_row_sha256, captured_at,
                          provider_published_at, raw_fields_json, quality_json
                   FROM external_moneyflow_observation
                   WHERE ts_code=? AND source_id=? AND trade_date>=? AND trade_date<=?
                   ORDER BY trade_date DESC LIMIT ?""",
                (code, SOURCE_ID, cutoff, anchor.isoformat(), window_size),
            ).fetchall()
    except Exception:
        return None
    if len(fetched) != window_size:
        return None

    records = [dict(row) for row in reversed(fetched)]
    trade_dates = [str(row.get("trade_date") or "") for row in records]
    schedule, _ = calendar_rows(trade_dates[0], trade_dates[-1])
    expected = [f"{day[:4]}-{day[4:6]}-{day[6:]}" for day, opened in schedule if opened]
    if trade_dates != expected or trade_dates[-1] != anchor.isoformat():
        return None

    basis_values = set()
    amounts = []
    evidence_ids = []
    detail_rows = []
    for row in records:
        try:
            amount = float(row["net_amount_cny"])
            captured = datetime.fromisoformat(str(row["captured_at"]).replace("Z", "+00:00"))
            quality = json.loads(row["quality_json"] or "{}")
            raw_fields = json.loads(row["raw_fields_json"] or "{}")
        except (TypeError, ValueError, KeyError, json.JSONDecodeError):
            return None
        if captured.tzinfo is None:
            captured = captured.replace(tzinfo=ZoneInfo("Asia/Shanghai"))
        if (not math.isfinite(amount) or captured > now
                or row.get("trade_date_basis") != "provider_reported_trade_date"
                or not str(row.get("source_url") or "").startswith("https://")
                or not all(re.fullmatch(r"[0-9a-f]{64}", str(row.get(key) or ""))
                           for key in ("source_page_sha256", "raw_row_sha256"))
                or quality.get("status") != "accepted_for_source_archive_only"
                or quality.get("not_consumed_by_market_flow_daily") is not True
                or quality.get("upstream_http_body_captured") is not False
                or quality.get("canonical_amount_unit") != "CNY"):
            return None
        raw = raw_fields.get("provider_raw_record")
        adapter_record = raw_fields.get("adapter_record")
        if not isinstance(raw, dict) or not isinstance(adapter_record, dict):
            return None
        if _sha256(_observation_payload(adapter_record, raw)) != row["raw_row_sha256"]:
            return None
        method = str(row.get("method") or "").strip()
        detail_level = str(row.get("detail_level") or "").strip()
        if not method or not detail_level:
            return None
        basis_values.add((method, detail_level))
        amounts.append(amount)
        evidence_ids.append(str(row["raw_row_sha256"]))
        detail_rows.append({
            "trade_date": row["trade_date"],
            "net_amount": amount,
            "method": method,
            "source": SOURCE_ID,
            "source_id": SOURCE_ID,
            "detail_level": detail_level,
            "amount_unit": "CNY",
            "raw_row_sha256": row["raw_row_sha256"],
            "source_url": row["source_url"],
            "captured_at": row["captured_at"],
            "provider_published_at": row["provider_published_at"],
        })
    if len(basis_values) != 1:
        return {
            "data_status": "partial",
            "value": None,
            "source": SOURCE_ID,
            "data_as_of": trade_dates[-1],
            "evidence_ids": sorted(evidence_ids),
            "formal_usable_for_prediction": False,
            "reason_codes": ["moneyflow_method_changed_aggregate_suppressed"],
            "amount_unit": "CNY",
            "method": None,
            "method_variants": sorted({f"{method} / {detail}" for method, detail in basis_values}),
            "days": window_size,
            "daily_records": detail_rows,
        }

    method, detail_level = next(iter(basis_values))
    return {
        "data_status": "ready",
        "value": math.fsum(amounts),
        "source": SOURCE_ID,
        "data_as_of": trade_dates[-1],
        "evidence_ids": sorted(evidence_ids),
        "formal_usable_for_prediction": False,
        "reason_codes": [
            "auxiliary_source_only_not_used_for_score",
            "order_net_proxy_not_investor_identity",
            "provider_published_at_unavailable",
        ],
        "amount_unit": "CNY",
        "method": method,
        "detail_level": detail_level,
        "days": window_size,
        "daily_records": detail_rows,
    }
