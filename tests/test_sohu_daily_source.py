import pytest

from data_store.sohu_daily_source import parse_sohu_his_hq_payload


def _payload(*, amount="119406.03"):
    return [{
        "status": 0,
        "code": "cn_600460",
        "hq": [[
            "2026-12-02", "24.11", "24.14", "0.24", "1.00%",
            "23.80", "24.45", "493997", amount, "2.97%", "263.00",
        ]],
    }]


def test_sohu_his_hq_converts_and_validates_canonical_units():
    frame = parse_sohu_his_hq_payload(
        _payload(), "600460", "20261202", "20261202",
    )

    assert len(frame) == 1
    row = frame.iloc[0]
    assert row["timestamps"] == "2026-12-02 00:00:00"
    assert row["open"] == 24.11
    assert row["high"] == 24.45
    assert row["low"] == 23.80
    assert row["close"] == 24.14
    assert row["volume"] == 49_399_700
    assert row["amount"] == 1_194_060_300


def test_sohu_his_hq_rejects_amount_volume_unit_changes():
    with pytest.raises(ValueError, match="amount_volume_unit_mismatch"):
        parse_sohu_his_hq_payload(
            _payload(amount="119.40"), "600460", "20261202", "20261202",
        )


def test_sohu_his_hq_rejects_duplicate_sessions():
    payload = _payload()
    payload[0]["hq"].append(payload[0]["hq"][0])
    with pytest.raises(ValueError, match="duplicate_trade_date"):
        parse_sohu_his_hq_payload(
            payload, "600460", "20261202", "20261202",
        )
