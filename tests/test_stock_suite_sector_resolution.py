from __future__ import annotations

from analysis import sector_api
from webui.services import stock_suite_service


def test_sector_resolution_uses_multisource_fallback(monkeypatch):
    stock_suite_service._SECTOR_RESOLUTION_CACHE.clear()
    monkeypatch.setattr(
        sector_api,
        "get_stock_sector_info",
        lambda code: {"success": False, "sector_name": "未知", "stock_name": ""},
    )
    monkeypatch.setattr(
        sector_api,
        "get_stock_sector_info_multi_source",
        lambda code: {
            "success": True,
            "data_source": "sina",
            "sector_name": "电子",
            "industry": "电子",
            "stock_name": "士兰微",
        },
    )

    assert stock_suite_service._resolve_sector("600460") == ("电子", "士兰微")


def test_sector_resolution_does_not_cache_failed_lookup(monkeypatch):
    stock_suite_service._SECTOR_RESOLUTION_CACHE.clear()
    calls = {"primary": 0}

    def primary(code):
        calls["primary"] += 1
        if calls["primary"] == 1:
            return {"success": False, "sector_name": "未知", "stock_name": ""}
        return {
            "success": True,
            "data_source": "sina",
            "sector_name": "电子",
            "stock_name": "士兰微",
        }

    monkeypatch.setattr(sector_api, "get_stock_sector_info", primary)
    monkeypatch.setattr(
        sector_api,
        "get_stock_sector_info_multi_source",
        lambda code: {"success": False, "sector_name": "未知", "stock_name": ""},
    )

    assert stock_suite_service._resolve_sector("600460") == ("—", "")
    assert stock_suite_service._resolve_sector("600460") == ("电子", "士兰微")
    assert calls["primary"] == 2


def test_local_page_metadata_uses_dated_sector_snapshot_without_online_fetch(monkeypatch):
    monkeypatch.setattr(
        stock_suite_service,
        "_resolve_local_sector",
        lambda code: "模拟芯片设计" if code == "600460" else "—",
    )
    service = stock_suite_service.StockSuiteService.__new__(stock_suite_service.StockSuiteService)
    service._page_auto_fetch = False

    assert service._stock_meta("600460", "士兰微") == {
        "code": "600460",
        "name": "士兰微",
        "sector": "模拟芯片设计",
        "boards": [],
        "market": "XSHG",
    }
