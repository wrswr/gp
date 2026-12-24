import sqlite3

from analysis import mine_sweeper


def test_resolve_stock_names_uses_indexed_requested_codes_only(tmp_path, monkeypatch):
    db_path = tmp_path / "names.sqlite"
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE market_flow_daily (ts_code TEXT, name TEXT, trade_date TEXT)")
    conn.execute("CREATE INDEX idx_market_flow_code_date ON market_flow_daily(ts_code, trade_date)")
    conn.executemany(
        "INSERT INTO market_flow_daily(ts_code, name, trade_date) VALUES (?, ?, ?)",
        [
            ("000001.SZ", "平安银行", "2026-12-22"),
            ("600000.SH", "浦发银行", "2026-12-22"),
            ("300001.SZ", "无关标的", "2026-12-22"),
        ],
    )
    conn.commit()
    conn.close()

    statements = []
    real_connect = sqlite3.connect

    class TrackingConnection:
        def __init__(self, path):
            self.inner = real_connect(path)

        def execute(self, sql, params=()):
            statements.append(sql)
            return self.inner.execute(sql, params)

        def close(self):
            self.inner.close()

    monkeypatch.setattr(mine_sweeper, "_NAME_CACHE", {})
    monkeypatch.setattr(
        mine_sweeper,
        "_read_connect",
        lambda path: TrackingConnection(path),
    )

    assert mine_sweeper.resolve_stock_names(
        ["000001.SZ", "600000"], db_path=db_path
    ) == {"000001": "平安银行", "600000": "浦发银行"}

    source_selects = [
        sql.lower() for sql in statements
        if "from \"market_flow_daily\"" in sql.lower()
    ]
    assert source_selects
    assert all(" in (" in sql for sql in source_selects)
    assert all("select distinct" not in sql for sql in source_selects)

