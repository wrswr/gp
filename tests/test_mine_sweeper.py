import sqlite3
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from analysis.mine_sweeper import (
    add_to_blacklist,
    evaluate_batch_mines,
    evaluate_stock_mines,
    list_blacklist,
    remove_from_blacklist,
)


def _setup_test_db(path: Path) -> None:
    conn = sqlite3.connect(str(path))
    conn.executescript(
        """
        CREATE TABLE ohlcv (
            code TEXT, frequency TEXT, ts TEXT, open REAL, high REAL, low REAL, close REAL, volume REAL, amount REAL
        );
        CREATE TABLE daily_basic (
            ts_code TEXT, trade_date TEXT, pe_ttm REAL, pb REAL
        );
        CREATE TABLE stock_related_news (
            id INTEGER PRIMARY KEY, code TEXT, title TEXT, published_at TEXT
        );
        """
    )
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    # 000001: healthy liquid stock
    for i in range(1, 21):
        conn.execute(
            "INSERT INTO ohlcv VALUES (?, '1d', ?, 10, 11, 9.8, 10.5, 5000000, 120000000)",
            ("000001", f"2026-11-{i:02d}"),
        )
    conn.execute("INSERT INTO daily_basic VALUES ('000001.SZ', '20261211', 12.5, 1.2)")

    # 600001: low price (< 3.0) + zombie liquidity (< 5000万)
    for i in range(1, 21):
        conn.execute(
            "INSERT INTO ohlcv VALUES (?, '1d', ?, 2.2, 2.3, 2.1, 2.15, 500000, 18000000)",
            ("600001", f"2026-11-{i:02d}"),
        )

    # 600002: negative PB + severe news (立案调查)
    for i in range(1, 21):
        conn.execute(
            "INSERT INTO ohlcv VALUES (?, '1d', ?, 8.0, 8.2, 7.8, 8.0, 3000000, 90000000)",
            ("600002", f"2026-11-{i:02d}"),
        )
    conn.execute("INSERT INTO daily_basic VALUES ('600002.SH', '20261211', -15.4, -0.8)")
    conn.execute(
        "INSERT INTO stock_related_news (code, title, published_at) VALUES ('600002', '关于收到中国证监会立案告知书的公告', ?)",
        (today,),
    )
    conn.commit()
    conn.close()


def test_mine_sweeper_rules_and_blacklist():
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "test.sqlite"
        _setup_test_db(db)

        r_clean = evaluate_stock_mines("000001", name="平安银行", db_path=db)
        assert r_clean["blocked"] is False
        assert r_clean["severity"] == "warning"
        assert any("解禁供给未知" in reason for reason in r_clean["warning_reasons"])

        r_junk = evaluate_stock_mines("600001", name="低价僵尸", db_path=db)
        assert r_junk["blocked"] is True
        assert "low_price_lt_3" in r_junk["flags"]
        assert "low_liquidity_20d" in r_junk["flags"]

        r_fraud = evaluate_stock_mines("600002", name="造假公司", db_path=db)
        assert r_fraud["blocked"] is True
        assert "negative_net_assets" in r_fraud["flags"]
        assert "severe_news_90d" in r_fraud["flags"]
        assert "ttm_loss" in r_fraud["flags"]

        # Manual blacklist add / evaluate / remove
        added = add_to_blacklist("000001", name="平安银行", reason="主观拉黑测试", db_path=db)
        assert added["code"] == "000001"
        assert len(list_blacklist(db)) == 1

        r_bl = evaluate_stock_mines("000001", db_path=db)
        assert r_bl["blocked"] is True
        assert "manual_blacklist" in r_bl["flags"]

        batch = evaluate_batch_mines(["000001", "600001", "600002"], db_path=db)
        assert batch["blocked_count"] == 3

        assert remove_from_blacklist("000001", db_path=db) is True
        assert len(list_blacklist(db)) == 0
        assert evaluate_stock_mines("000001", db_path=db)["blocked"] is False


def test_unlock_snapshot_date_must_match_evaluated_bar_date():
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "test.sqlite"
        _setup_test_db(db)
        result = evaluate_stock_mines(
            "000001",
            bars=[{
                "date": "2026-11-19", "open": 10.0, "high": 11.0,
                "low": 9.8, "close": 10.5, "volume": 5_000_000,
                "amount": 120_000_000,
            }],
            name="平安银行", db_path=db, as_of_date="2026-11-20",
            observation_cutoff_at="2026-11-20T07:30:00Z",
        )
        assert result["metrics"]["unlock_supply_status"] == "unavailable"
        assert result["metrics"]["unlock_supply_reason"] == "unlock_as_of_date_mismatch_with_price_bars"
        assert result["severity"] == "warning"
