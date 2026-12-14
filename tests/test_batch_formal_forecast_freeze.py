"""The formal 3-session and KG candidate chains share the scoring-time bars."""
from datetime import datetime
import json

import pandas as pd

from analysis.quant_contracts import build_kline_input_contract
from data_store.data_coverage_repo import payload_sha256
from data_store.daily_forecast_repo import sha256_json
from analysis.daily_forecast_service import DailyForecastService
from tests.test_review_orchestration_service import (
    CODE, NOW, _Forecast, _Repo, _calendar_supplier, _payload,
)
from webui.services.review_orchestration_service import ReviewOrchestrationService


MODEL_ID = "b" * 64
COHORT = "frozen-batch"
ATTEMPT = "1" * 32
TRADE_DATE = "2026-10-27"
CUTOFF = "2026-10-27T16:00:00+08:00"
REVIEW_AT = "2026-10-27T16:05:00+08:00"


def _frozen_payload(*, received_at: str, late: bool = False):
    payload = _payload()
    rows = [dict(row) for row in payload["records"]]
    if late:
        rows[-1].update({"open": 89.0, "high": 91.0, "low": 88.0, "close": 90.0})
    payload["records"] = rows
    payload["received_at"] = received_at
    payload["source_observation_refs"] = [{
        "code": CODE, "source": payload["source"],
        "batch_id": "late-observation" if late else "scoring-observation",
        "payload_sha256": ("d" if late else "c") * 64,
        "received_at": received_at,
    }]
    payload["adjustment_contract"] = {
        "adjustment_mode": "qfq",
        "basis_reference_status": "known",
        "basis_reference": f"front_adjusted_as_of_{TRADE_DATE}",
    }
    payload["input_contract"] = build_kline_input_contract(payload, request_at=NOW)
    frame = pd.DataFrame(rows).rename(columns={"date": "timestamps"})
    payload["market_input_ref"] = {
        "code": CODE,
        "source": payload["source"],
        "trade_date": TRADE_DATE,
        "adjustment_mode": "qfq",
        "basis_reference_status": "known",
        "basis_reference": f"front_adjusted_as_of_{TRADE_DATE}",
        "data_as_of": TRADE_DATE,
        "input_sha256": payload_sha256(frame),
        "observation_cutoff_at": CUTOFF,
        "observation_batch_refs": [{
            "code": CODE, "source": payload["source"],
            "batch_id": "late-observation" if late else "scoring-observation",
            "payload_sha256": ("d" if late else "c") * 64,
            "received_at": received_at,
        }],
    }
    return payload


def _request(market_ref):
    unit_id = sha256_json({
        "cohort_id": COHORT,
        "code": CODE,
        "target_version": "next_3_valid_stock_bars_v1",
        "candidate_model_snapshot_id": MODEL_ID,
        "market_input_sha256": market_ref["input_sha256"],
    })
    return {
        "code": CODE,
        "exchange": "SSE",
        "request_id": "batch-" + sha256_json({"unit_id": unit_id, "attempt_id": ATTEMPT}),
        "mode": "current",
        "model_id": "legacy-drift-b1-v1",
        "batch_context": {
            "cohort_id": COHORT,
            "slot_id": unit_id,
            "attempt_id": ATTEMPT,
            "target_version": "next_3_valid_stock_bars_v1",
            "candidate_model_snapshot_id": MODEL_ID,
            "market_input_freeze": {
                "observation_cutoff_at": CUTOFF,
                "trade_date": TRADE_DATE,
                "market_input_ref": market_ref,
            },
        },
    }


class _ValidatingForecast:
    def __init__(self):
        self.calls = []
        self.service = DailyForecastService()

    def predict(self, input_snapshot, model_ref, **kwargs):
        self.calls.append((input_snapshot, model_ref, kwargs))
        return self.service.predict(input_snapshot, model_ref, **kwargs)


class _CandidateRepo(_Repo):
    def append_status(self, _forecast_id, _event):
        return {"status": "saved"}


def test_late_observation_cannot_reach_formal_or_candidate_chain(monkeypatch):
    before = _frozen_payload(received_at="2026-10-27T15:00:00+08:00")
    after = _frozen_payload(
        received_at="2026-10-27T16:01:00+08:00", late=True,
    )
    observations = [{"received_at": "2026-10-27T09:00:00+08:00", "payload": before}]
    fetch_calls, fallback_calls, forecast_as_of, candidate_inputs = [], [], [], []

    def frozen_local_fetcher(code, **kwargs):
        fetch_calls.append((code, kwargs))
        cutoff = kwargs.get("observation_cutoff_at")
        trade_date = kwargs.get("expected_trade_date")
        assert cutoff == CUTOFF
        assert trade_date == TRADE_DATE
        eligible = [row for row in observations if row["received_at"] <= CUTOFF]
        if not eligible:
            fallback_calls.append(code)
            raise AssertionError("frozen input must not fall back to an online provider")
        return eligible[-1]["payload"], None

    # This is a source observation committed after scoring froze its input.
    observations.append({"received_at": after["received_at"], "payload": after})
    forecast = _ValidatingForecast()
    repo = _CandidateRepo()

    def candidate_loader(snapshot_id, as_of):
        assert snapshot_id == MODEL_ID
        forecast_as_of.append(as_of)
        return {"weight_snapshot_id": snapshot_id}, None

    def build_candidates(snapshot, **kwargs):
        candidate_inputs.append((snapshot, kwargs))
        return {
            "status": "candidate_only",
            "factor_model_score": {"status": "not_confirmed", "direction": "unknown"},
            "formal_chain_touched": False,
        }

    monkeypatch.setattr(
        "research.knowledge_graph.forecast.build_daily_research_candidates",
        build_candidates,
    )
    service = ReviewOrchestrationService(
        kline_fetcher=frozen_local_fetcher,
        daily_forecast_service=forecast,
        repository=repo,
        clock=lambda: datetime.fromisoformat(REVIEW_AT),
        calendar_supplier=_calendar_supplier,
        factor_calculator=lambda records, input_contract: {"n": len(records)},
        candidate_model_snapshot_id=MODEL_ID,
        candidate_model_loader=candidate_loader,
    )

    result = service.analyze(_request(before["market_input_ref"]))

    assert result["success"] is True, (
        result.get("reason_codes"), result.get("validation_status"),
        result.get("daily_forecast"),
    )
    assert len(fetch_calls) == 1
    assert fallback_calls == []
    assert forecast.calls[0][0]["records"] == before["records"]
    assert forecast.calls[0][0]["records"] != after["records"]
    assert forecast.calls[0][0]["market_input_ref"] == before["market_input_ref"]
    assert forecast.calls[0][0]["batch_context"]["market_input_freeze"]["trade_date"] == TRADE_DATE
    assert forecast.calls[0][0]["market_input_freeze"]["observation_cutoff_at"] == CUTOFF
    assert forecast_as_of == [CUTOFF]
    assert candidate_inputs[0][0]["records"] == before["records"]
    assert candidate_inputs[0][0]["market_input_ref"] == before["market_input_ref"]
    assert candidate_inputs[0][1]["anchor_at"] == CUTOFF
    assert result["daily_forecast"]["input_ref"]["market_input_ref"] == before["market_input_ref"]


def test_late_market_ref_mismatch_stops_before_formal_and_candidate(monkeypatch):
    before = _frozen_payload(received_at="2026-10-27T15:00:00+08:00")
    after = _frozen_payload(received_at="2026-10-27T16:01:00+08:00", late=True)
    forecast = _Forecast()
    candidate_calls = []
    monkeypatch.setattr(
        "research.knowledge_graph.forecast.build_daily_research_candidates",
        lambda *_args, **_kwargs: candidate_calls.append(True),
    )
    service = ReviewOrchestrationService(
        kline_fetcher=lambda _code, **_kwargs: (after, None),
        daily_forecast_service=forecast,
        repository=_CandidateRepo(),
        clock=lambda: datetime.fromisoformat(REVIEW_AT),
        calendar_supplier=_calendar_supplier,
        factor_calculator=lambda *_args, **_kwargs: {},
        candidate_model_snapshot_id=MODEL_ID,
        candidate_model_loader=lambda *_args: ({"weight_snapshot_id": MODEL_ID}, None),
    )

    result = service.analyze(_request(before["market_input_ref"]))

    assert result["success"] is False
    assert result["reason_codes"] == ["batch_market_input_ref_mismatch"]
    assert result["daily_forecast"] is None
    assert forecast.calls == []
    assert candidate_calls == []


def test_candidate_archive_uses_batch_cutoff_as_retrieval_anchor(monkeypatch, tmp_path):
    from research.knowledge_graph.contracts import sha256_json
    from research.knowledge_graph.store import KnowledgeGraphStore
    from webui.services.knowledge_graph_review_archive_service import archive_review_candidates

    pit_anchors = []
    instrument = {
        "record_type": "instrument", "record_id": "instrument-600000", "revision": 1,
        "payload_sha256": "a" * 64,
        "payload": {"instrument_id": "SSE:600000", "code": "600000",
                    "exchange": "SSE", "name": "fixture"},
    }
    retrieval_payload = {
        "instrument_id": "SSE:600000", "anchor_at": CUTOFF,
        "metadata": {"status": "empty", "denominators": {}},
    }
    retrieval_row = {
        "record_type": "retrieval_run", "record_id": "retrieval-1", "revision": 1,
        "payload_sha256": "b" * 64, "payload": retrieval_payload,
    }

    class Store:
        def iter_records(self, record_type):
            return [instrument] if record_type == "instrument" else []

        def get_record(self, record_type, record_id, revision):
            assert (record_type, record_id, revision) == ("retrieval_run", "retrieval-1", 1)
            return retrieval_row

    class Service:
        store = Store()

    app = type("App", (), {"extensions": {"lumo_knowledge_graph_service": Service()}})()
    monkeypatch.setattr(
        "webui.services.knowledge_graph_application_service._application",
        lambda *_args, **_kwargs: app,
    )
    monkeypatch.setattr(
        KnowledgeGraphStore, "record_ledger_integrity", staticmethod(lambda _row: (True, None)),
    )

    def pit_available(_row, as_of):
        pit_anchors.append(as_of)
        return True, None

    monkeypatch.setattr(KnowledgeGraphStore, "record_pit_availability", staticmethod(pit_available))
    dispatch_calls = []

    def fake_dispatch(**kwargs):
        body = json.loads(kwargs["body"].decode("utf-8"))
        dispatch_calls.append((kwargs["path"], body))
        if kwargs["path"] == "/api/research/knowledge/cases/search":
            assert body["anchor_at"] == CUTOFF
            result = {"stored_retrieval": {
                "record_id": "retrieval-1", "revision": 1,
                "payload_sha256": retrieval_row["payload_sha256"],
            }, "requested_counts": {"semantic": 1, "shape": 0}}
            return 200, {}, json.dumps(result).encode("utf-8")
        snapshot = {
            "snapshot_id": "snapshot-1", "output_status": "unavailable",
            "reason_codes": ["candidate_model_not_confirmed"],
            "metadata": {"request_id": "batch-review", "candidate_forecasts": {}},
        }
        result = {
            "stored": {"record_id": "snapshot-1", "revision": 1,
                       "payload_sha256": sha256_json(snapshot)},
            "snapshot": snapshot, "idempotent_replay": True,
        }
        return 201, {}, json.dumps(result).encode("utf-8")

    monkeypatch.setattr("webui.services.knowledge_graph_application_service.dispatch", fake_dispatch)
    ref = _frozen_payload(received_at="2026-10-27T15:00:00+08:00")["market_input_ref"]
    result = archive_review_candidates(
        user_root=tmp_path, token="t" * 40,
        input_snapshot={"code": CODE, "exchange": "SSE", "price_adjustment": "qfq",
                        "market_input_ref": ref},
        request_id="batch-review", generated_at=REVIEW_AT, calendar_ref=None,
        candidate_model_snapshot_id=MODEL_ID,
        batch_context={"cohort_id": COHORT, "market_input_freeze": {
            "observation_cutoff_at": CUTOFF, "trade_date": TRADE_DATE,
            "market_input_ref": ref,
        }},
    )

    assert result["status"] == "saved"
    assert pit_anchors == [CUTOFF]
    assert dispatch_calls[0][1]["anchor_at"] == CUTOFF
    snapshot_anchor = datetime.fromisoformat(dispatch_calls[1][1]["anchor_at"].replace("Z", "+00:00"))
    assert snapshot_anchor >= datetime.fromisoformat(CUTOFF)
    assert result["retrieval"]["query_anchor_at"] == CUTOFF
