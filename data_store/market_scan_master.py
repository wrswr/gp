"""Independent dated security master for EOD screening, never inferred from quotes."""
from datetime import datetime
import hashlib
import os
from zoneinfo import ZoneInfo

import requests

from data_store.eod_snapshot import sha256_json
from data_store.stock_universe import is_sh_sz_mainboard_code, is_st_security_name
from data_store.security_identity_adapter import _normalize_ts_code, _usable_name

SH = ZoneInfo("Asia/Shanghai")


def _query(api, params, fields, cap):
    from data_store.reserve_daily_sources import _reserve_tushare_token, _budget
    from data_store.source_rights_gate import require_source_rights

    require_source_rights("tushare_pro", "security_identity", "current_review", frequency="snapshot")
    from data_store.ohlcv_fetch import _tushare_cooldown_observation
    if _tushare_cooldown_observation(api):
        raise ValueError(api + "_rate_limited")
    token = _reserve_tushare_token()
    if not token or not _budget("tushare_identity", int(os.getenv("EOD_TOKEN_DAILY_LIMIT", "20"))):
        raise ValueError("identity_unconfigured_or_rate_limited")
    response = requests.post("https://api.tushare.pro", json={
        "api_name": api, "token": token, "params": params, "fields": fields,
    }, timeout=(3, 12))
    response.raise_for_status()
    payload = response.json()
    received = datetime.now(SH)
    if str(payload.get("code")) != "0":
        from data_store.ohlcv_fetch import _record_tushare_rate_limit
        if _record_tushare_rate_limit(api, payload.get("msg")):
            raise ValueError(api + "_rate_limited")
        raise ValueError(api + "_provider_rejected")
    data = payload.get("data") or {}
    items = data.get("items")
    if (data.get("fields") != fields.split(",") or not isinstance(items, list)
            or data.get("has_more") or len(items) >= cap):
        raise ValueError(api + "_incomplete_response")
    evidence = dict(endpoint=api, params=params, count=len(items), received_at=received.isoformat(),
                    sha256=hashlib.sha256(response.content).hexdigest())
    return [dict(zip(data["fields"], row, strict=True)) for row in items], evidence


def fetch_traded_roster(day, quoted_codes):
    # stock_basic is current-only. A later name must never certify a historical day.
    now = datetime.now(SH)
    if now.strftime("%Y%m%d") != day or now.strftime("%H%M") < "1505":
        raise ValueError("current_master_outside_target_session")
    # One combined request: the personal endpoint may permit only one per hour.
    rows, receipt = _query("stock_basic", {"exchange": "", "list_status": "L"},
                           "ts_code,name,exchange,list_status,list_date", 6000)
    evidence, master = [receipt], {}
    for row in rows:
        raw = row["ts_code"]
        if not is_sh_sz_mainboard_code(raw):
            continue
        code = _normalize_ts_code(raw)
        name = str(row["name"] or "").strip()
        listed = datetime.strptime(row["list_date"], "%Y%m%d").strftime("%Y%m%d")
        exchange = "SSE" if raw.endswith(".SH") else "SZSE"
        if (not code or code in master or not _usable_name(name) or listed > day
                or row["exchange"] != exchange or row["list_status"] != "L"):
            raise ValueError("master_invalid_identity")
        master[code] = name
    if {c[-2:] for c in master} != {"SH", "SZ"}:
        raise ValueError("missing_exchange")
    expected = {c for c, name in master.items() if not is_st_security_name(name)}
    # Missing quotes only select which status rows to query. They never prove suspension.
    gaps = sorted(expected - quoted_codes)
    suspended = set()
    if gaps and len(gaps) <= 100:
        from data_store.turnover_history_adapter import fetch_baostock_turnover_history_batch
        date_iso = now.date().isoformat()
        results = fetch_baostock_turnover_history_batch(
            [c[:6] for c in gaps], date_iso, date_iso)["per_stock"]
        for code in gaps:
            item = results.get(code[:6], {})
            if (item.get("status") == "empty" and item.get("skipped_suspended") == 1
                    and not item.get("skipped_invalid") and item.get("received_at")):
                suspended.add(code)
                evidence.append(dict(ts_code=code, trade_date=day, status="suspended",
                                     source=item["source"], contract=item["contract_version"],
                                     received_at=item["received_at"]))
    if datetime.now(SH).strftime("%Y%m%d") != day:
        raise ValueError("master_crossed_day")
    roster = [dict(ts_code=code, name=name, status="verified_non_st", identity_as_of=day)
              for code, name in sorted(master.items())
              if code not in suspended and not is_st_security_name(name)]
    if not roster:
        raise ValueError("empty_traded_roster")
    return dict(status="ready", complete=True, trade_date=day, source="tushare_pro",
                target_universe="shenzhen_shanghai_mainboard_non_st",
                source_version="stock_basic+baostock-tradestatus-v1", evidence_kind="independent_security_master",
                evidence=evidence, evidence_sha256=sha256_json(evidence),
                identity_snapshot_id=sha256_json([day, master, sorted(suspended)]),
                received_at=datetime.now(SH).isoformat(), expected_roster=roster, roster_sha256=sha256_json(roster))
