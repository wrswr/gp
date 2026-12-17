"""Read-only projection for stock-review displays of legacy snapshots.

The stored record remains intact for audit. Only explicitly identified external
judgment fields are removed; local forecasts and independent research stay.
"""

_EXTERNAL_JUDGMENT_FIELDS = frozenset({
    "llm_analysis", "llm_predicted_kline", "llm_prediction", "ai_analysis",
    "ai_brief", "ai_news_events", "ai_predicted_kline", "ai_prediction",
    "ai_action_plan", "ai_stance",
})


def review_display_copy(value):
    """Copy JSON-shaped review data without replaying legacy AI judgments."""
    if isinstance(value, dict):
        return {key: review_display_copy(item) for key, item in value.items()
                if key not in _EXTERNAL_JUDGMENT_FIELDS}
    if isinstance(value, list):
        return [review_display_copy(item) for item in value]
    return value
