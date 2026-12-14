from types import ModuleType

from scripts import eod_collector_scheduler


def _install_builder(monkeypatch, built, *, persist_result=None):
    module = ModuleType("scripts.backfill_verified_sector_metrics")
    module.build_day = lambda _day: built
    calls = []

    def persist(result):
        calls.append(result)
        return persist_result or {"status": "inserted", "rows": len(result["metrics"])}

    module.persist = persist
    monkeypatch.setitem(__import__("sys").modules,
                        "scripts.backfill_verified_sector_metrics", module)
    return calls


def _built(*, flow_rows=100, included_rows=100, outliers=None, metrics=None):
    return {
        "flow_meta": {"input_row_count": flow_rows},
        "eligible_member_count": included_rows,
        "missing_qfq_count": max(0, flow_rows - included_rows),
        "crosscheck_outliers": list(outliers or []),
        "sector_count": len(metrics if metrics is not None else [{"sector": "电子"}]),
        "metrics": metrics if metrics is not None else [{"sector": "电子"}],
        "qfq_source_counts": {"baostock": included_rows},
        "dataset_manifest_sha256": "a" * 64,
        "lineage": [],
    }


def test_verified_sector_metrics_publishes_only_complete_consistent_inputs(monkeypatch):
    calls = _install_builder(monkeypatch, _built())

    result = eod_collector_scheduler._collect_verified_sector_metrics("2026-12-11")

    assert result["status"] == "ready"
    assert result["flow_rows"] == result["verified_qfq_members"] == 100
    assert len(calls) == 1


def test_verified_sector_metrics_holds_partial_qfq_coverage(monkeypatch):
    calls = _install_builder(monkeypatch, _built(flow_rows=100, included_rows=99))

    result = eod_collector_scheduler._collect_verified_sector_metrics("2026-12-11")

    assert result["status"] == "partial_held"
    assert result["reason"] == "same_day_mapping_or_qfq_coverage_incomplete"
    assert calls == []


def test_verified_sector_metrics_holds_cross_source_return_conflict(monkeypatch):
    calls = _install_builder(monkeypatch, _built(outliers=[{"code": "600460"}]))

    result = eod_collector_scheduler._collect_verified_sector_metrics("2026-12-11")

    assert result["status"] == "blocked_conflict"
    assert result["reason"] == "pingan_flow_vs_qfq_return_conflict"
    assert calls == []
