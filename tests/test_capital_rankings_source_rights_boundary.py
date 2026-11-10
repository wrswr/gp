"""W0 boundary checks for legacy capital-ranking cache and Tushare paths."""
from __future__ import annotations

from types import SimpleNamespace


def test_pending_moneyflow_rights_block_before_local_read_or_backfill(monkeypatch):
    from webui.services import capital_rankings_service as module

    monkeypatch.setattr(
        module, "check_source_rights",
        lambda **_kwargs: SimpleNamespace(allowed=False, reason_code="SOURCE_RIGHTS_PENDING"),
    )
    monkeypatch.setattr(
        module.moneyflow_repo, "latest_date",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("local data read")),
    )
    monkeypatch.setattr(
        module, "auto_backfill_background",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("backfill started")),
    )

    result = module.CapitalRankingsService().moneyflow_ranking()
    assert result["availability"] == "blocked"
    assert result["reason_code"] == "SOURCE_RIGHTS_PENDING"
    assert result["rows"] == []


def test_pending_capital_rights_block_stock_summary_and_history_backfill(monkeypatch):
    from webui.services import capital_rankings_service as module

    monkeypatch.setattr(
        module, "check_source_rights",
        lambda **_kwargs: SimpleNamespace(allowed=False, reason_code="SOURCE_RIGHTS_DATASET_UNKNOWN"),
    )
    monkeypatch.setattr(
        module.moneyflow_repo, "latest_date",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("local data read")),
    )
    monkeypatch.setattr(
        module, "auto_backfill_if_stale",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("backfill started")),
    )

    service = module.CapitalRankingsService()
    summary = service.stock_capital_summary("000001")
    backfill = service.backfill(kinds=("moneyflow",), dates=["20261023"])
    assert summary["data_status"] == "blocked"
    assert summary["blocked_scopes"]["moneyflow"] == "SOURCE_RIGHTS_DATASET_UNKNOWN"
    assert backfill["moneyflow"]["availability"] == "blocked"
