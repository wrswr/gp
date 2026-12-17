"""Isolated risk-evidence tests; all records are synthetic."""
import sqlite3

from analysis.mine_sweeper import evaluate_stock_mines
from analysis.risk_opportunity_engine import momentum_chase_risk, score_stock_risk
from data_store.stock_related_news_repo import _archive_news_input_version


def test_rising_closes_are_not_limit_up_evidence():
    chase, _ = momentum_chase_risk(.6, 0, 0, 5, 15)
    assert chase == 30  # ordinary rising closes may be a chase clue
    risk = score_stock_risk({"rsi": 50, "limit_up_streak": 5, "limit_up_streak_status": "unknown"})
    assert not any(f["name"] == "连续涨停板高位" for f in risk["factors"])
    verified = score_stock_risk({"rsi": 50, "limit_up_streak": 2, "limit_up_streak_status": "available"})
    assert any(f["name"] == "连续涨停板高位" for f in verified["factors"])


def test_mines_use_exact_receipt_and_news_version_cutoff(tmp_path):
    db = tmp_path / "pit.sqlite"
    with sqlite3.connect(db) as conn:
        conn.executescript("""
          CREATE TABLE daily_basic(ts_code TEXT, trade_date TEXT, pe_ttm REAL, pb REAL, received_at TEXT);
          CREATE TABLE stock_related_news(code TEXT);
          CREATE TABLE stock_related_news_version(code TEXT,event_id TEXT,version_sha256 TEXT,item_json TEXT,
            first_received_at TEXT,last_received_at TEXT, PRIMARY KEY(code,event_id,version_sha256));
        """)
        conn.executemany("INSERT INTO daily_basic VALUES(?,?,?,?,?)", [
            ("600460.SH", "20261214", 10, -1, "2026-12-14T17:00:00.000001+08:00"),
            ("600460.SH", "20261213", 10, 2, "2026-12-14T08:59:00Z"),
        ])
        for event, title, published, received in [
            ("early", "普通公告", "2026-12-14T16:00:00+08:00", "2026-12-14T16:01:00+08:00"),
            ("late", "立案调查", "2026-12-14T16:30:00+08:00", "2026-12-14T17:00:00.000001+08:00"),
            ("future", "财务造假", "2026-12-14T18:00:00+08:00", "2026-12-14T16:00:00+08:00"),
        ]:
            _archive_news_input_version(conn, "600460", event, {"title":title, "published_at":published,
                "source":"fixture", "url":"https://example.invalid/"+event}, received)
    before = evaluate_stock_mines("600460", name="测试", db_path=db, as_of_date="2026-12-14",
                                  observation_cutoff_at="2026-12-14T17:00:00+08:00")
    assert before["metrics"]["pb"] == 2
    assert before["metrics"]["news_evidence_status"] == "available"
    assert "negative_net_assets" not in before["flags"] and "severe_news_90d" not in before["flags"]
    after = evaluate_stock_mines("600460", name="测试", db_path=db, as_of_date="2026-12-14",
                                 observation_cutoff_at="2026-12-14T17:00:00.000002+08:00")
    assert "negative_net_assets" in after["flags"] and "severe_news_90d" in after["flags"]
    assert not any("财务造假" in reason for reason in after["blocked_reasons"])
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE daily_basic SET pb='invalid' WHERE trade_date='20261214'")
    invalid = evaluate_stock_mines("600460", name="测试", db_path=db, as_of_date="2026-12-14",
                                   observation_cutoff_at="2026-12-14T17:00:00.000002+08:00")
    assert invalid["metrics"]["financial_evidence_status"] == "unavailable"
