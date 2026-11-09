import datetime as dt

from analysis.intraday_entry_review import analyze_intraday_entry


def _bar(stamp, open_, high, low, close, volume):
    return {
        "date": stamp,
        "open": open_,
        "high": high,
        "low": low,
        "close": close,
        "volume": volume,
    }


def test_unvalidated_bullish_pattern_is_observation_only():
    records = []
    for day in ("2026-10-15", "2026-10-16", "2026-10-19"):
        records.append(_bar(f"{day} 10:00:00", 10.0, 10.1, 9.9, 10.0, 100))
        records.append(_bar(f"{day} 15:00:00", 10.0, 10.1, 9.9, 10.0, 100))

    for index, stamp in enumerate(("09:30", "09:35", "09:40", "09:45", "09:50", "09:55")):
        records.append(_bar(f"2026-10-20 {stamp}:00", 10.1, 10.2, 10.0, 10.15, 100))
    records.append(_bar("2026-10-20 10:00:00", 10.2, 10.5, 10.35, 10.45, 150))

    result = analyze_intraday_entry(
        records,
        now=dt.datetime.fromisoformat("2026-10-20T10:06:00+08:00"),
    )

    assert result["pattern_state"] == "candidate"
    assert result["state"] == "watch"
    assert result["entry_signal_validated"] is False
    assert result["entry_actionable"] is False
    assert result["trade_levels"]["entry_triggered"] is False
    assert result["trade_levels"]["stop_reference"] is None
    assert result["trade_levels"]["target_reference"] is None
    assert result["trade_levels"]["exit_signal"] is False
    assert any("不构成买入信号" in risk for risk in result["risks"])


def test_insufficient_data_fails_closed_with_no_actionable_signal():
    result = analyze_intraday_entry(
        [],
        now=dt.datetime.fromisoformat("2026-10-20T10:06:00+08:00"),
    )

    assert result["state"] == "data_insufficient"
    assert result["entry_signal_validated"] is False
    assert result["entry_actionable"] is False
