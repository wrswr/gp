#!/usr/bin/env python3
"""Acquire and persist a same-source, point-in-time industry PE cohort.

Tencent provides the raw TTM PE observation; the PingAn dated industry map
defines cohort membership. Loss-making/non-positive PE observations are kept
but excluded from the percentile denominator. Conflicting local snapshots are
never silently overwritten.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
import hashlib
import json
import math
from pathlib import Path
import re
import sys
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from analysis.fundamental_data_collector import FundamentalDataCollector
from data_store.connection import get_conn, sqlite_write_scope
from data_store.source_rights_gate import SourceRightsBlocked, check_source_rights


SOURCE_ID = "tencent"
SOURCE_ROW = "tencent"
PERIOD = "industry_peer_pe_snapshot_v1"
INDEPENDENT_PERIOD = "industry_peer_pe_snapshot_v2"
FORMULA_VERSION = "same_day_positive_ttm_pe_midrank-v1"
INDEPENDENT_FORMULA_VERSION = "same_day_positive_ttm_pe_midrank-v2"
MAINBOARD_PREFIXES = {"000", "001", "002", "003", "600", "601", "603", "605"}
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _eligible_mainboard(code: str, name: str) -> bool:
    if code[:3] not in MAINBOARD_PREFIXES:
        return False
    return not str(name or "").strip().upper().lstrip("*").startswith("ST")


def _fetch(code: str) -> dict:
    indicators = FundamentalDataCollector(code, minimal_api_mode=True)._get_financial_indicators_tencent() or {}
    return {
        "code": code,
        "pe_ttm": indicators.get("pe_ttm"),
        "pe_basis": indicators.get("pe_basis"),
        "data_as_of": indicators.get("pe_data_as_of") or indicators.get("data_as_of"),
        "source_url": indicators.get("pe_source_url"),
        "source_payload_sha256": indicators.get("pe_source_payload_sha256"),
        "source_contract_version": indicators.get("pe_contract_version"),
        "source_id": indicators.get("pe_data_source"),
    }


def _mapping_from_pingan_file(trade_date: str, path: Path) -> tuple[dict, dict, list[dict]]:
    """Build one target-industry cohort from a dated PingAn map plus an independent
    same-day identity adapter. Classification and capital-flow collection are
    separate datasets; a missing flow batch must not invalidate a complete map.
    """
    from data_store.security_identity_adapter import WebQuoteSecurityIdentityAdapter
    from data_store.stock_universe import is_current_stock_universe_member
    from scripts.import_pingan_industry_mapping import _parse_file

    if not path.is_file():
        raise RuntimeError("pingan_industry_file_missing")
    snapshot_date, source_version, file_map = _parse_file(path)
    if snapshot_date != trade_date:
        raise RuntimeError("pingan_industry_file_date_mismatch")
    rights = check_source_rights(
        "pingan_terminal", "sector_classification", "current_review", frequency="1d",
    )
    if not rights.allowed:
        raise SourceRightsBlocked(rights)

    target_industries = file_map.get("600460", set())
    if len(target_industries) != 1:
        raise RuntimeError("target_same_day_pingan_industry_missing_or_ambiguous")
    industry = next(iter(target_industries))
    mapped_codes = sorted(code for code, names in file_map.items() if industry in names)
    if any(len(file_map.get(code, set())) != 1 for code in mapped_codes):
        raise RuntimeError("same_day_pingan_industry_member_ambiguous")

    requested = [f"{code}.{'SH' if code.startswith('6') else 'SZ'}" for code in mapped_codes]
    identity_batch = None
    for provider in ("tencent", "sina"):
        candidate = WebQuoteSecurityIdentityAdapter(provider).acquire(
            "security_identity",
            {"ts_codes": requested, "trade_date": trade_date, "timeout_seconds": 10},
        )
        returned = candidate.records if isinstance(candidate.records, list) else []
        returned_codes = {str(row.get("ts_code") or "").upper() for row in returned}
        if (
            candidate.status == "ready"
            and candidate.metadata.get("identity_as_of") == trade_date.replace("-", "")
            and returned_codes == set(requested)
            and len(returned) == len(requested)
            and all(row.get("source_id") == provider and row.get("dataset") == "security_identity"
                    for row in returned)
            and SHA256_RE.fullmatch(str(candidate.metadata.get("response_sha256") or ""))
        ):
            identity_batch = candidate
            break
    if identity_batch is None:
        raise RuntimeError("same_day_peer_security_identity_adapter_unavailable_or_incomplete")

    identity_by_code = {str(row["ts_code"]).split(".")[0]: row for row in identity_batch.records}
    members = []
    for code in mapped_codes:
        row = identity_by_code.get(code)
        name = str((row or {}).get("name") or "").strip()
        if not row or not name:
            raise RuntimeError(f"same_day_peer_security_identity_missing:{code}")
        if str(row.get("identity_as_of") or "") != trade_date.replace("-", ""):
            raise RuntimeError(f"same_day_peer_security_identity_date_invalid:{code}")
        if not is_current_stock_universe_member(code, name):
            continue
        if row.get("is_st") != "0":
            continue
        members.append({"code": code, "name": name, "industry": industry})
    if not members or not any(row["code"] == "600460" for row in members):
        raise RuntimeError("target_not_in_verified_same_day_mainboard_industry_cohort")

    raw = path.read_bytes()
    map_hash = hashlib.sha256(raw).hexdigest()
    if not SHA256_RE.fullmatch(map_hash):
        raise RuntimeError("pingan_industry_mapping_source_hash_invalid")
    mapping_snapshot = {
        "source_file_sha256": map_hash,
        "source_file": str(path.resolve()),
        "source_version": source_version,
        "identity_method": "dated_quote_identity_adapter",
        "identity_source_id": identity_batch.source_id,
        "identity_as_of": trade_date.replace("-", ""),
        "identity_response_sha256": identity_batch.metadata["response_sha256"],
        "identity_member_count": len(identity_batch.records),
        "mapped_member_count": len(mapped_codes),
    }
    return {"industry": industry, "mapping": {code: industry for code in mapped_codes}}, mapping_snapshot, members


def build(trade_date: str, *, pingan_industry_file: Path | None = None) -> dict:
    conn = get_conn()
    try:
        cutoff = date.fromisoformat(trade_date)
    except ValueError as exc:
        raise RuntimeError("trade_date_must_be_YYYY_MM_DD") from exc

    rights = check_source_rights(
        SOURCE_ID, "fundamental", "current_review", frequency="snapshot",
    )
    if not rights.allowed:
        raise SourceRightsBlocked(rights)

    if pingan_industry_file is not None:
        mapping_snapshot, mapping_meta, members = _mapping_from_pingan_file(trade_date, pingan_industry_file)
        mapping = mapping_snapshot["mapping"]
        industry = mapping_snapshot["industry"]
        contract_period = INDEPENDENT_PERIOD
        formula_version = INDEPENDENT_FORMULA_VERSION
    else:
        mapping_snapshot = conn.execute(
            """SELECT source_file_sha256,source_file,source_version,MAX(imported_at) imported_at
                 FROM pingan_industry_mapping_snapshot
                WHERE snapshot_date=? AND source='pingan_terminal'
                GROUP BY source_file_sha256,source_file,source_version
                ORDER BY imported_at DESC,source_file_sha256 DESC LIMIT 1""",
            (trade_date,),
        ).fetchone()
        if not mapping_snapshot:
            raise RuntimeError("same_day_pingan_industry_mapping_missing")
        mapping_rows = conn.execute(
            """SELECT code,industry,row_sha256 FROM pingan_industry_mapping_snapshot
                WHERE snapshot_date=? AND source='pingan_terminal' AND source_file_sha256=?
                ORDER BY code""",
            (trade_date, mapping_snapshot["source_file_sha256"]),
        ).fetchall()
        mapping = {}
        for row in mapping_rows:
            code = str(row["code"] or "").zfill(6)
            industry = str(row["industry"] or "").strip()
            if code and industry:
                mapping[code] = industry

        flow_names = {
            str(row["ts_code"] or "").split(".")[0].zfill(6): str(row["name"] or "").strip()
            for row in conn.execute(
                """SELECT ts_code,name FROM market_flow_daily
                    WHERE trade_date=? AND source='pingan_terminal'""",
                (trade_date,),
            ).fetchall()
        }
        members = [
            {"code": code, "name": flow_names.get(code, ""), "industry": sector}
            for code, sector in sorted(mapping.items())
            if sector == mapping.get("600460")
            and _eligible_mainboard(code, flow_names.get(code, ""))
        ]
        if not members or not any(member["code"] == "600460" for member in members):
            raise RuntimeError("target_not_in_verified_same_day_mainboard_industry_cohort")
        if any(not member["name"] for member in members):
            raise RuntimeError("same_day_pingan_identity_name_missing_for_industry_member")
        mapping_meta = dict(mapping_snapshot)
        industry = mapping.get("600460")
        contract_period = PERIOD
        formula_version = FORMULA_VERSION

    # The industry mapping is a dated six-stock cohort in this snapshot; cap
    # concurrency to keep adapter requests and provider load predictable.
    with ThreadPoolExecutor(max_workers=3) as pool:
        observations = list(pool.map(_fetch, [member["code"] for member in members]))
    member_by_code = {member["code"]: member for member in members}

    for observation in observations:
        observed_at = str(observation.get("data_as_of") or "")
        if (
            observation.get("source_id") != SOURCE_ID
            or observation.get("pe_basis") != "ttm"
            or not observed_at.startswith(trade_date)
            or observation.get("source_contract_version") != "tencent_gtimg_qt_fields_v1"
            or not str(observation.get("source_url") or "").startswith("http://qt.gtimg.cn/q=")
            or not SHA256_RE.fullmatch(str(observation.get("source_payload_sha256") or ""))
        ):
            raise RuntimeError(f"same_day_tencent_ttm_pe_contract_invalid:{observation['code']}")
        value = observation.get("pe_ttm")
        if value is None or not math.isfinite(float(value)):
            raise RuntimeError(f"same_day_tencent_ttm_pe_missing:{observation['code']}")
        observation["pe_ttm"] = round(float(value), 2)
        observation.update(member_by_code[observation["code"]])
        observation["trade_date"] = trade_date

    positive = [row for row in observations if row["pe_ttm"] > 0]
    if len(positive) < 5:
        raise RuntimeError(f"positive_ttm_pe_peer_coverage_below_5:{len(positive)}")

    for row in observations:
        if row["pe_ttm"] <= 0:
            row["eligibility_status"] = "excluded_nonpositive_pe"
            row["exclusion_reason"] = "loss_making_or_nonpositive_ttm_pe"
            row["pe_industry_percentile"] = None
            continue
        below = sum(peer["pe_ttm"] < row["pe_ttm"] for peer in positive)
        equal = sum(peer["pe_ttm"] == row["pe_ttm"] for peer in positive)
        row["eligibility_status"] = "eligible"
        row["exclusion_reason"] = None
        row["pe_industry_percentile"] = round((below + 0.5 * equal) / len(positive) * 100.0, 4)

    mapping_hash = str(mapping_meta["source_file_sha256"] or "").lower()
    if not SHA256_RE.fullmatch(mapping_hash):
        raise RuntimeError("pingan_industry_mapping_source_hash_invalid")
    member_manifest = [
        {
            "code": row["code"], "name": row["name"], "industry": row["industry"],
            "pe_ttm": row["pe_ttm"], "pe_basis": row["pe_basis"],
            "source_data_as_of": row["data_as_of"],
            "source_payload_sha256": row["source_payload_sha256"],
        }
        for row in sorted(observations, key=lambda item: item["code"])
    ]
    manifest_payload = member_manifest
    if contract_period == INDEPENDENT_PERIOD:
        manifest_payload = {
            "period": contract_period,
            "formula_version": formula_version,
            "mapping_source_file_sha256": mapping_hash,
            "mapping_source_version": mapping_meta.get("source_version"),
            "identity_method": mapping_meta.get("identity_method"),
            "identity_source_id": mapping_meta.get("identity_source_id"),
            "identity_as_of": mapping_meta.get("identity_as_of"),
            "identity_response_sha256": mapping_meta.get("identity_response_sha256"),
            "members": member_manifest,
        }
    cohort_manifest = _digest(json.dumps(manifest_payload, ensure_ascii=False, sort_keys=True))
    received_at = datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(timespec="seconds")
    for row in observations:
        row["period"] = contract_period
        row["items"] = {
            "name": row["name"],
            "pe_ttm": row["pe_ttm"],
            "pe_basis": "ttm",
            "pe_industry_percentile": row["pe_industry_percentile"],
            "peer_count_total": len(observations),
            "peer_count_eligible_positive_pe": len(positive),
            "peer_count_excluded_nonpositive_pe": len(observations) - len(positive),
            "eligibility_status": row["eligibility_status"],
            "exclusion_reason": row["exclusion_reason"],
            "percentile_method": "(count_less + 0.5*count_equal)/positive_peer_count*100",
            "formula_version": formula_version,
            "industry": row["industry"],
            "industry_mapping_snapshot_date": trade_date,
            "industry_mapping_source_id": "pingan_terminal",
            "industry_mapping_source_file_sha256": mapping_hash,
            "industry_mapping_source_file": mapping_meta.get("source_file"),
            "industry_mapping_source_version": mapping_meta.get("source_version"),
            **({
                "industry_identity_method": mapping_meta["identity_method"],
                "industry_identity_source_id": mapping_meta["identity_source_id"],
                "industry_identity_as_of": mapping_meta["identity_as_of"],
                "industry_identity_response_sha256": mapping_meta["identity_response_sha256"],
                "industry_identity_member_count": mapping_meta["identity_member_count"],
                "industry_mapped_member_count": mapping_meta["mapped_member_count"],
            } if contract_period == INDEPENDENT_PERIOD else {}),
            "cohort_manifest_sha256": cohort_manifest,
            "source_id": SOURCE_ID,
            "source_data_as_of": row["data_as_of"],
            "source_url": row["source_url"],
            "source_payload_sha256": row["source_payload_sha256"],
            "source_contract_version": row["source_contract_version"],
            "received_at": received_at,
        }

    return {
        "trade_date": trade_date,
        "industry": industry,
        "period": contract_period,
        "formula_version": formula_version,
        "mapping_source_file_sha256": mapping_hash,
        "mapping_source_file": mapping_meta["source_file"],
        "mapping_source_version": mapping_meta["source_version"],
        "cohort_manifest_sha256": cohort_manifest,
        "positive_pe_count": len(positive),
        "members": observations,
    }


def _action(conn, row: dict) -> str:
    existing = conn.execute(
        """SELECT source,period,items_json FROM financial_statement
            WHERE code=? AND statement_type='key_indicators' AND report_date=?""",
        (row["code"], row["trade_date"]),
    ).fetchone()
    if existing is None:
        return "insert"
    try:
        items = json.loads(existing["items_json"] or "{}")
    except (TypeError, ValueError):
        raise RuntimeError(f"existing_key_indicator_json_invalid:{row['code']}")
    if (
        str(existing["source"] or "") == SOURCE_ROW
        and str(existing["period"] or "") == str(row.get("period") or PERIOD)
        and items.get("cohort_manifest_sha256") == row["items"]["cohort_manifest_sha256"]
        and items.get("source_payload_sha256") == row["items"]["source_payload_sha256"]
        and items.get("pe_ttm") == row["items"]["pe_ttm"]
    ):
        return "unchanged"
    raise RuntimeError(f"existing_peer_pe_snapshot_conflict:{row['code']}:{row['trade_date']}")


def persist(result: dict) -> dict:
    conn = get_conn()
    actions = [(row, _action(conn, row)) for row in result["members"]]
    inserts = [(row, action) for row, action in actions if action == "insert"]
    if not inserts:
        return {"status": "already_present_same_cohort", "inserted": 0,
                "unchanged": len(result["members"])}
    now = datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(timespec="seconds")
    conn.execute("BEGIN IMMEDIATE")
    try:
        with sqlite_write_scope(
            conn, operation="verified_industry_pe_cohort_backfill",
            correlation_id=result["cohort_manifest_sha256"][:16],
        ):
            for row, _ in inserts:
                conn.execute(
                    """INSERT INTO financial_statement(
                           code,ts_code,statement_type,report_date,period,
                           source,currency,items_json,created_at
                       ) VALUES(?,?,?,?,?,?,?,?,?)""",
                    (
                        row["code"], f"{row['code']}.{'SH' if row['code'].startswith('6') else 'SZ'}",
                        "key_indicators", row["trade_date"], row.get("period") or result.get("period") or PERIOD, SOURCE_ROW, None,
                        json.dumps(row["items"], ensure_ascii=False, sort_keys=True), now,
                    ),
                )
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return {"status": "inserted_same_source_cohort", "inserted": len(inserts),
            "unchanged": len(result["members"]) - len(inserts)}


def main() -> int:
    parser = argparse.ArgumentParser(description="抓取并留痕同日同源行业 TTM PE 排名快照")
    parser.add_argument("--trade-date", required=True, help="YYYY-MM-DD；须有同日行业分类快照")
    parser.add_argument("--pingan-industry-file", type=Path,
                        help="用本机带 ConfigVer 日期的平安行业文件建立目标行业快照；成员身份由同日行情身份适配器独立核验")
    parser.add_argument("--dry-run", action="store_true", help="只抓取核验，不写库")
    args = parser.parse_args()
    try:
        result = build(args.trade_date, pingan_industry_file=args.pingan_industry_file)
        if args.dry_run:
            check_conn = get_conn()
            try:
                actions = [_action(check_conn, row) for row in result["members"]]
            finally:
                check_conn.close()
            persistence = {"status": "dry_run", "insert": actions.count("insert"),
                           "unchanged": actions.count("unchanged")}
        else:
            persistence = persist(result)
        print(json.dumps({
            "status": persistence["status"],
            "trade_date": result["trade_date"],
            "industry": result["industry"],
            "mapping_sha256": result["mapping_source_file_sha256"],
            "cohort_manifest_sha256": result["cohort_manifest_sha256"],
            "positive_pe_count": result["positive_pe_count"],
            "persistence": persistence,
            "members": [{k: row.get(k) for k in (
                "code", "name", "pe_ttm", "data_as_of", "eligibility_status",
                "exclusion_reason", "pe_industry_percentile",
            )} for row in result["members"]],
        }, ensure_ascii=False, sort_keys=True))
        return 0
    except (RuntimeError, SourceRightsBlocked) as exc:
        print(json.dumps({"status": "blocked_or_invalid", "reason": str(exc)}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
