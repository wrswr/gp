"""Date-certified security identity lookup through the shared dataset adapter.

Web quote adapters may certify identity only when the provider's own quote
payload carries the exact requested trade date. A current name is never used
to infer a different historical session.
"""
from __future__ import annotations

import hashlib
from datetime import datetime
import os
import re
import threading
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd
import requests

from data_store.data_acquisition_adapter import AcquisitionBatch
from data_store.stock_universe import is_sh_sz_mainboard_code, is_st_security_name

EASTMONEY_IDENTITY_URL = "https://push2.eastmoney.com/api/qt/ulist.np/get"
SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")
_EFINANCE_IDENTITY_LOCK = threading.Lock()
_EFINANCE_IDENTITY_CACHE: dict[str, Any] = {"day": None, "records": None, "sha256": None}
_TUSHARE_ST_LOCK = threading.Lock()
_TUSHARE_ST_CACHE: dict[str, Any] = {}
_WEBQUOTE_IDENTITY_LOCK = threading.Lock()
_WEBQUOTE_IDENTITY_CACHE: dict[tuple[str, str], dict[str, Any]] = {}


def _normalize_ts_code(value: Any) -> str:
    text = str(value or "").strip().upper()
    digits, dot, suffix = text.partition(".")
    if not re.fullmatch(r"[0-9]{6}", digits):
        return ""
    exchange = "SH" if digits.startswith("6") else "SZ"
    if dot and suffix != exchange:
        return ""
    code = f"{digits}.{exchange}"
    return code if is_sh_sz_mainboard_code(code) else ""


def _target_day(value: Any) -> str:
    text = str(value or "").strip().replace("-", "")[:8]
    return text if len(text) == 8 and text.isdigit() else ""


def _identity_received_at() -> str:
    """Return the actual adapter response receipt time, never an inferred as-of."""
    return datetime.now(SHANGHAI_TZ).isoformat(timespec="seconds")


class EastmoneySecurityIdentityAdapter:
    """Fetch current security names for same-day ST filtering.

    Small requests use Eastmoney's quote identity endpoint. Large requests or
    a failed endpoint use efinance's single full-market quote snapshot, keeping
    scheduled servers independent of local broker terminals.
    """

    source_id = "eastmoney"
    datasets = frozenset({"security_identity"})

    def acquire(self, dataset: str, request: dict[str, Any]) -> AcquisitionBatch:
        if dataset not in self.datasets:
            return AcquisitionBatch(self.source_id, dataset, "unsupported", error="dataset_not_supported")
        requested = request.get("ts_codes") or request.get("codes") or [request.get("code")]
        if isinstance(requested, (str, bytes)):
            requested = [requested]
        normalized = list(dict.fromkeys(code for code in (_normalize_ts_code(x) for x in requested or []) if code))
        include_all = request.get("all_current_mainboard") is True
        if not normalized and not include_all:
            return AcquisitionBatch(self.source_id, dataset, "empty", metadata={"requested_codes": 0})

        today = datetime.now(SHANGHAI_TZ).strftime("%Y%m%d")
        target_day = _target_day(request.get("trade_date") or request.get("as_of")) or today
        if target_day != today:
            return AcquisitionBatch(
                self.source_id, dataset, "unavailable",
                metadata={"identity_as_of": today, "requested_trade_date": target_day,
                          "reason": "current_identity_cannot_certify_historical_name"},
            )

        from data_store.source_rights_gate import check_source_rights
        # EastMoney registers quote identity snapshots under the realtime frequency.
        decision = check_source_rights(
            "eastmoney", "quote", "current_review", frequency="realtime",
            development_use="fetch_and_cache",
        )
        if not decision.allowed:
            return AcquisitionBatch(
                self.source_id, dataset, "blocked_source_rights",
                metadata={"reason_code": decision.reason_code, "requested_codes": len(normalized)},
                error=decision.reason_code,
            )

        # Eastmoney's quote-list transport is faster and avoids oversized
        # secids requests. Cache it for this Shanghai calendar day so the
        # standalone roster builder and the EOD collector share one snapshot.
        if include_all or len(normalized) > 80:
            return _efinance_identity_snapshot(
                normalized, target_day=target_day, identity_as_of=today,
                all_current_mainboard=include_all,
            )

        secids = []
        requested_by_digits: dict[str, str] = {}
        for code in normalized:
            digits, exchange = code.split(".", 1)
            market_id = "1" if exchange == "SH" else "0"
            secids.append(f"{market_id}.{digits}")
            requested_by_digits[digits] = code
        try:
            response = requests.get(
                EASTMONEY_IDENTITY_URL,
                params={"secids": ",".join(secids), "fields": "f12,f13,f14", "fltt": "2"},
                headers={"User-Agent": "Mozilla/5.0"},
                timeout=float(request.get("timeout_seconds") or 8.0),
            )
            response.raise_for_status()
            payload = response.json() if response.content else {}
            response_received_at = _identity_received_at()
            response_sha256 = hashlib.sha256(response.content).hexdigest()
        except Exception as exc:
            direct_error = type(exc).__name__
            fallback = _efinance_identity_snapshot(
                normalized, target_day=target_day, identity_as_of=today,
            )
            fallback.metadata["direct_endpoint_error_type"] = direct_error
            return fallback

        data = payload.get("data") if isinstance(payload, dict) else None
        diff = data.get("diff") if isinstance(data, dict) else None
        if isinstance(diff, dict):
            diff = list(diff.values())
        records = []
        seen = set()
        for row in diff if isinstance(diff, list) else []:
            if not isinstance(row, dict):
                continue
            digits = str(row.get("f12") or "").strip().zfill(6)
            code = requested_by_digits.get(digits)
            name = str(row.get("f14") or "").strip()
            if (not code or code in seen or not _usable_name(name)
                    or str(row.get("f13")) != ("1" if code.endswith(".SH") else "0")):
                continue
            seen.add(code)
            records.append({
                "ts_code": code,
                "name": name,
                "is_st": "1" if is_st_security_name(name) else "0",
                "identity_as_of": today,
                "source_id": self.source_id,
                "source_contract_id": "eastmoney-quote-security-identity-v1",
                "received_at": response_received_at,
                "response_sha256": response_sha256,
                "dataset": dataset,
            })
        if len(records) < len(normalized):
            fallback = _efinance_identity_snapshot(
                normalized, target_day=target_day, identity_as_of=today,
                existing_records=records,
            )
            fallback.metadata["direct_endpoint"] = EASTMONEY_IDENTITY_URL
            return fallback
        return AcquisitionBatch(
            self.source_id, dataset, "ready", records=records,
            metadata={"identity_as_of": today, "requested_codes": len(normalized),
                      "returned_codes": len(records), "endpoint": EASTMONEY_IDENTITY_URL,
                      "received_at": response_received_at, "response_sha256": response_sha256,
                      "source_contract_id": "eastmoney-quote-security-identity-v1"},
        )


def _efinance_identity_snapshot(
    requested: list[str], *, target_day: str, identity_as_of: str,
    all_current_mainboard: bool = False,
    existing_records: list[dict[str, Any]] | None = None,
) -> AcquisitionBatch:
    """Use the server-side Eastmoney quote-list transport for current names.

    Price fields are deliberately discarded: this adapter supplies identity
    and ST evidence only. Requested codes absent from the provider response
    remain unknown rather than being synthesized.
    """
    try:
        with _EFINANCE_IDENTITY_LOCK:
            if (_EFINANCE_IDENTITY_CACHE.get("day") == identity_as_of
                    and isinstance(_EFINANCE_IDENTITY_CACHE.get("records"), list)):
                market_records = _EFINANCE_IDENTITY_CACHE["records"]
                response_sha256 = _EFINANCE_IDENTITY_CACHE.get("sha256")
            else:
                import efinance as ef

                frame = ef.stock.get_realtime_quotes()
                required = {"股票代码", "股票名称", "市场类型"}
                if frame is None or frame.empty or not required.issubset(frame.columns):
                    raise ValueError("efinance_identity_schema_unavailable")
                market_records = []
                for item in frame.to_dict(orient="records"):
                    digits = re.sub(r"\D", "", str(item.get("股票代码") or ""))
                    market_type = str(item.get("市场类型") or "").strip()
                    name = str(item.get("股票名称") or "").strip()
                    if (len(digits) != 6 or market_type not in {"沪A", "深A"}
                            or not is_sh_sz_mainboard_code(digits) or not _usable_name(name)):
                        continue
                    exchange = "SH" if market_type == "沪A" else "SZ"
                    market_records.append({
                        "ts_code": f"{digits}.{exchange}",
                        "name": name,
                        "market_type": market_type,
                    })
                if not market_records:
                    raise ValueError("efinance_identity_empty")
                canonical = "\n".join(
                    f"{row['ts_code']}|{row['name']}|{row['market_type']}"
                    for row in sorted(market_records, key=lambda x: x["ts_code"])
                )
                response_sha256 = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
                response_received_at = _identity_received_at()
                _EFINANCE_IDENTITY_CACHE.update({
                    "day": identity_as_of,
                    "records": market_records,
                    "sha256": response_sha256,
                    "received_at": response_received_at,
                })
            response_received_at = _EFINANCE_IDENTITY_CACHE.get("received_at")
    except Exception as exc:
        return AcquisitionBatch(
            "eastmoney", "security_identity", "error",
            metadata={"identity_as_of": identity_as_of,
                      "requested_codes": len(requested),
                      "endpoint": "efinance.stock.get_realtime_quotes"},
            error=type(exc).__name__,
        )

    by_code = {row["ts_code"]: row for row in market_records}
    wanted = set(requested)
    matched = [row for row in market_records if all_current_mainboard or row["ts_code"] in wanted]
    merged = {str(row.get("ts_code")): dict(row) for row in existing_records or []}
    for row in matched:
        merged[row["ts_code"]] = row
    records = []
    for code, row in merged.items():
        if wanted and code not in wanted:
            continue
        name = row["name"]
        records.append({
            "ts_code": code,
            "name": name,
            "market_type": row.get("market_type"),
            "is_st": "1" if is_st_security_name(name) else "0",
            "identity_as_of": identity_as_of,
            "source_id": "eastmoney",
            "source_contract_id": "eastmoney-efinance-quote-identity-v1",
            "received_at": response_received_at,
            "response_sha256": response_sha256,
            "dataset": "security_identity",
        })
    expected = len(market_records) if all_current_mainboard else len(wanted)
    status = "ready" if records and (all_current_mainboard or len(records) == expected) else (
        "partial" if records else "empty"
    )
    return AcquisitionBatch(
        "eastmoney", "security_identity", status, records=records,
        metadata={
            "identity_as_of": identity_as_of,
            "requested_codes": 0 if all_current_mainboard else len(wanted),
            "returned_codes": len(records),
            "provider_rows": len(market_records),
            "response_sha256": response_sha256,
            "received_at": response_received_at,
            "source_contract_id": "eastmoney-efinance-quote-identity-v1",
            "endpoint": "efinance.stock.get_realtime_quotes",
            "provider_source": "eastmoney",
            "target_day": target_day,
            "unmatched_requested_codes": sorted(wanted - set(by_code))[:100],
        },
    )


def _usable_name(name: str) -> bool:
    return bool(name and name not in {"-", "--", "未知", "名称待更新", "行情待更新"}
                and not name.isdecimal() and "\ufffd" not in name)


class WebQuoteSecurityIdentityAdapter:
    """Read dated names from the existing Sina and Tencent web quote sources."""

    datasets = frozenset({"security_identity"})
    _endpoints = {
        "sina": ("https://hq.sinajs.cn/list=", "https://finance.sina.com.cn/"),
        "tencent": ("https://qt.gtimg.cn/q=", "https://qt.gtimg.cn/"),
    }

    def __init__(self, source_id: str):
        self.source_id = source_id

    def acquire(self, dataset: str, request: dict[str, Any]) -> AcquisitionBatch:
        if dataset not in self.datasets:
            return AcquisitionBatch(self.source_id, dataset, "unsupported", error="dataset_not_supported")
        requested = request.get("ts_codes") or request.get("codes") or [request.get("code")]
        if isinstance(requested, str):
            requested = [requested]
        codes = list(dict.fromkeys(filter(None, map(_normalize_ts_code, requested))))
        if not codes:
            return AcquisitionBatch(self.source_id, dataset, "empty")
        today = datetime.now(SHANGHAI_TZ).strftime("%Y%m%d")
        day = _target_day(request.get("trade_date") or request.get("as_of")) or today
        exact_quote_date = request.get("allow_exact_quote_date") is True
        if day != today and not exact_quote_date:
            return AcquisitionBatch(self.source_id, dataset, "unavailable",
                                    error="current_identity_cannot_certify_historical_name")

        from data_store.source_rights_gate import check_source_rights
        purpose = "current_review" if day == today else "historical_research"
        decision = check_source_rights(
            self.source_id, "quote", purpose, frequency="realtime",
            development_use="fetch_and_cache",
        )
        if not decision.allowed:
            return AcquisitionBatch(self.source_id, dataset, "blocked_source_rights",
                                    error=decision.reason_code)

        endpoint, referer = self._endpoints[self.source_id]
        cache_key = (self.source_id, day)
        with _WEBQUOTE_IDENTITY_LOCK:
            cached_entry = dict(_WEBQUOTE_IDENTITY_CACHE.get(cache_key) or {})
        cached_records = dict(cached_entry.get("records") or {})
        records = [dict(cached_records[code]) for code in codes if code in cached_records]
        missing_codes = [code for code in codes if code not in cached_records]
        errors = []
        response_hashes = []
        for start in range(0, len(missing_codes), 80):
            wanted = {code[-2:].lower() + code[:6]: code for code in missing_codes[start:start + 80]}
            try:
                response = requests.get(
                    endpoint + ",".join(wanted),
                    headers={"User-Agent": "Mozilla/5.0", "Referer": referer},
                    timeout=float(request.get("timeout_seconds") or 8.0),
                )
                response.raise_for_status()
            except requests.RequestException as exc:
                errors.append(type(exc).__name__)
                break
            response_received_at = _identity_received_at()
            response_sha256 = hashlib.sha256(response.content).hexdigest()
            response_hashes.append(response_sha256)
            prefix = "hq_str_" if self.source_id == "sina" else "v_"
            for symbol, payload in re.findall(
                rf'{prefix}((?:sh|sz)[0-9]{{6}})="([^"]*)"', response.content.decode("gb18030", errors="replace"),
            ):
                code = wanted.get(symbol)
                if not code:
                    continue
                if self.source_id == "sina":
                    fields = payload.split(",")
                    if len(fields) <= 31:
                        continue
                    name = fields[0].strip()
                    quote_day = _target_day(fields[30])
                else:
                    fields = payload.split("~")
                    if len(fields) <= 30 or fields[2] != code[:6]:
                        continue
                    name = fields[1].strip()
                    quote_day = _target_day(fields[30])
                if quote_day != day or not _usable_name(name):
                    continue
                wanted.pop(symbol)
                records.append({
                    "ts_code": code, "name": name, "is_st": "1" if is_st_security_name(name) else "0",
                    "identity_as_of": day, "source_id": self.source_id,
                    "source_contract_id": f"{self.source_id}-exact-date-quote-identity-v1",
                    "received_at": response_received_at, "response_sha256": response_sha256,
                    "dataset": dataset,
                })
        if len(records) == len(codes):
            status = "ready"
        elif records:
            status = "partial"
        else:
            status = "error" if errors else "empty"
        with _WEBQUOTE_IDENTITY_LOCK:
            combined_records = dict(cached_records)
            combined_records.update({row["ts_code"]: dict(row) for row in records})
            combined_hashes = list(cached_entry.get("response_hashes") or []) + response_hashes
            response_sha256 = hashlib.sha256(
                "".join(combined_hashes).encode("ascii", errors="ignore")
            ).hexdigest() if combined_hashes else cached_entry.get("response_sha256")
            _WEBQUOTE_IDENTITY_CACHE[cache_key] = {
                "records": combined_records,
                "response_hashes": combined_hashes,
                "response_sha256": response_sha256,
            }
        return AcquisitionBatch(
            self.source_id, dataset, status, records=records, error=", ".join(errors) or None,
            metadata={"identity_as_of": day, "requested_codes": len(codes),
                      "returned_codes": len(records), "endpoint": endpoint,
                      "response_sha256": response_sha256,
                      "received_at": max((str(row.get("received_at") or "") for row in records), default="") or None,
                      "source_contract_id": f"{self.source_id}-exact-date-quote-identity-v1",
                      "provider_source": self.source_id,
                      "cache_hit_codes": len(codes) - len(missing_codes)},
        )


class TushareSecurityIdentityAdapter:
    """Current names or date-specific ST status from Tushare Pro."""

    source_id = "tushare"
    datasets = frozenset({"security_identity"})

    def acquire(self, dataset: str, request: dict[str, Any]) -> AcquisitionBatch:
        if dataset not in self.datasets:
            return AcquisitionBatch(self.source_id, dataset, "unsupported", error="dataset_not_supported")
        from data_store.source_rights_gate import require_source_rights

        requested_value = request.get("ts_codes") or request.get("codes") or []
        if isinstance(requested_value, (str, bytes)):
            requested_value = [requested_value]
        requested = list(dict.fromkeys(
            code for code in (_normalize_ts_code(item) for item in requested_value or []) if code
        ))
        include_all = request.get("all_current_mainboard") is True
        if not requested and not include_all:
            return AcquisitionBatch(self.source_id, dataset, "empty", metadata={"requested_codes": 0})

        today = datetime.now(SHANGHAI_TZ).strftime("%Y%m%d")
        target_day = _target_day(request.get("trade_date") or request.get("as_of")) or today
        if target_day != today:
            if request.get("st_list_only") is not True:
                return AcquisitionBatch(
                    self.source_id, dataset, "unavailable",
                    metadata={"identity_as_of": today, "requested_trade_date": target_day,
                              "reason": "current_identity_cannot_certify_historical_name"},
                )
            return self._acquire_dated_st_status(requested, target_day)
        if request.get("st_list_only") is True:
            return self._acquire_dated_st_status(requested, target_day)
        try:
            # Identity records are point-in-time snapshots, not daily OHLCV.
            # Keep the frequency explicit so the rights gate resolves the
            # registered security_identity/snapshot/current_review scope.
            require_source_rights(
                "tushare_pro", "security_identity", "current_review",
                frequency="snapshot",
            )
            from data_store.reserve_daily_sources import _budget
            if not _budget("tushare_identity", int(os.getenv("EOD_TOKEN_DAILY_LIMIT", "20"))):
                return AcquisitionBatch(
                    self.source_id, dataset, "rate_limited",
                    metadata={"identity_as_of": today, "reason": "local_daily_source_budget_exhausted"},
                )
            from data_store.ohlcv_fetch import _tushare_token
            token = _tushare_token()
            if not token:
                return AcquisitionBatch(self.source_id, dataset, "not_configured")
            response = requests.post(
                "https://api.tushare.pro",
                json={
                    "api_name": "stock_basic", "token": token,
                    "params": {"exchange": "", "list_status": "L"},
                    "fields": "ts_code,symbol,name,market,exchange,list_status",
                },
                timeout=(3, float(request.get("timeout_seconds") or 10.0)),
            )
            response.raise_for_status()
            payload = response.json()
            response_received_at = _identity_received_at()
            response_sha256 = hashlib.sha256(response.content).hexdigest()
        except PermissionError as exc:
            return AcquisitionBatch(self.source_id, dataset, "blocked_source_rights", error=str(exc))
        except Exception as exc:  # no credentials or provider response body in the acquisition ledger
            return AcquisitionBatch(
                self.source_id, dataset, "error",
                metadata={"identity_as_of": today}, error=type(exc).__name__,
            )
        if str(payload.get("code")) != "0":
            return AcquisitionBatch(
                self.source_id, dataset, "error",
                metadata={"identity_as_of": today, "error_type": "TushareProviderRejected"},
            )

        data = payload.get("data") or {}
        frame = pd.DataFrame(data.get("items") or [], columns=data.get("fields") or [])
        if frame.empty or not {"ts_code", "name"}.issubset(frame.columns):
            return AcquisitionBatch(
                self.source_id, dataset, "empty",
                metadata={"identity_as_of": today, "requested_codes": len(requested),
                          "provider_rows": len(frame)},
            )
        wanted = set(requested)
        records = []
        seen = set()
        for row in frame.to_dict(orient="records"):
            code = _normalize_ts_code(row.get("ts_code"))
            name = str(row.get("name") or "").strip()
            if (not code or (wanted and code not in wanted) or code in seen or not _usable_name(name)):
                continue
            seen.add(code)
            records.append({
                "ts_code": code,
                "name": name,
                "market": str(row.get("market") or ""),
                "exchange": str(row.get("exchange") or ""),
                "is_st": "1" if is_st_security_name(name) else "0",
                "identity_as_of": today,
                "source_id": self.source_id,
                "source_contract_id": "tushare-pro-stock-basic-identity-v1",
                "received_at": response_received_at,
                "response_sha256": response_sha256,
                "dataset": dataset,
            })
        if include_all:
            status = "ready" if records else "empty"
        else:
            status = "ready" if len(records) == len(requested) else "partial" if records else "empty"
        return AcquisitionBatch(
            self.source_id, dataset, status, records=records,
            metadata={"identity_as_of": today, "requested_codes": len(requested),
                      "returned_codes": len(records), "provider_rows": len(frame),
                      "endpoint": "https://api.tushare.pro/stock_basic",
                      "received_at": response_received_at, "response_sha256": response_sha256,
                      "source_contract_id": "tushare-pro-stock-basic-identity-v1"},
        )

    def _acquire_dated_st_status(self, requested: list[str], target_day: str) -> AcquisitionBatch:
        """Classify requested codes from the provider's complete dated ST list."""
        from data_store.source_rights_gate import require_source_rights

        today = datetime.now(SHANGHAI_TZ).strftime("%Y%m%d")
        purpose = "current_review" if target_day == today else "historical_research"
        cache_key = f"{target_day}:{purpose}"
        with _TUSHARE_ST_LOCK:
            cached = _TUSHARE_ST_CACHE.get(cache_key)
            if cached is None:
                try:
                    require_source_rights(
                        "tushare_pro", "security_identity", purpose, frequency="snapshot",
                    )
                    from data_store.reserve_daily_sources import _budget
                    if not _budget("tushare_identity", int(os.getenv("EOD_TOKEN_DAILY_LIMIT", "20"))):
                        return AcquisitionBatch(
                            self.source_id, "security_identity", "rate_limited",
                            metadata={"identity_as_of": target_day,
                                      "requested_codes": len(requested),
                                      "reason": "local_daily_source_budget_exhausted"},
                        )
                    from data_store.ohlcv_fetch import _tushare_token
                    token = _tushare_token()
                    if not token:
                        return AcquisitionBatch(self.source_id, "security_identity", "not_configured")
                    response = requests.post(
                        "https://api.tushare.pro",
                        json={
                            "api_name": "stock_st", "token": token,
                            "params": {"trade_date": target_day},
                            "fields": "ts_code,name,trade_date,type,type_name",
                        },
                        timeout=(3, 15),
                    )
                    response.raise_for_status()
                    payload = response.json()
                    response_received_at = _identity_received_at()
                    raw_response_sha256 = hashlib.sha256(response.content).hexdigest()
                    if str(payload.get("code")) != "0":
                        cached = {"status": "provider_rejected",
                                  "provider_code": payload.get("code"),
                                  "provider_message": str(payload.get("msg") or "")[:180]}
                    else:
                        data = payload.get("data") or {}
                        frame = pd.DataFrame(data.get("items") or [], columns=data.get("fields") or [])
                        if not {"ts_code", "trade_date"}.issubset(frame.columns):
                            cached = {"status": "invalid_schema", "provider_rows": len(frame)}
                        elif len(frame) >= 1000:
                            # TuShare documents a 1,000-row page cap. Fail closed
                            # rather than assume a truncated ST list is complete.
                            cached = {"status": "truncated", "provider_rows": len(frame)}
                        else:
                            st_rows = {}
                            for item in frame.to_dict(orient="records"):
                                code = _normalize_ts_code(item.get("ts_code"))
                                stamp = _target_day(item.get("trade_date"))
                                if code and stamp == target_day:
                                    st_rows[code] = str(item.get("name") or "").strip()
                            raw = "\n".join(f"{code}|{name}" for code, name in sorted(st_rows.items()))
                            cached = {
                                "status": "ready", "st_rows": st_rows,
                                "provider_rows": len(frame),
                                "response_sha256": raw_response_sha256 or hashlib.sha256(raw.encode("utf-8")).hexdigest(),
                                "received_at": response_received_at,
                            }
                except PermissionError as exc:
                    return AcquisitionBatch(
                        self.source_id, "security_identity", "blocked_source_rights",
                        error=str(exc), metadata={"identity_as_of": target_day},
                    )
                except Exception as exc:
                    return AcquisitionBatch(
                        self.source_id, "security_identity", "error",
                        error=type(exc).__name__,
                        metadata={"identity_as_of": target_day, "requested_codes": len(requested)},
                    )
                _TUSHARE_ST_CACHE[cache_key] = cached

        if cached.get("status") != "ready":
            return AcquisitionBatch(
                self.source_id, "security_identity", "error",
                metadata={"identity_as_of": target_day,
                          "requested_codes": len(requested),
                          "provider_rows": cached.get("provider_rows"),
                          "provider_code": cached.get("provider_code"),
                          "provider_message": cached.get("provider_message"),
                          "reason": cached.get("status")},
                error="dated_st_list_unavailable_or_incomplete",
            )

        st_rows = cached["st_rows"]
        records = [{
            "ts_code": code,
            "name": st_rows.get(code, ""),
            "is_st": "1" if code in st_rows else "0",
            "identity_as_of": target_day,
            "identity_basis": "complete_dated_st_list_complement",
            "source_id": self.source_id,
            "source_contract_id": "tushare-pro-stock-st-dated-v1",
            "received_at": cached.get("received_at"),
            "response_sha256": cached.get("response_sha256"),
            "dataset": "security_identity",
        } for code in requested]
        return AcquisitionBatch(
            self.source_id, "security_identity", "ready" if records else "empty",
            records=records,
            metadata={"identity_as_of": target_day, "requested_codes": len(requested),
                      "returned_codes": len(records), "st_count": len(st_rows),
                      "provider_rows": cached.get("provider_rows"),
                      "response_sha256": cached.get("response_sha256"),
                      "received_at": cached.get("received_at"),
                      "source_contract_id": "tushare-pro-stock-st-dated-v1",
                      "endpoint": "https://api.tushare.pro/stock_st",
                      "classification_basis": "dated_st_list_complement"},
        )
IDENTITY_SOURCE_CONTRACTS = {
    "eastmoney": {"eastmoney-quote-security-identity-v1", "eastmoney-efinance-quote-identity-v1"},
    "sina": {"sina-exact-date-quote-identity-v1"},
    "tencent": {"tencent-exact-date-quote-identity-v1"},
    "tushare": {"tushare-pro-stock-basic-identity-v1", "tushare-pro-stock-st-dated-v1"},
}
