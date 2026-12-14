"""Non-trading-day review targets retain their market-bar anchor."""
from types import SimpleNamespace

import pytest

from research.knowledge_graph.contracts import sha256_json
from research.knowledge_graph.labels import build_label, target_anchor_day
from research.knowledge_graph.service import KnowledgeGraphResearchService
from tests.test_knowledge_graph_t5_labels_evaluation import _bar, _snapshot


def test_sunday_review_labels_three_bars_after_friday_and_keeps_sunday_cutoff():
    snapshot = _snapshot()
    snapshot.update(anchor_at="2026-06-07T17:00:00+08:00", created_at="2026-06-07T17:01:00+08:00",
                    metadata={"target_anchor_date":"2026-06-05"})
    anchor = _bar("2026-06-05", pct_change=0)
    label = build_label(
        snapshot, [_bar(day) for day in ("2026-06-08", "2026-06-09", "2026-06-10")],
        anchor_bar=anchor, market_sessions=["2026-06-05", "2026-06-08", "2026-06-09", "2026-06-10"],
        calendar_ref={"payload_sha256":"f" * 64}, matured_at="2026-06-10T17:00:00+08:00",
    )
    assert label["status"] == "matured"
    assert label["bar_dates"] == ["2026-06-08", "2026-06-09", "2026-06-10"]
    assert label["actual_session_span"] == 3
    assert snapshot["anchor_at"] == "2026-06-07T17:00:00+08:00"


def test_target_anchor_preserves_old_snapshots_and_rejects_future_day():
    assert target_anchor_day(_snapshot()).isoformat() == "2026-06-01"
    snapshot = _snapshot()
    snapshot["metadata"] = {"target_anchor_date":"2026-06-02"}
    with pytest.raises(ValueError):
        target_anchor_day(snapshot)


def test_p1_friday_bar_matches_sunday_request_without_relaxing_availability():
    service = object.__new__(KnowledgeGraphResearchService)
    bar = _bar("2026-06-05")
    permission = {"dataset":"daily_ohlcv", "source_doc_payload_sha256":"f" * 64}
    bar["metadata"]["source_permission_ref"] = permission
    ledger = {"payload":bar,"payload_sha256":sha256_json(bar),"created_at":"2026-06-05T16:01:00+08:00",
              "record_id":bar["bar_id"],"revision":1}
    service.store = SimpleNamespace(iter_records=lambda *args, **kwargs: iter([ledger]))
    service._resolve_source_permission = lambda *args, **kwargs: permission
    p1 = {"code":"600000", "anchor_date":"2026-06-05",
          "input_contract":{"data_status":"available", "source_id":bar["source_id"],"price_basis":"raw"},
          "records":[{"date":bar["trade_date"], **{field:bar[field] for field in ("open","high","low","close","volume","amount")}}]}
    rows, reasons = service._verify_p1_bar_rows(
        instrument_id="SSE:600000", anchor_at="2026-06-07T17:00:00+08:00", input_snapshot=p1)
    assert reasons == [] and rows[0]["date"] == "2026-06-05"
    ledger["created_at"] = "2026-06-08T00:00:00+08:00"
    rows, reasons = service._verify_p1_bar_rows(
        instrument_id="SSE:600000", anchor_at="2026-06-07T17:00:00+08:00", input_snapshot=p1)
    assert rows is None and reasons
