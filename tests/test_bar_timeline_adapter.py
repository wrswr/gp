from data_store.bar_timeline_adapter import StockBarTimelineAdapter


class _Calendar:
    def __init__(self, result):
        self.result = result

    def resolve_stock_bar_timeline(self, **_kwargs):
        return self.result


def _adapter(result):
    return StockBarTimelineAdapter(
        calendar_repository=_Calendar(result),
        suspension_repository=object(),
        watermark_repository=object(),
    )


def test_adapter_requires_point_in_time_watermark():
    result = {
        "trusted": True,
        "source": "fixture-calendar",
        "version": "v1",
        "keys": ["2026-10-24 10:00:00"],
    }
    resolution = _adapter(result).resolve("600000", "5m", 10)
    assert resolution.state == "unknown"
    assert "as_of" in resolution.reason


def test_adapter_rejects_key_after_watermark():
    result = {
        "trusted": True,
        "source": "fixture-calendar",
        "version": "v1",
        "as_of": "2026-10-24 10:00:00+08:00",
        "keys": ["2026-10-24 10:05:00"],
    }
    resolution = _adapter(result).resolve("600000", "5m", 10)
    assert resolution.state == "unknown"
    assert "晚于 as_of" in resolution.reason


def test_adapter_returns_normalized_watermark_with_trusted_timeline():
    result = {
        "trusted": True,
        "source": "fixture-calendar",
        "version": "v1",
        "as_of": "2026-10-24T10:00:00+08:00",
        "keys": ["2026-10-24T10:00:00+08:00"],
    }
    adapter = _adapter(result)
    resolution = adapter.resolve("600000", "5m", 10)
    timeline = adapter("600000", "5m", 10)
    assert resolution.state == "trusted"
    assert resolution.as_of == "2026-10-24 10:00:00"
    assert timeline is not None
    assert timeline.as_of == resolution.as_of
