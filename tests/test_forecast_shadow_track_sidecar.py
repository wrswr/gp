from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import json
import sqlite3

from analysis import forecast_track_service as tracks
from analysis.forecast_shadow_experiment import VARIANTS


def _fixture_bars():
    # Synthetic values are isolated test fixtures; this test makes no market-data claim.
    start = date(2026, 10, 1)
    rows = []
    for index in range(25):
        day = start + timedelta(days=index)
        close = 100.0 - index * 0.45
        rows.append({"date": day.isoformat(), "open": close, "high": close + 0.8,
                     "low": close - 0.8, "close": close, "volume": 1000.0})
    return rows


def _isolated_db(monkeypatch, tmp_path):
    path = tmp_path / "forecast-shadow.sqlite"
    monkeypatch.setattr(tracks, "_resolve_db_path", lambda: path)
    monkeypatch.setattr(tracks, "_is_before_next_open", lambda _anchor, _has_next: True)
    monkeypatch.setattr(tracks, "_is_current_shadow_freeze_window", lambda _anchor: True)
    monkeypatch.setattr(tracks, "_load_research_context", lambda _conn, _code, _anchor: {
        "market_depressed": True, "market_label": "test-only",
        "catalyst_boost": 0.01, "external_boost": 0.005,
    })
    return tracks._connect()


def test_frozen_track_and_shadow_sidecar_are_read_back_and_hash_bound(monkeypatch, tmp_path):
    conn = _isolated_db(monkeypatch, tmp_path)
    bars = _fixture_bars()
    try:
        frozen = tracks.ensure_frozen_forecast(conn, "600460", bars, bars[-1]["date"])
        assert frozen is not None
        sidecar = conn.execute(
            """SELECT run_id,production_forecast_sha256,report_json,report_sha256
               FROM stock_forecast_shadow_v2 WHERE code=? AND anchor_date=?""",
            ("600460", frozen["anchor_date"]),
        ).fetchone()
        assert sidecar is not None
        review = tracks._load_shadow_review(conn, "600460", frozen["anchor_date"], frozen)
        assert review["status"] == "computed"
        assert review["run_id"] == sidecar["run_id"]
        assert review["paired_outcome_denominator"] == 0
        report = json.loads(sidecar["report_json"])
        assert report["production_forecast_sha256"] == sidecar["production_forecast_sha256"]
        assert set(report["variants"]) == set(VARIANTS)
        changed = {**frozen, "target_1d": float(frozen["target_1d"]) + 0.01}
        assert tracks._load_shadow_review(conn, "600460", frozen["anchor_date"], changed)["status"] == "invalid"

        def should_not_recompute(**_kwargs):
            raise AssertionError("valid same-input shadow row should be reused")

        monkeypatch.setattr("analysis.forecast_shadow_experiment.run_five_pillar_shadow_ablation", should_not_recompute)
        again = tracks.ensure_frozen_forecast(conn, "600460", bars, bars[-1]["date"])
        assert again["target_1d"] == frozen["target_1d"]
    finally:
        conn.close()


def test_shadow_failure_records_redacted_reason_and_does_not_change_production_forecast(
    monkeypatch, tmp_path,
):
    conn = _isolated_db(monkeypatch, tmp_path)
    bars = _fixture_bars()
    expected = tracks.compute_composite_3d_forecast(bars, code="600460", research_ctx={
        "market_depressed": True, "market_label": "test-only",
        "catalyst_boost": 0.01, "external_boost": 0.005,
    })

    def fail_shadow(**_kwargs):
        raise ValueError("private provider details must not be persisted")

    monkeypatch.setattr("analysis.forecast_shadow_experiment.run_five_pillar_shadow_ablation", fail_shadow)
    try:
        frozen = tracks.ensure_frozen_forecast(conn, "600460", bars, bars[-1]["date"])
        assert frozen is not None
        assert all(frozen[key] == expected[key] for key in (
            "anchor_date", "direction", "anchor_close", "target_1d", "target_2d", "target_3d",
        ))
        receipt = conn.execute(
            "SELECT reason_code FROM stock_forecast_shadow_v2_failures WHERE code=? AND anchor_date=?",
            ("600460", frozen["anchor_date"]),
        ).fetchone()
        assert receipt["reason_code"] == "shadow_input_invalid"
        review = tracks._load_shadow_review(conn, "600460", frozen["anchor_date"], frozen)
        assert review == {"status": "failed", "momentum_comparable": False,
                          "reason": "shadow_input_invalid"}
        assert "private provider details" not in json.dumps(dict(receipt))
    finally:
        conn.close()


def test_three_day_and_history_response_expose_distinct_five_pillar_sidecar(monkeypatch, tmp_path):
    conn = _isolated_db(monkeypatch, tmp_path)
    conn.close()
    bars = _fixture_bars()
    monkeypatch.setattr(tracks, "_load_daily_bars", lambda _conn, _code, limit=120: bars[-limit:])
    monkeypatch.setattr("analysis.mine_sweeper.resolve_stock_names", lambda codes: {code: "测试样本" for code in codes})
    payload = tracks.get_stock_forecast_track("600460", days=15)
    assert payload["success"] is True
    assert payload["three_day"]["shadow_review"]["status"] == "computed"
    assert payload["three_day"]["shadow_performance_review"]["status"] == "insufficient_evidence"
    predictions = payload["history_track"]["predictions"]
    assert predictions
    assert predictions[-1]["shadow_review"]["status"] == "computed"
    assert predictions[-1]["shadow_review"]["paired_outcome_denominator"] == 0

    extended = list(bars)
    last_day = date.fromisoformat(extended[-1]["date"])
    for offset in range(1, 4):
        close = float(extended[-1]["close"]) + offset * 0.2
        extended.append({"date": (last_day + timedelta(days=offset)).isoformat(),
                         "open": close, "high": close + 0.5, "low": close - 0.5,
                         "close": close, "volume": 1100.0})
    monkeypatch.setattr(tracks, "_load_daily_bars", lambda _conn, _code, limit=120: extended[-limit:])
    matured_payload = tracks.get_stock_forecast_track("600460", days=15)
    review = matured_payload["history_track"]["five_pillar_shadow_review"]
    assert review["requested_denominator"] == 6
    assert review["valid_pair_denominator"] == 0
    assert review["unpaired_reason_counts"] == {
        "label_unmatured": 3,
        "shadow_input_source_lineage_unverified": 3,
    }


def test_get_stock_forecast_track_resolves_default_name_database_path(monkeypatch, tmp_path):
    conn = _isolated_db(monkeypatch, tmp_path)
    database = tracks._resolve_db_path()
    conn.execute("CREATE TABLE market_flow_daily (ts_code TEXT, name TEXT)")
    conn.execute("INSERT INTO market_flow_daily VALUES ('600460.SH', '测试名称路径')")
    conn.commit()
    conn.close()
    monkeypatch.setenv("KRONOS_SQLITE_PATH", str(database))
    monkeypatch.delenv("KRONOS_DATA_DIR", raising=False)
    monkeypatch.delenv("LUMO_DB_PATH", raising=False)
    bars = _fixture_bars()
    monkeypatch.setattr(tracks, "_load_daily_bars", lambda _conn, _code, limit=120: bars[-limit:])

    payload = tracks.get_stock_forecast_track("600460", days=15)

    assert payload["success"] is True
    assert payload["name"] == "测试名称路径"
    assert payload["three_day"]["targets"]


def test_non_live_or_historical_freeze_does_not_backfill_shadow_sidecar(monkeypatch, tmp_path):
    conn = _isolated_db(monkeypatch, tmp_path)
    monkeypatch.setattr(tracks, "_is_current_shadow_freeze_window", lambda _anchor: False)
    try:
        frozen = tracks.ensure_frozen_forecast(conn, "600460", _fixture_bars(), "2026-10-25")
        assert frozen is not None
        assert conn.execute("SELECT COUNT(*) FROM stock_forecast_shadow_v2").fetchone()[0] == 0
        review = tracks._load_shadow_review(conn, "600460", frozen["anchor_date"], frozen)
        assert review["status"] == "not_recorded_at_freeze"
        assert review["momentum_comparable"] is False
    finally:
        conn.close()


def test_get_track_scores_only_matching_verified_qfq_input_and_outcomes(monkeypatch, tmp_path):
    conn = _isolated_db(monkeypatch, tmp_path)
    conn.close()
    bars = _fixture_bars()
    current_bars = list(bars)
    frozen_anchors = set()
    mismatch_outcome_contract = False

    def verified_read(_code, start, end, *, as_of=None):
        selected = [row for row in current_bars if start <= row["date"] <= end]
        basis_anchor = start if start in frozen_anchors else end
        contract_id = f"contract-{basis_anchor}"
        if mismatch_outcome_contract and start in frozen_anchors:
            contract_id = f"mismatch-{basis_anchor}"
        received_at = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
        refs = [{"code": "600460", "source": "test_qfq_provider", "trade_date": row["date"],
                 "batch_id": f"batch-{row['date']}", "payload_sha256": "a" * 64,
                 "received_at": received_at} for row in selected]
        return {
            "status": "verified", "reason": None, "code": "600460",
            "source": "test_qfq_provider", "price_adjustment": "qfq",
            "adjustment_anchor_date": basis_anchor,
            "basis_reference": f"front_adjusted_as_of_{basis_anchor}",
            "adjustment_contract_id": contract_id, "observation_refs": refs,
            "records": [dict(row) for row in selected],
            "cutoff_at": (as_of or datetime.now(timezone.utc)).isoformat(),
            "adjustment_contract": {
                "source": "test_qfq_provider", "adjustment_mode": "qfq",
                "basis_reference_status": "known",
                "basis_reference": f"front_adjusted_as_of_{basis_anchor}",
                "parameters": {"adjustment_anchor_date": basis_anchor,
                               "included_completed_session": basis_anchor},
            },
        }

    monkeypatch.setattr(tracks, "_read_verified_qfq_range", verified_read)
    monkeypatch.setattr(tracks, "_load_daily_bars", lambda _conn, _code, limit=120: current_bars[-limit:])
    monkeypatch.setattr("analysis.mine_sweeper.resolve_stock_names", lambda codes: {code: "测试样本" for code in codes})
    first = tracks.get_stock_forecast_track("600460", days=15)
    anchor = first["three_day"]["anchor_date"]
    assert first["three_day"]["shadow_review"]["source_provenance_status"] == "verified_qfq_observation_batches"
    frozen_anchors.add(anchor)

    last_day = date.fromisoformat(current_bars[-1]["date"])
    for offset in range(1, 4):
        close = float(current_bars[-1]["close"]) + offset * 0.2
        current_bars.append({"date": (last_day + timedelta(days=offset)).isoformat(),
                             "open": close, "high": close + 0.5, "low": close - 0.5,
                             "close": close, "volume": 1100.0})
    paired = tracks.get_stock_forecast_track("600460", days=15)["history_track"]["five_pillar_shadow_review"]
    assert paired["valid_pair_denominator"] == 3
    assert paired["unpaired_reason_counts"] == {"label_unmatured": 3}
    assert paired["variants_share_exact_denominator"] is True
    assert {item["paired_denominator"] for item in paired["variant_metrics_same_pairs"].values()} == {3}
    proposal = paired["proposal_5_6_reference_paired_review"]
    assert proposal["valid_pair_denominator"] == 3
    assert proposal["variants_share_exact_denominator"] is True
    assert set(proposal["variant_metrics_same_pairs"]) == {"current", "proposal_5_6_reference"}
    assert {item["paired_denominator"] for item in proposal["variant_metrics_same_pairs"].values()} == {3}
    mismatch_outcome_contract = True
    rejected = tracks.get_stock_forecast_track("600460", days=15)["history_track"]["five_pillar_shadow_review"]
    assert rejected["valid_pair_denominator"] == 0
    assert rejected["unpaired_reason_counts"]["outcome_adjustment_contract_mismatch"] == 3


def test_track_review_uses_shared_15pp_neutral_band_for_three_day_and_history(monkeypatch, tmp_path):
    for actual_change_pct, expected_hit in ((1.5, True), (-1.5, True), (1.5001, False), (-1.5001, False)):
        path = tmp_path / f"neutral-{actual_change_pct}.sqlite"

        def connect():
            conn = sqlite3.connect(path)
            conn.row_factory = sqlite3.Row
            return conn

        conn = connect()
        conn.execute("""CREATE TABLE stock_forecast_tracks (
            code TEXT, anchor_date TEXT, created_at TEXT, direction TEXT,
            anchor_close REAL, target_1d REAL, target_2d REAL, target_3d REAL
        )""")
        conn.execute("INSERT INTO stock_forecast_tracks VALUES (?,?,?,?,?,?,?,?)",
                     ("600460", "2026-12-22", "2026-12-22T15:10:00+08:00",
                      "震荡", 10.0, 10.0, 10.0, 10.0))
        conn.commit()
        conn.close()
        monkeypatch.setattr(tracks, "_connect", connect)
        monkeypatch.setattr(tracks, "_load_daily_bars", lambda _conn, _code, limit=120: [
            {"date": "2026-12-21", "open": 10.0, "high": 10.1, "low": 9.9, "close": 10.0, "volume": 1000.0},
            {"date": "2026-12-22", "open": 10.0, "high": 10.1, "low": 9.9, "close": 10.0, "volume": 1000.0},
            {"date": "2026-12-23", "open": 10.0, "high": 10.2, "low": 9.8,
             "close": 10.0 * (1.0 + actual_change_pct / 100.0), "volume": 1000.0},
        ])
        monkeypatch.setattr(tracks, "ensure_frozen_forecast", lambda *_args, **_kwargs: {
            "anchor_date": "2026-12-22", "created_at": "2026-12-22T15:10:00+08:00",
            "direction": "震荡", "anchor_close": 10.0, "target_1d": 10.0,
            "target_2d": 10.0, "target_3d": 10.0, "support_price": 9.8,
            "resistance_price": 10.2, "summary": "isolated test fixture",
        })
        monkeypatch.setattr(tracks, "_forecast_target_sessions", lambda _anchor, _n: [
            {"date": "2026-12-23", "resolution": "confirmed"},
            {"date": "2026-12-24", "resolution": "confirmed"},
            {"date": "2026-12-25", "resolution": "confirmed"},
        ])
        monkeypatch.setattr(tracks, "_load_shadow_review", lambda *_args, **_kwargs: {
            "status": "computed", "momentum_comparable": True,
            "five_session_momentum_input_pp": 2.0,
        })
        monkeypatch.setattr(tracks, "_build_track_shadow_pair_reviews", lambda *_args: ({}, {}))
        monkeypatch.setattr("analysis.mine_sweeper.resolve_stock_names", lambda _codes: {})

        result = tracks.get_stock_forecast_track("600460", anchor_date="2026-12-22")

        assert result["success"] is True
        assert result["three_day"]["targets"][0]["hit"] is expected_hit
        stats = result["history_track"]["stats"]
        assert stats["neutral_band_abs_pct"] == 1.5
        assert stats["hit_count"] == int(expected_hit)
        assert stats["momentum_5d_baseline_denominator"] == stats[
            "directional_denominator_excluding_actual_neutral"
        ]
        assert stats["random_baseline_theoretical_hit_rate_pct"] == 50.0

def test_local_qfq_reader_requires_same_code_day_batch_hash_and_known_basis(monkeypatch):
    import pandas as pd

    bars = _fixture_bars()[:2]
    anchor = bars[-1]["date"]
    received_at = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    refs = {
        row["date"]: {"code": "600460", "source": "qfq_test_provider",
                      "trade_date": row["date"], "batch_id": f"batch-{row['date']}",
                      "payload_sha256": "b" * 64, "received_at": received_at}
        for row in bars
    }
    contract = {
        "source": "qfq_test_provider", "adjustment_mode": "qfq",
        "basis_reference_status": "known", "basis_reference": f"front_adjusted_as_of_{anchor}",
        "parameters": {"adjustment_anchor_date": anchor,
                       "included_completed_session": anchor},
        "_basis_trust": "verified_qfq_contract", "_adjustment_contract_id": "contract-test",
        "_observation_ref_by_trade_date": refs,
    }

    def get_daily(*_args, **_kwargs):
        frame = pd.DataFrame([{"timestamps": row["date"], "open": row["open"],
                               "high": row["high"], "low": row["low"],
                               "close": row["close"], "volume": row["volume"]}
                              for row in bars])
        return frame, {"coverage_status": "complete", "missing_session_count": 0,
                       "unresolved_ranges": [], "data_stale": False,
                       "adjustment_contract": contract}

    monkeypatch.setattr("data_store.market_data_service.get_daily", get_daily)
    evidence = tracks._read_verified_qfq_range(
        "600460", bars[0]["date"], anchor,
        as_of=datetime.now(timezone.utc),
    )
    assert evidence["status"] == "verified"
    assert evidence["adjustment_contract_id"] == "contract-test"
    assert len(evidence["observation_refs"]) == 2

    refs[bars[0]["date"]]["trade_date"] = "600460"
    rejected = tracks._read_verified_qfq_range(
        "600460", bars[0]["date"], anchor,
        as_of=datetime.now(timezone.utc),
    )
    assert rejected == {"status": "unavailable", "reason": "qfq_exact_daily_observation_ref_missing"}


def test_pair_review_exception_does_not_break_legacy_track_payload(monkeypatch, tmp_path):
    conn = _isolated_db(monkeypatch, tmp_path)
    conn.close()
    bars = _fixture_bars()
    monkeypatch.setattr(tracks, "_load_daily_bars", lambda _conn, _code, limit=120: bars[-limit:])
    monkeypatch.setattr("analysis.mine_sweeper.resolve_stock_names", lambda codes: {code: "测试样本" for code in codes})

    def fail_review(*_args, **_kwargs):
        raise RuntimeError("test-only failure")

    monkeypatch.setattr(tracks, "_build_track_shadow_pair_reviews", fail_review)
    payload = tracks.get_stock_forecast_track("600460", days=15)
    assert payload["success"] is True
    assert payload["three_day"]["targets"]
    assert payload["three_day"]["shadow_performance_review"]["valid_pair_denominator"] == 0
    assert payload["history_track"]["five_pillar_shadow_review"]["unpaired_reason_counts"] == {
        "shadow_review_compute_failed": 3,
    }


def test_pair_review_uses_exact_calendar_targets_and_rejects_gaps_or_close_mismatch(monkeypatch):
    anchor = "2026-10-26"
    sessions = [
        {"date": "2026-10-27", "resolution": "confirmed_open"},
        {"date": "2026-10-28", "resolution": "confirmed_open"},
        {"date": "2026-10-29", "resolution": "confirmed_open"},
    ]
    monkeypatch.setattr(tracks, "_forecast_target_sessions", lambda _anchor, _count=3: sessions)

    def review_payload():
        return {
            "status": "computed",
            "source_provenance_status": "verified_qfq_observation_batches",
            "source_adjustment_contract_id": "contract-2026-10-26",
            "input_adjustment_contract": {
                "source": "qfq_test_provider", "basis_reference": f"front_adjusted_as_of_{anchor}",
                "parameters": {"adjustment_anchor_date": anchor},
            },
            "variants": {variant: {"point_returns_pp": {"1": 0.2, "2": 0.3, "3": 0.4}}
                         for variant in VARIANTS},
        }

    full_page = [
        {"date": anchor, "close": 100.0},
        {"date": "2026-10-27", "close": 101.0},
        {"date": "2026-10-28", "close": 102.0},
        {"date": "2026-10-29", "close": 103.0},
    ]

    def evidence_reader(_code, start, end, *, as_of=None):
        by_day = {row["date"]: row for row in full_page}
        selected = [dict(by_day[day]) for day in [start, *[item["date"] for item in sessions]]
                    if day <= end and day in by_day]
        return {
            "status": "verified", "source": "qfq_test_provider",
            "adjustment_contract_id": "contract-2026-10-26",
            "basis_reference": f"front_adjusted_as_of_{anchor}",
            "adjustment_anchor_date": anchor, "records": selected,
        }

    monkeypatch.setattr(tracks, "_read_verified_qfq_range", evidence_reader)
    prediction = {"anchor_date": anchor, "anchor_close": 100.0,
                  "shadow_review": review_payload()}

    # The page is missing T+2 while still containing T+3. T+3 must not be
    # shifted into the T+2 label or counted after the gap.
    gap_page = [full_page[0], full_page[1], full_page[3]]
    gap_review, _ = tracks._build_track_shadow_pair_reviews(
        "600460", [prediction], gap_page, {}, anchor,
    )
    assert gap_review["valid_pair_denominator"] == 1
    assert gap_review["unpaired_reason_counts"] == {
        "prior_target_session_bar_missing": 1,
        "target_session_page_bar_missing": 1,
    }

    # Even if the page contains all targets, a missing verified QFQ session
    # cannot be skipped when scoring the later horizon.
    def qfq_gap_reader(_code, start, end, *, as_of=None):
        result = evidence_reader(_code, start, end, as_of=as_of)
        result["records"] = [row for row in result["records"] if row["date"] != "2026-10-28"]
        return result

    monkeypatch.setattr(tracks, "_read_verified_qfq_range", qfq_gap_reader)
    source_gap_review, _ = tracks._build_track_shadow_pair_reviews(
        "600460", [prediction], full_page, {}, anchor,
    )
    assert source_gap_review["valid_pair_denominator"] == 1
    assert source_gap_review["unpaired_reason_counts"] == {
        "outcome_prior_session_bar_missing": 2,
    }

    # A source-verified close that disagrees with the page close is not scored.
    def mismatched_close_reader(_code, start, end, *, as_of=None):
        result = evidence_reader(_code, start, end, as_of=as_of)
        for row in result["records"]:
            if row["date"] == "2026-10-27":
                row["close"] = 99.0
        return result

    monkeypatch.setattr(tracks, "_read_verified_qfq_range", mismatched_close_reader)
    close_mismatch_review, _ = tracks._build_track_shadow_pair_reviews(
        "600460", [prediction], full_page, {}, anchor,
    )
    assert close_mismatch_review["valid_pair_denominator"] == 2
    assert close_mismatch_review["unpaired_reason_counts"] == {
        "verified_outcome_close_does_not_match_page": 1,
    }
