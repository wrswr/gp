from types import SimpleNamespace

import pytest


def test_sector_http_boundary_denies_before_transport(monkeypatch):
    from analysis import sector_api

    calls = []
    monkeypatch.setattr(
        sector_api, "check_source_rights",
        lambda source_id, dataset, purpose, **kwargs: SimpleNamespace(
            allowed=False, reason_code="SOURCE_RIGHTS_PENDING",
        ),
    )
    monkeypatch.setattr(
        sector_api.requests, "get",
        lambda *args, **kwargs: calls.append((args, kwargs)),
    )

    with pytest.raises(PermissionError, match="SOURCE_RIGHTS_PENDING"):
        sector_api._authorized_get(
            "https://push2.eastmoney.com/api/qt/clist/get", timeout=1,
        )
    assert calls == []


def test_multi_source_sector_cache_is_not_read_when_rights_are_pending(monkeypatch):
    from analysis import sector_api

    cache_calls = []
    monkeypatch.setattr(
        sector_api, "check_source_rights",
        lambda source_id, dataset, purpose, **kwargs: SimpleNamespace(
            allowed=False, reason_code="SOURCE_RIGHTS_PENDING",
        ),
    )
    monkeypatch.setattr(
        sector_api.cache_manager, "get",
        lambda *args, **kwargs: cache_calls.append((args, kwargs)),
    )

    result = sector_api.get_stock_sector_info_multi_source("002617")
    assert result["availability"] == "blocked"
    assert result["reason_code"] == "SOURCE_RIGHTS_PENDING_OR_UNREGISTERED"
    assert cache_calls == []


def test_global_hot_news_rights_pending_blocks_all_provider_requests(monkeypatch):
    from analysis import global_hot_news_collector

    calls = []
    monkeypatch.setattr(
        global_hot_news_collector, "check_source_rights",
        lambda source_id, dataset, purpose, **kwargs: SimpleNamespace(
            allowed=False, reason_code="SOURCE_RIGHTS_PENDING",
            source_id=source_id,
        ),
    )
    monkeypatch.setattr(
        global_hot_news_collector.requests, "get",
        lambda *args, **kwargs: calls.append((args, kwargs)),
    )

    collector = global_hot_news_collector.GlobalHotNewsCollector()
    assert collector.get_top_news() == []
    assert collector.last_acquisition["status"] == "blocked"
    assert calls == []


def test_sector_news_rights_pending_blocks_search_request(monkeypatch):
    from analysis import sector_hot_news_collector

    calls = []
    monkeypatch.setattr(
        sector_hot_news_collector, "check_source_rights",
        lambda source_id, dataset, purpose, **kwargs: SimpleNamespace(
            allowed=False, reason_code="SOURCE_RIGHTS_PENDING",
            source_id=source_id,
        ),
    )
    monkeypatch.setattr(
        sector_hot_news_collector.requests, "get",
        lambda *args, **kwargs: calls.append((args, kwargs)),
    )

    collector = sector_hot_news_collector.SectorNewsCollector()
    assert collector.get_top_news_by_sectors(["半导体"]) == []
    assert collector.last_acquisition["status"] == "blocked"
    assert calls == []


def test_sina_index_quote_is_blocked_when_quote_scope_is_unregistered(monkeypatch):
    from data_store import index_quote_fetch
    from data_store import source_rights_gate

    calls = []
    monkeypatch.setattr(
        source_rights_gate, "check_source_rights",
        lambda source_id, dataset, purpose, **kwargs: SimpleNamespace(
            allowed=False, reason_code="SOURCE_RIGHTS_DATASET_UNKNOWN",
            source_id=source_id,
        ),
    )

    class Session:
        trust_env = True

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, *args, **kwargs):
            calls.append((args, kwargs))
            raise AssertionError("unregistered quote scope must not send a request")

    monkeypatch.setattr("requests.Session", Session)
    assert index_quote_fetch.fetch_index_quotes(["sh000001"]) == {}
    assert calls == []


def test_index_daily_rights_pending_blocks_both_network_and_local_fallback(monkeypatch):
    from analysis import market_regime

    monkeypatch.setattr(market_regime, "_sina_index_rights_allowed", lambda: False)
    monkeypatch.setattr(
        market_regime, "fetch_index_daily",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("network must be blocked")),
    )
    monkeypatch.setattr(
        market_regime, "load_index_bars_from_db",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("local fallback must be blocked")),
    )

    assert market_regime.get_index_bars(["sh000001"]) == {}


def test_quant_radar_denies_before_overview_cache_or_network(monkeypatch):
    from data_store import source_rights_gate
    from webui.services import quant_radar_service

    monkeypatch.setattr(
        source_rights_gate, "check_source_rights",
        lambda source_id, dataset, frequency, purpose: SimpleNamespace(
            allowed=False, reason_code="SOURCE_RIGHTS_PENDING",
        ),
    )
    monkeypatch.setattr(
        quant_radar_service, "_fetch_stock_changes",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("network bypass")),
    )
    monkeypatch.setattr(
        quant_radar_service, "_load_recent_snapshot",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("cache bypass")),
    )
    quant_radar_service._overview_cache.update(
        ts=quant_radar_service.time.time(), payload={"stocks": [{"code": "600000"}]},
    )

    result = quant_radar_service.overview()
    assert result["blocked"] is True
    assert result["reason"] == "source_rights_pending"
    assert result["stocks"] == []


def test_quant_radar_direct_fetches_and_market_volume_cache_fail_closed(monkeypatch):
    from data_store import source_rights_gate
    from webui.services import quant_radar_service

    calls = []
    monkeypatch.setattr(
        source_rights_gate, "check_source_rights",
        lambda source_id, dataset, frequency, purpose: SimpleNamespace(
            allowed=False, reason_code="SOURCE_RIGHTS_PENDING",
        ),
    )

    class Client:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, *args, **kwargs):
            calls.append((args, kwargs))
            raise AssertionError("rights denial must precede transport")

    monkeypatch.setattr(quant_radar_service.httpx, "Client", Client)
    quant_radar_service._volume_cache.update(
        ts=quant_radar_service.time.time(), payload={"ratio_5d": 1.5},
    )
    assert quant_radar_service._fetch_stock_changes() == []
    assert quant_radar_service._fetch_market_snapshot() == []
    assert quant_radar_service._fetch_tencent_quotes(["600000"]) == {}
    assert quant_radar_service._fetch_index_daily("sh000001") == ([], False)
    assert quant_radar_service._market_volume() is None
    assert calls == []


def test_futures_service_denies_before_ttl_or_rank_cache(monkeypatch):
    from webui.services import futures_service

    monkeypatch.setattr(futures_service, "_futures_quote_rights_allowed", lambda purpose: False)
    monkeypatch.setattr(futures_service, "_futures_rank_rights_allowed", lambda purpose: False)
    futures_service._overview_cache.update(
        ts=futures_service.time.time(), payload={"products": [{"variety": "IF"}]},
    )
    assert futures_service.overview()["blocked"] is True
    rank = futures_service.position_rank("IF")
    assert rank["blocked"] is True
    assert futures_service.position_trend("IF")["blocked"] is True


def test_futures_direct_transport_and_tushare_fallback_are_rights_gated(monkeypatch):
    from webui.services import futures_service

    calls = []
    monkeypatch.setattr(futures_service, "_source_rights_allowed", lambda *args, **kwargs: False)

    class Client:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, *args, **kwargs):
            calls.append((args, kwargs))
            raise AssertionError("rights denial must precede transport")

    monkeypatch.setattr(futures_service.httpx, "Client", Client)
    assert futures_service._index_spot(["sh000300"]) == {}
    assert futures_service._product_quotes(futures_service.PRODUCTS[0])["degraded"] is True
    assert futures_service._tushare_index_spot([("sh000300", "000300.SH")]) == {}
    assert futures_service._tushare_eod_quotes() == {}
    assert futures_service._tushare_day_rank("IF", "20261023") is None
    assert futures_service._fetch_cffex_tables("IF", "20261023") is None
    assert calls == []


def test_star_orbit_denies_before_board_cache_and_local_member_cache(monkeypatch):
    from webui.services import star_orbit_service

    monkeypatch.setattr(star_orbit_service, "_orbit_rights_allowed", lambda purpose: False)
    star_orbit_service._board_cache["m:90 t:3"] = {
        "ts": star_orbit_service.time.time(), "rows": [{"f12": "BK0001"}],
    }
    monkeypatch.setattr(
        star_orbit_service.repo, "seed_if_empty",
        lambda: (_ for _ in ()).throw(AssertionError("local graph read before rights")),
    )
    monkeypatch.setattr(
        star_orbit_service.repo, "get_board_members",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("member cache read before rights")),
    )

    assert star_orbit_service.get_orbit_map()["blocked"] is True
    assert star_orbit_service.board_constituents("BK0001")["blocked"] is True
    assert star_orbit_service.search_boards("人工智能") == []


def test_star_orbit_direct_http_and_tushare_paths_fail_closed(monkeypatch):
    from webui.services import star_orbit_service

    calls = []
    monkeypatch.setattr(star_orbit_service, "_rights_allowed", lambda *args, **kwargs: False)

    class Client:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, *args, **kwargs):
            calls.append((args, kwargs))
            raise AssertionError("rights denial must precede transport")

    monkeypatch.setattr(star_orbit_service.httpx, "Client", Client)
    assert star_orbit_service._fetch_clist("m:90 t:3") == []
    assert star_orbit_service._quote_overlay(["600000"]) == {}
    assert star_orbit_service._tushare_inflow_table() == {}
    assert star_orbit_service._tushare_boards() == {}
    assert star_orbit_service._tushare_members("BK0001") == []
    assert calls == []


def test_multi_platform_news_preflights_all_sources_and_guards_direct_session(monkeypatch):
    from analysis import multi_platform_news_miner

    calls = []
    monkeypatch.setattr(
        multi_platform_news_miner, "check_source_rights",
        lambda source_id, dataset, frequency, purpose: SimpleNamespace(
            allowed=False, reason_code="SOURCE_RIGHTS_PENDING",
        ),
    )
    miner = multi_platform_news_miner.MultiPlatformNewsMiner()
    monkeypatch.setattr(miner.session._session, "get",
                        lambda *args, **kwargs: calls.append((args, kwargs)))
    assert miner.mine_all_platforms() == []
    with pytest.raises(PermissionError, match="W0 source rights denied"):
        miner.session.get("https://xueqiu.com/statuses/hot/listV2.json")
    assert calls == []


def test_trending_topics_preflights_unknown_platforms_and_blocks_browser_or_http(monkeypatch):
    from analysis import trending_topics_collector

    calls = []
    monkeypatch.setattr(
        trending_topics_collector, "check_source_rights",
        lambda source_id, dataset, frequency, purpose: SimpleNamespace(
            allowed=False, reason_code="SOURCE_RIGHTS_PENDING",
        ),
    )
    monkeypatch.setattr(
        trending_topics_collector.requests, "get",
        lambda *args, **kwargs: calls.append((args, kwargs)),
    )

    collector = trending_topics_collector.TrendingTopicsCollector()
    assert collector.get_top_topics() == []
    assert collector.get_guba_topics() == []
    with pytest.raises(PermissionError, match="W0 source rights denied"):
        trending_topics_collector._authorized_get("https://s.weibo.com/top/summary")
    assert calls == []


def test_keyword_forum_miner_preflights_and_guards_browser_or_session(monkeypatch):
    from analysis import keyword_forum_miner

    calls = []
    monkeypatch.setattr(
        keyword_forum_miner, "check_source_rights",
        lambda source_id, dataset, frequency, purpose: SimpleNamespace(
            allowed=False, reason_code="SOURCE_RIGHTS_PENDING",
        ),
    )
    miner = keyword_forum_miner.KeywordForumMiner()
    monkeypatch.setattr(miner.session._session, "get",
                        lambda *args, **kwargs: calls.append((args, kwargs)))
    assert miner.mine_by_keywords() == []
    assert miner._search_with_dynamic_crawler("重大事项", 5) == []
    with pytest.raises(PermissionError, match="W0 forum rights denied"):
        miner.session.get("https://search.10jqka.com.cn/unifiedwap/unified/result/")
    assert calls == []
