"""Default K-line service assembly for the isolated application.

Display-history providers remain available through StockKlineService's legacy
display path. Current-review use stays blocked until both trusted stock-level
expected bars and an authorized, exact-range/paginated provider contract are
available. Do not turn an adapter's existence into a claim of data capability.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from data_store.bar_timeline_adapter import StockBarTimelineAdapter
from webui.services.capture_kline_service import StockKlineService


def build_default_stock_kline_service(
    data_dir: str | Path,
    *,
    quote_provider: Callable[[list], dict] | None = None,
    calendar_repository: Any = None,
    suspension_repository: Any = None,
    watermark_repository: Any = None,
    range_fetcher: Callable[..., Any] | None = None,
    range_provider_capability: Any = None,
) -> StockKlineService:
    """Build the application service with conservative default evidence.

    The current repositories do not expose a security-level point-in-time
    intraday timeline. Sina's ``scale``/``datalen`` and efinance's date-range
    helper also lack a verified exact-key pagination/adjustment contract here.
    Consequently no trusted timeline or range capability is injected by
    default; ``current_review`` fails closed before cache or provider access.
    """
    timeline = StockBarTimelineAdapter(
        calendar_repository=calendar_repository,
        suspension_repository=suspension_repository,
        watermark_repository=watermark_repository,
    )
    service = StockKlineService(
        Path(data_dir),
        bar_timeline_provider=timeline,
        # Explicitly injected provider contracts are allowed to serve ranges,
        # but StockKlineService still checks W0 rights before cache/network use.
        # No provider is silently selected from the legacy display adapters.
        range_fetcher=range_fetcher,
        range_provider_capability=range_provider_capability,
    )
    if quote_provider is not None:
        service.set_quote_provider(quote_provider)
    return service
