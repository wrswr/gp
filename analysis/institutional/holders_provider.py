"""Top10 流通股东 + 股东户数 provider。"""
from __future__ import annotations

import logging

import pandas as pd

from analysis.institutional.base import BaseProvider, ProviderResult, humanize_unavailable, optional_float
from data_store import holders_repo
from data_store.akshare_adapter import AkshareUnavailable
from data_store.source_rights_gate import require_source_rights

logger = logging.getLogger(__name__)


class HoldersProvider(BaseProvider):
    def __init__(self, akshare_adapter):
        self._adapter = akshare_adapter
        self._last_error: str | None = None

    def _fetch_and_save(
        self, ts_code: str, *, purpose: str = "current_review",
        parts: set[str] | None = None,
    ) -> None:
        self._last_error = None
        symbol = ts_code.split(".")[0]
        requested = set(parts or {"top10", "gdhs"})
        unknown = requested - {"top10", "gdhs"}
        if unknown:
            raise ValueError(f"unsupported holders data parts: {sorted(unknown)}")
        if requested:
            require_source_rights(
                "eastmoney", "fundamental", purpose, frequency="snapshot",
            )

        if "top10" in requested:
            try:
                df = self._adapter.fetch("top10_float", symbol=symbol)
                if df is not None and not df.empty:
                    col_map = {
                        "截止日期": "end_date", "编号": "holder_rank",
                        "股东名称": "holder_name", "持股数量": "hold_amount",
                        "占流通股比例": "hold_ratio", "股本性质": "change_type",
                    }
                    df = df.rename(columns={k: v for k, v in col_map.items() if k in df.columns})
                    df["ts_code"] = ts_code
                    if "end_date" in df.columns:
                        df["end_date"] = pd.to_datetime(df["end_date"]).dt.strftime("%Y-%m-%d")
                    # Only primary-key rank may be filled by row order; metrics stay missing.
                    if "holder_rank" not in df.columns or df["holder_rank"].isna().any():
                        df["holder_rank"] = range(1, len(df) + 1)
                    df["holder_rank"] = df["holder_rank"].astype(int)
                    for col in ("hold_amount", "hold_ratio"):
                        if col not in df.columns:
                            df[col] = None
                        df[col] = df[col].map(optional_float)
                    if "change_type" not in df.columns:
                        df["change_type"] = ""
                    if "change_amount" not in df.columns:
                        df["change_amount"] = None
                    else:
                        df["change_amount"] = df["change_amount"].map(optional_float)
                    rows = df[list(holders_repo._TOP10_FIELDS)].to_dict("records")
                    holders_repo.upsert_top10(rows)
                    logger.info("top10: saved %d rows for %s", len(rows), ts_code)
            except AkshareUnavailable as exc:
                if self._last_error is None:
                    self._last_error = str(exc)
                logger.warning("top10 fetch failed for %s: %s", ts_code, exc)

        if "gdhs" in requested:
            try:
                df = self._adapter.fetch("gdhs", symbol=symbol)
                if df is not None and not df.empty:
                    col_map = {
                        "股东户数统计截止日": "end_date",
                        "股东户数-本次": "holder_num",
                        "户均持股数量": "avg_hold",
                        "股东户数-增减比例": "pct_change",
                    }
                    df = df.rename(columns={k: v for k, v in col_map.items() if k in df.columns})
                    df["ts_code"] = ts_code
                    if "end_date" in df.columns:
                        df["end_date"] = pd.to_datetime(df["end_date"]).dt.strftime("%Y-%m-%d")
                    for col in ("holder_num", "avg_hold", "pct_change"):
                        if col not in df.columns:
                            df[col] = None
                        df[col] = df[col].map(optional_float)
                    df["holder_num"] = df["holder_num"].map(
                        lambda value: int(value) if value is not None and value.is_integer() else None
                    )
                    rows = df[list(holders_repo._HN_FIELDS)].to_dict("records")
                    holders_repo.upsert_holdernumber(rows)
                    logger.info("gdhs: saved %d rows for %s", len(rows), ts_code)
            except AkshareUnavailable as exc:
                if self._last_error is None:
                    self._last_error = str(exc)
                logger.warning("gdhs fetch failed for %s: %s", ts_code, exc)

    def _fetch_tushare(self, ts_code: str, *, purpose: str = "current_review") -> None:
        """Tushare 回退源（akshare 不可达时）：top10_floatholders 前十大流通股东。

        Tushare 无「股本性质」列，change_type 用 holder_type 近似；按出现序补 rank。
        股东户数 stk_holdernumber 为可选增强，失败不影响 top10 落库。
        """
        require_source_rights(
            "tushare_pro", "fundamental", purpose, frequency="snapshot",
        )
        pro = None  # Tushare removed
        if pro is None:
            return
        code = tushare_client.to_ts_code(ts_code)
        try:
            df = pro.top10_floatholders(ts_code=code)
        except Exception as exc:  # noqa: BLE001
            if self._last_error is None:
                self._last_error = f"tushare top10_floatholders: {exc}"
            logger.warning("tushare top10 fetch failed for %s: %s", ts_code, exc)
            df = None
        if df is not None and not df.empty:
            latest = df["end_date"].max()           # 只保留最新报告期
            df = df[df["end_date"] == latest].reset_index(drop=True)
            rows = []
            for i, r in enumerate(df.itertuples(index=False), start=1):
                ratio = getattr(r, "hold_float_ratio", None)
                rows.append({
                    "ts_code": ts_code,
                    "end_date": tushare_client.yyyymmdd_to_iso(getattr(r, "end_date", "")),
                    "holder_rank": i,
                    "holder_name": tushare_client.text_field(getattr(r, "holder_name", "")),
                    "hold_amount": optional_float(getattr(r, "hold_amount", None)),
                    # float-holder ratio and total-share ratio are different contracts;
                    # never substitute one for the other when the float ratio is absent.
                    "hold_ratio": optional_float(ratio),
                    "change_type": tushare_client.text_field(getattr(r, "holder_type", "")),
                    "change_amount": optional_float(getattr(r, "hold_change", None)),
                })
            if rows:
                holders_repo.upsert_top10(rows)
                logger.info("tushare top10: saved %d rows for %s", len(rows), ts_code)

        # 股东户数（可选增强）：Tushare stk_holdernumber。
        try:
            hn = pro.stk_holdernumber(ts_code=code)
        except Exception as exc:  # noqa: BLE001
            logger.info("tushare stk_holdernumber unavailable for %s: %s", ts_code, exc)
            hn = None
        if hn is not None and not hn.empty:
            hn = hn.sort_values("end_date")
            hn_rows = []
            prev = None
            for r in hn.itertuples(index=False):
                num = optional_float(getattr(r, "holder_num", None))
                pct = None
                if prev not in (None, 0) and num is not None:
                    pct = round((num - prev) / prev * 100, 2)
                hn_rows.append({
                    "ts_code": ts_code,
                    "end_date": tushare_client.yyyymmdd_to_iso(getattr(r, "end_date", "")),
                    "holder_num": int(num) if num is not None and num.is_integer() else None,
                    "avg_hold": None,
                    "pct_change": pct,
                })
                prev = num
            if hn_rows:
                holders_repo.upsert_holdernumber(hn_rows)
                logger.info("tushare gdhs: saved %d rows for %s", len(hn_rows), ts_code)

    def get(self, ts_code: str, allow_fetch: bool = True, **kwargs) -> ProviderResult:
        purpose = str(kwargs.get("purpose") or "current_review")
        top10 = holders_repo.latest_top10(ts_code)
        history = holders_repo.get_holdernumber_history(ts_code)
        if top10.empty and history.empty and allow_fetch:
            self._fetch_and_save(ts_code, purpose=purpose)
            top10 = holders_repo.latest_top10(ts_code)
            history = holders_repo.get_holdernumber_history(ts_code)
        if top10.empty and history.empty and allow_fetch:
            # akshare 不可达 → Tushare 回退
            self._fetch_tushare(ts_code, purpose=purpose)
            top10 = holders_repo.latest_top10(ts_code)
            history = holders_repo.get_holdernumber_history(ts_code)
        if top10.empty and history.empty:
            return ProviderResult.unavailable(
                reason=(humanize_unavailable("十大流通股东/股东户数", self._last_error)
                        if allow_fetch else "本页采用本地快照模式；后台采集尚无该股股东记录")
            )
        latest_period = str(top10.iloc[0]["end_date"]) if not top10.empty else None
        ratios = [optional_float(value) for value in top10["hold_ratio"].tolist()] if not top10.empty else []
        rows_complete = len(ratios) == 10
        ratios_complete = rows_complete and all(value is not None for value in ratios)
        alias_conflicts = top10.attrs.get("code_alias_conflicts", []) if not top10.empty else []
        period_conflict = latest_period in alias_conflicts
        concentration = sum(ratios) if ratios_complete and not period_conflict else None
        reason = None
        if latest_period:
            if period_conflict:
                reason = (
                    f"报告期 {latest_period} 在裸代码和带交易所代码记录中数值冲突；"
                    "未合并记录，也未计算集中度。"
                )
            else:
                reason = (
                    f"十大流通股东为定期披露快照，最新报告期 {latest_period}；"
                    "不代表当前盘中持仓。"
                )
        if top10.empty and not history.empty:
            reason = "只有股东户数数据，没有十大流通股东明细。"
        elif not top10.empty and not ratios_complete:
            completeness_reason = (
                f"十大流通股东记录 {len(ratios)}/10 行且比例字段"
                f"{sum(value is not None for value in ratios)}/{len(ratios)} 行有效；未计算合计比例"
            )
            reason = f"{reason} {completeness_reason}" if reason else completeness_reason
        data = {
            "top10_floatholders": {
                "period": latest_period,
                "rows": top10.to_dict("records") if not top10.empty else [],
                "concentration": concentration,
                "ratio_rows_available": sum(value is not None for value in ratios),
                "ratio_rows_total": len(ratios),
                "expected_rows": 10,
            },
            "holder_number": {
                "latest_num": (
                    int(history.iloc[0]["holder_num"])
                    if not history.empty and str(history.iloc[0]["end_date"]) not in history.attrs.get("code_alias_conflicts", [])
                    else None
                ),
                "pct_change_qoq": (
                    float(history.iloc[0]["pct_change"])
                    if (not history.empty and history.iloc[0]["pct_change"] is not None
                        and str(history.iloc[0]["end_date"]) not in history.attrs.get("code_alias_conflicts", []))
                    else None
                ),
                "history": history.to_dict("records") if not history.empty else [],
                "reason": (
                    f"报告期 {history.iloc[0]['end_date']} 的裸代码和带交易所代码记录冲突；未采用该值。"
                    if not history.empty and str(history.iloc[0]["end_date"]) in history.attrs.get("code_alias_conflicts", [])
                    else None
                ),
            },
        }
        holder_number_reason = data["holder_number"]["reason"]
        if holder_number_reason:
            reason = f"{reason} {holder_number_reason}" if reason else holder_number_reason
        last_updated = latest_period or (str(history.iloc[0]["end_date"]) if not history.empty else None)
        return ProviderResult(data=data, data_status="stale", last_updated=last_updated, reason=reason)

class _RemovedTushareCompat:
    @staticmethod
    def to_ts_code(code: str) -> str:
        c = "".join(ch for ch in str(code or "") if ch.isdigit()).zfill(6)
        return f"{c}.SH" if c.startswith(("6", "9")) else (f"{c}.BJ" if c.startswith(("4", "8", "92")) else f"{c}.SZ")
    @staticmethod
    def yyyymmdd_to_iso(raw: str) -> str:
        s = str(raw or "").strip()
        return f"{s[:4]}-{s[4:6]}-{s[6:8]}" if len(s) == 8 and s.isdigit() else s[:10]
    @staticmethod
    def text_field(row, key: str, default: str = "") -> str:
        return str((row.get(key) if hasattr(row, "get") else getattr(row, key, default)) or default).strip()
    @staticmethod
    def recent_trade_dates(*_a, **_k): return []
    @staticmethod
    def get_pro(): return None
tushare_client = _RemovedTushareCompat()
