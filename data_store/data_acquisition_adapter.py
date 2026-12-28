"""Provider-neutral data acquisition facade for research datasets.

Consumers request a dataset and receive the same envelope regardless of the
underlying provider. Provider-specific parsing, time semantics, and errors stay
inside adapters; persistence remains with the owning repository/service.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
import math
from typing import Any, Protocol
from zoneinfo import ZoneInfo


@dataclass
class AcquisitionBatch:
    source_id: str
    dataset: str
    status: str
    records: list[dict[str, Any]] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    error: str | None = None


def _finite_number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _canonical_capital_flow_record(row: dict[str, Any]) -> dict[str, Any] | None:
    """Convert provider-specific capital-flow fields to one application contract.

    Native units and columns stay intact under ``raw_record`` for audit/replay;
    the fields consumed by the application always use ISO dates and CNY.
    """
    from data_store.security_identity_adapter import _normalize_ts_code

    source_id = str(row.get("source_id") or row.get("source") or "unknown").strip()
    code = _normalize_ts_code(row.get("ts_code") or row.get("code"))
    raw_day = str(row.get("trade_date") or row.get("date") or "").strip()
    if len(raw_day) == 8 and raw_day.isdigit():
        trade_date = f"{raw_day[:4]}-{raw_day[4:6]}-{raw_day[6:8]}"
    else:
        trade_date = raw_day[:10]
    if not code or len(trade_date) != 10:
        return None

    if source_id == "pingan_terminal":
        amount = _finite_number(row.get("net_amount"))
        # PingAnTerminalDataAdapter's native contract is 万元, even though
        # the database's compact market_flow_daily row does not persist this
        # helper unit column. Do not infer the unit from optional payload text.
        factor = 10_000.0
        basis = str(row.get("terminal_main_flow_basis") or "large_order_net_proxy")
        large = _finite_number(row.get("buy_lg_amount"))
        medium = _finite_number(row.get("buy_md_amount"))
        small = _finite_number(row.get("buy_sm_amount"))
        super_large = _finite_number(row.get("buy_elg_amount"))
        captured_at = row.get("terminal_flow_captured_at")
        published_at = row.get("terminal_provider_published_at")
    else:
        amount = _finite_number(row.get("net_amount_cny", row.get("net_amount")))
        unit = str(row.get("amount_unit") or "CNY").strip().lower()
        factor = 10_000.0 if unit in {"万元", "10k cny", "wan_cny"} else 1.0
        basis = str(row.get("flow_basis") or row.get("method") or "provider_reported_net_flow")
        # efinance reports these as net amounts already denominated in CNY.
        # Keep absent buckets absent; never infer them from the main net value.
        super_large = _finite_number(row.get("super_large_net_cny"))
        large = _finite_number(row.get("large_net_cny"))
        medium = _finite_number(row.get("medium_net_cny"))
        small = _finite_number(row.get("small_net_cny"))
        captured_at = row.get("captured_at")
        published_at = row.get("provider_published_at")
    if amount is None:
        return None

    def cny(value):
        return None if value is None else value * factor

    raw = dict(row)
    return {
        "schema_version": "capital-flow-observation-v1",
        "dataset": "capital_flow",
        "ts_code": code,
        "trade_date": trade_date,
        "name": str(row.get("name") or "").strip() or None,
        "source_id": source_id,
        "provider_source": source_id,
        "net_flow_amount_cny": cny(amount),
        "amount_unit": "CNY",
        "flow_basis": basis,
        "flow_metric": (
            "large_order_net_proxy" if source_id == "pingan_terminal"
            else "provider_order_size_net_proxy"
            if all(value is not None for value in (super_large, large, medium, small))
            else "provider_reported_net_flow"
        ),
        "buy_super_large_net_cny": cny(super_large),
        "buy_large_net_cny": cny(large),
        "buy_medium_net_cny": cny(medium),
        "buy_small_net_cny": cny(small),
        "captured_at": captured_at,
        "provider_published_at": published_at,
        "source_url": row.get("source_url"),
        # Compatibility aliases for existing consumers; both are still CNY.
        "net_amount_cny": cny(amount),
        "method": basis,
        "raw_record": raw,
    }


class DatasetAdapter(Protocol):
    source_id: str
    datasets: frozenset[str]

    def acquire(self, dataset: str, request: dict[str, Any]) -> AcquisitionBatch: ...


class DataAcquisitionAdapter:
    """One route for heterogeneous datasets with source-specific adapters."""

    def __init__(self, adapters: list[DatasetAdapter] | None = None):
        self._adapters: dict[str, DatasetAdapter] = {}
        for adapter in adapters or []:
            self.register(adapter)

    def register(self, adapter: DatasetAdapter) -> None:
        source_id = str(getattr(adapter, "source_id", "") or "").strip()
        if not source_id:
            raise ValueError("dataset adapter must define source_id")
        self._adapters[source_id] = adapter

    def acquire(
        self,
        dataset: str,
        request: dict[str, Any] | None = None,
        *,
        source_order: tuple[str, ...] | list[str] | None = None,
        strategy: str = "merge_all",
    ) -> dict[str, Any]:
        dataset = str(dataset or "").strip()
        request = dict(request or {})
        if strategy not in {"merge_all", "first_usable", "fill_missing_codes"}:
            raise ValueError("unsupported acquisition strategy")
        remaining = None
        if strategy == "fill_missing_codes":
            from data_store.security_identity_adapter import _normalize_ts_code

            requested = request.get("ts_codes") or request.get("codes") or [request.get("code")]
            if isinstance(requested, str):
                requested = [requested]
            remaining = dict.fromkeys(filter(None, map(_normalize_ts_code, requested)))
        if source_order is None:
            source_order = _configured_sources(dataset)
        source_order = tuple(dict.fromkeys(str(x).strip() for x in source_order if str(x).strip()))
        outcomes: list[AcquisitionBatch] = []
        records: list[dict[str, Any]] = []
        for source_id in source_order:
            if remaining is not None:
                if not remaining:
                    break
                request["ts_codes"] = list(remaining)
            adapter = self._adapters.get(source_id)
            if adapter is None:
                outcomes.append(AcquisitionBatch(
                    source_id=source_id, dataset=dataset, status="adapter_unavailable",
                    error="source_adapter_not_registered",
                ))
                continue
            if dataset not in adapter.datasets:
                outcomes.append(AcquisitionBatch(
                    source_id=source_id, dataset=dataset, status="unsupported",
                    error="dataset_not_supported_by_adapter",
                ))
                continue
            try:
                batch = adapter.acquire(dataset, request)
                if not isinstance(batch, AcquisitionBatch):
                    raise TypeError("adapter_must_return_AcquisitionBatch")
            except Exception as exc:  # one provider failure must not stop others
                batch = AcquisitionBatch(
                    source_id=source_id, dataset=dataset, status="error",
                    error=f"{type(exc).__name__}: {exc}",
                )
            outcomes.append(batch)
            if remaining is not None:
                for row in batch.records:
                    if isinstance(row, dict) and row.get("ts_code") in remaining:
                        records.append(dict(row))
                        del remaining[row["ts_code"]]
                continue
            if batch.records:
                records.extend(dict(row) for row in batch.records if isinstance(row, dict))
                if strategy == "first_usable":
                    break

        if records:
            if remaining is not None:
                status = "partial" if remaining else "ready"
            else:
                status = "partial" if any(x.status not in {"ready", "empty"} for x in outcomes) else "ready"
        elif outcomes and all(x.status == "empty" for x in outcomes):
            status = "empty"
        elif (any(x.status in {"ready", "empty"} for x in outcomes)
              and any(x.status in {"partial", "error", "unavailable", "blocked_source_rights"} for x in outcomes)):
            status = "partial"
        elif outcomes and all(x.status == "unsupported" for x in outcomes):
            status = "unsupported"
        elif any(x.status == "blocked_source_rights" for x in outcomes):
            status = "blocked_source_rights"
        else:
            status = "unavailable"
        if dataset == "capital_flow":
            records = [
                normalized for row in records
                if isinstance(row, dict)
                for normalized in [_canonical_capital_flow_record(row)]
                if normalized is not None
            ]

        return {
            "schema_version": "lumo-data-acquisition-v1",
            "dataset": dataset,
            "status": status,
            "strategy": strategy,
            "source_order": list(source_order),
            "records": records,
            "record_count": len(records),
            "captured_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(timespec="seconds"),
            "providers": [
                {
                    "source_id": item.source_id,
                    "dataset": item.dataset,
                    "status": item.status,
                    "record_count": len(item.records),
                    "metadata": item.metadata,
                    "error": item.error,
                }
                for item in outcomes
            ],
        }


def _configured_sources(dataset: str) -> tuple[str, ...]:
    from pathlib import Path
    import json
    config_path = Path(__file__).resolve().parents[1] / "config" / "data_source_adapters.json"
    try:
        payload = json.loads(config_path.read_text(encoding="utf-8"))
        entry = (payload.get("datasets") or {}).get(dataset) or {}
        items = entry.get("source_order") or []
        return tuple(str(item).strip() for item in items if str(item).strip())
    except (OSError, ValueError, TypeError, AttributeError):
        return ()


def get_default_acquisition_adapter() -> DataAcquisitionAdapter:
    from data_store.eastmoney_flow_history_adapter import EastmoneyFlowHistoryAdapter
    from data_store.pingan_terminal_adapter import PingAnTerminalDataAdapter
    from data_store.public_news_adapter import PublicNewsDataAdapter
    from data_store.security_identity_adapter import (
        EastmoneySecurityIdentityAdapter, TushareSecurityIdentityAdapter,
        WebQuoteSecurityIdentityAdapter,
    )
    from data_store.investor_sentiment_adapter import InvestorSentimentDataAdapter
    from data_store.dragon_tiger_adapter import EastmoneyDragonTigerAdapter, SinaDragonTigerAdapter
    return {'status': 'unavailable', 'reason': 'tushare_removed_use_baostock_daily_basic'}
    return DataAcquisitionAdapter([
        EastmoneySecurityIdentityAdapter(),
        TushareSecurityIdentityAdapter(),
        WebQuoteSecurityIdentityAdapter("sina"),
        WebQuoteSecurityIdentityAdapter("tencent"),
        PingAnTerminalDataAdapter(),
        EastmoneyFlowHistoryAdapter(),
        PublicNewsDataAdapter(),
        EastmoneyDragonTigerAdapter(),
        SinaDragonTigerAdapter(),
        InvestorSentimentDataAdapter(),
        TushareDailyBasicAdapter(),
    ])


def acquire_dataset(
    dataset: str,
    request: dict[str, Any] | None = None,
    *,
    source_order: tuple[str, ...] | list[str] | None = None,
    strategy: str = "merge_all",
) -> dict[str, Any]:
    return get_default_acquisition_adapter().acquire(
        dataset, request, source_order=source_order, strategy=strategy,
    )
