"""Point-in-time adapter for Tushare daily_basic observations."""
from __future__ import annotations

from datetime import datetime
import math
import os
from zoneinfo import ZoneInfo

from data_store.data_acquisition_adapter import AcquisitionBatch


class TushareDailyBasicAdapter:
    source_id = "tushare_daily_basic"
    datasets = frozenset({"daily_basic"})

    @staticmethod
    def _number(value):
        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError):
            return None
        return number if math.isfinite(number) else None

    def acquire(self, dataset: str, request: dict) -> AcquisitionBatch:
        from data_store.security_identity_adapter import _normalize_ts_code

        if dataset not in self.datasets:
            return AcquisitionBatch(self.source_id, dataset, "unsupported")
        code = _normalize_ts_code(request.get("ts_code") or request.get("code"))
        raw_day = str(request.get("trade_date") or request.get("as_of") or "").strip()
        if len(raw_day) == 10 and raw_day[4] == "-":
            raw_day = raw_day.replace("-", "")
        if not code or len(raw_day) != 8 or not raw_day.isdigit():
            return AcquisitionBatch(
                self.source_id, dataset, "unavailable",
                error="stock_code_and_exact_trade_date_required",
            )

        shanghai = ZoneInfo("Asia/Shanghai")
        captured_at = datetime.now(shanghai).isoformat(timespec="seconds")
        try:
            from data_store.official_calendar import latest_completed_session

            latest = latest_completed_session(datetime.now(shanghai))
        except Exception as exc:  # noqa: BLE001 — unknown calendar fails closed
            return AcquisitionBatch(
                self.source_id, dataset, "unavailable",
                metadata={"requested_trade_date": raw_day, "reason": "calendar_unavailable"},
                error=type(exc).__name__,
            )
        if not latest or raw_day > latest.replace("-", ""):
            return AcquisitionBatch(
                self.source_id, dataset, "unavailable",
                metadata={"requested_trade_date": raw_day,
                          "latest_completed_session": latest,
                          "reason": "requested_session_not_completed"},
            )

        try:
            from data_store.source_rights_gate import check_source_rights

            rights = check_source_rights(
                "tushare_pro", "fundamental", "current_review",
                frequency="snapshot", development_use="fetch_and_cache",
            )
        except Exception as exc:  # noqa: BLE001 — rights errors fail closed
            return AcquisitionBatch(
                self.source_id, dataset, "blocked_source_rights",
                metadata={"requested_trade_date": raw_day}, error=type(exc).__name__,
            )
        if not rights.allowed:
            return AcquisitionBatch(
                self.source_id, dataset, "blocked_source_rights",
                metadata={"requested_trade_date": raw_day,
                          "rights_reason": rights.reason_code},
            )
        if os.environ.get("TUSHARE_ENABLED", "1").strip().lower() in {
            "0", "false", "no", "off", "disabled",
        }:
            return AcquisitionBatch(
                self.source_id, dataset, "unavailable",
                metadata={"requested_trade_date": raw_day,
                          "reason": "source_disabled_by_configuration"},
            )

        try:
            from data_store import tushare_client

            pro = tushare_client.get_pro()
            if pro is None:
                return AcquisitionBatch(
                    self.source_id, dataset, "unavailable",
                    metadata={"requested_trade_date": raw_day,
                              "reason": "tushare_client_or_token_unavailable"},
                )
            frame = pro.daily_basic(
                ts_code=tushare_client.to_ts_code(code), trade_date=raw_day,
                fields=("ts_code,trade_date,pe,pe_ttm,pb,ps_ttm,turnover_rate,"
                        "turnover_rate_f,total_share,float_share,free_share,total_mv,circ_mv"),
            )
        except Exception as exc:  # noqa: BLE001 — provider errors remain visible
            return AcquisitionBatch(
                self.source_id, dataset, "error",
                metadata={"requested_trade_date": raw_day},
                error=f"{type(exc).__name__}: {str(exc)[:240]}",
            )
        if frame is None or frame.empty:
            return AcquisitionBatch(
                self.source_id, dataset, "empty",
                metadata={"requested_trade_date": raw_day},
            )

        row = frame.iloc[0].to_dict()
        returned_code = _normalize_ts_code(row.get("ts_code"))
        returned_day = str(row.get("trade_date") or "").strip().replace("-", "")[:8]
        if returned_code != code or returned_day != raw_day:
            return AcquisitionBatch(
                self.source_id, dataset, "error",
                metadata={"requested_trade_date": raw_day,
                          "returned_trade_date": returned_day or None},
                error="provider_row_identity_or_date_mismatch",
            )

        def shares(name):
            value = self._number(row.get(name))
            return None if value is None else value * 10_000

        def yuan(name):
            value = self._number(row.get(name))
            return None if value is None else value * 10_000

        record = {
            "dataset": dataset,
            "ts_code": code,
            "trade_date": f"{raw_day[:4]}-{raw_day[4:6]}-{raw_day[6:8]}",
            "source_id": self.source_id,
            "source_contract_version": "tushare-daily-basic-v1",
            "captured_at": captured_at,
            "pe": self._number(row.get("pe")),
            "pe_ttm": self._number(row.get("pe_ttm")),
            "pb": self._number(row.get("pb")),
            "ps_ttm": self._number(row.get("ps_ttm")),
            "turnover_rate_pct": self._number(row.get("turnover_rate")),
            "turnover_rate_free_pct": self._number(row.get("turnover_rate_f")),
            "total_shares": shares("total_share"),
            "circulating_shares": shares("float_share"),
            "free_float_shares": shares("free_share"),
            "total_market_cap_cny": yuan("total_mv"),
            "circulating_market_cap_cny": yuan("circ_mv"),
            "amount_unit": "CNY",
            "share_unit": "shares",
            "source_url": "https://tushare.pro/document/2?doc_id=32",
            "raw_record": {key: self._number(value) if key not in {"ts_code", "trade_date"} else value
                           for key, value in row.items()},
        }
        return AcquisitionBatch(
            self.source_id, dataset, "ready", [record],
            metadata={"requested_trade_date": raw_day,
                      "returned_trade_date": returned_day,
                      "rights_reason": rights.reason_code},
        )
