from datetime import date, datetime, timedelta
from math import isfinite
from zoneinfo import ZoneInfo

from data_store.data_acquisition_adapter import AcquisitionBatch


class EastmoneyFlowHistoryAdapter:
    """Normalize the provider's dated, per-stock order-size flow observations."""

    source_id = "eastmoney_efinance"
    datasets = frozenset({"capital_flow"})

    def acquire(self, dataset, request):
        from data_store.efinance_fallback import fetch_efinance_moneyflow_history
        from data_store.security_identity_adapter import _normalize_ts_code
        from data_store.stock_universe import is_current_stock_universe_member

        code = _normalize_ts_code(request.get("code"))
        if not code:
            return AcquisitionBatch(self.source_id, dataset, "unsupported", error="stock_code_required")
        raw_anchor = str(request.get("end_date") or request.get("trade_date") or "").strip()
        if len(raw_anchor) == 8 and raw_anchor.isdigit():
            anchor = date(int(raw_anchor[:4]), int(raw_anchor[4:6]), int(raw_anchor[6:8]))
        else:
            try:
                anchor = date.fromisoformat(raw_anchor[:10])
            except ValueError:
                return AcquisitionBatch(self.source_id, dataset, "error", error="invalid_end_date")
        captured = datetime.now(ZoneInfo("Asia/Shanghai"))
        if anchor >= captured.date() and (anchor > captured.date() or captured.hour < 15):
            return AcquisitionBatch(self.source_id, dataset, "unavailable", error="session_not_closed")
        raw_start = str(request.get("start_date") or "").strip()
        try:
            start = date.fromisoformat(raw_start[:10]) if raw_start else anchor - timedelta(days=15)
        except ValueError:
            return AcquisitionBatch(self.source_id, dataset, "error", error="invalid_start_date")
        if start > anchor:
            return AcquisitionBatch(self.source_id, dataset, "error", error="start_date_after_end_date")
        try:
            from data_store.official_calendar import calendar_rows

            requested_start = start.isoformat()
            session_rows, _ = calendar_rows(requested_start, anchor.isoformat())
        except Exception as exc:
            return AcquisitionBatch(
                self.source_id, dataset, "error", error=f"official_calendar_unavailable:{type(exc).__name__}",
            )
        if not session_rows:
            return AcquisitionBatch(self.source_id, dataset, "error", error="official_calendar_missing_for_range")
        open_dates = {
            f"{day[:4]}-{day[4:6]}-{day[6:]}"
            for day, is_open in session_rows if int(is_open) == 1
        }

        purpose = "historical_research" if raw_start else "current_review"
        try:
            from data_store.source_rights_gate import SourceRightsBlocked, require_source_rights

            require_source_rights("eastmoney", "sentiment", purpose, frequency="snapshot")
        except SourceRightsBlocked as exc:
            return AcquisitionBatch(
                self.source_id, dataset, "blocked_source_rights", error=exc.reason_code,
                metadata={"purpose": purpose, "frequency": "snapshot"},
            )

        cutoff = start if raw_start else anchor - timedelta(days=15)
        try:
            limit = max(1, min(500, int(request.get("history_limit") or (400 if raw_start else 120))))
        except (TypeError, ValueError, OverflowError):
            return AcquisitionBatch(self.source_id, dataset, "error", error="invalid_history_limit")
        records = []
        frame = fetch_efinance_moneyflow_history(
            code[:6], limit=limit, purpose=purpose,
        )
        fetch_status = str(frame.attrs.get("source_fetch_status") or ("ready" if not frame.empty else "unavailable"))
        reason_code = frame.attrs.get("source_reason_code")
        source_dates = []
        for value in frame.get("date", []).tolist() if "date" in frame else []:
            parsed = self._parse_day(value)
            if parsed is not None:
                source_dates.append(parsed.isoformat())
        non_market_session_rows = 0
        for row in frame.to_dict("records"):
            try:
                day = date.fromisoformat(str(row["date"])[:10])
                amount = float(row["net_amount"])
            except (KeyError, TypeError, ValueError, OverflowError):
                continue
            if day.isoformat() not in open_dates:
                non_market_session_rows += 1
                continue
            name = str(row["name"]).strip()
            if not cutoff <= day <= anchor or not isfinite(amount) or not name or not is_current_stock_universe_member(code, name):
                continue
            raw_record = {}
            for key, value in row.items():
                try:
                    numeric = float(value)
                except (TypeError, ValueError, OverflowError):
                    raw_record[key] = value
                else:
                    raw_record[key] = numeric if isfinite(numeric) else None
            records.append({
                "ts_code": code, "trade_date": day.isoformat(), "name": name,
                "source_id": self.source_id, "source": self.source_id,
                "net_amount_cny": amount, "method": "eastmoney_main_order_net",
                "super_large_net_cny": self._finite(row.get("super_large_net")),
                "large_net_cny": self._finite(row.get("large_net")),
                "medium_net_cny": self._finite(row.get("medium_net")),
                "small_net_cny": self._finite(row.get("small_net")),
                "flow_basis": "provider_order_size_net_proxy",
                "raw_record": raw_record,
                "source_url": f"https://data.eastmoney.com/zjlx/{code[:6]}.html",
                "captured_at": captured.isoformat(timespec="seconds"),
                "provider_published_at": None,
            })
        records.sort(key=lambda row: row["trade_date"], reverse=True)
        status = "ready" if records else (
            "empty" if fetch_status == "empty" else "unavailable" if fetch_status == "unavailable"
            else "error" if fetch_status == "error" else "empty"
        )
        return AcquisitionBatch(
            self.source_id, dataset, status, records,
            metadata={
                "purpose": purpose,
                "frequency": "snapshot",
                "requested_start_date": cutoff.isoformat(),
                "requested_end_date": anchor.isoformat(),
                "provider_fetch_status": fetch_status,
                "reason_code": reason_code,
                "provider_error_type": frame.attrs.get("source_error_type"),
                "provider_first_date": min(source_dates) if source_dates else None,
                "provider_last_date": max(source_dates) if source_dates else None,
                "provider_history_starts_after_requested_start": bool(
                    source_dates and min(source_dates) > requested_start
                ),
                "history_limit_requested": limit,
                "rejected_non_market_session_rows": non_market_session_rows,
                "records_in_requested_range": len(records),
            },
            error=reason_code if status in {"error", "unavailable"} else None,
        )

    @staticmethod
    def _finite(value):
        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError):
            return None
        return number if isfinite(number) else None

    @staticmethod
    def _parse_day(value):
        raw = str(value or "").strip()[:10]
        if not raw:
            return None
        try:
            return date.fromisoformat(raw)
        except ValueError:
            return None
