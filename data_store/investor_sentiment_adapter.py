"""Unified adapter for current stock and market sentiment components."""
from __future__ import annotations

from typing import Any

from data_store.data_acquisition_adapter import AcquisitionBatch


class InvestorSentimentDataAdapter:
    source_id = "investor_sentiment"
    datasets = frozenset({"stock_sentiment"})

    def acquire(self, dataset: str, request: dict[str, Any]) -> AcquisitionBatch:
        if dataset not in self.datasets:
            return AcquisitionBatch(self.source_id, dataset, "unsupported", error="dataset_not_supported")

        from data_store.stock_universe import require_current_stock_universe
        code = require_current_stock_universe(request.get("code"), request.get("name") or "")
        from analysis.investor_sentiment import InvestorSentimentAnalyzer

        analyzer = InvestorSentimentAnalyzer(code)
        result = analyzer._collect_comprehensive_sentiment(
            verbose=bool(request.get("verbose", False)),
            include_guba=bool(request.get("include_guba", True)),
            review_day=request.get("review_day"),
            include_dragon_tiger=bool(request.get("include_dragon_tiger", True)),
        )
        sentiment_proxy = result.get("sentiment_proxy") if isinstance(result, dict) else None
        components = sentiment_proxy.get("components") if isinstance(sentiment_proxy, dict) else {}
        components = components if isinstance(components, dict) else {}
        observed = [
            item for item in components.values() if isinstance(item, dict) and (
                item.get("data_status") in {"available", "fresh", "partial", "verified_empty"}
                or (item.get("data_status") == "unknown" and (item.get("data_source") or item.get("as_of")))
            )
        ]
        status = "unavailable" if not observed else "partial" if len(observed) < len(components) else "ready"
        metadata = {
            "code": code,
            "component_count": len(components),
            "observed_component_count": len(observed),
            "component_statuses": components,
            "score_type": result.get("comprehensive_score_type"),
            "validation_status": result.get("comprehensive_validation_status"),
        }
        if not observed:
            return AcquisitionBatch(
                self.source_id, dataset, "unavailable", metadata=metadata,
                error="no_observed_sentiment_components",
            )
        return AcquisitionBatch(
            self.source_id, dataset, status,
            records=[{
                "code": code,
                "source_id": self.source_id,
                "data": result,
                "source_components": components,
                "retrieved_at": sentiment_proxy.get("retrieved_at"),
                "freshness_status": sentiment_proxy.get("freshness_status"),
            }],
            metadata=metadata,
        )
