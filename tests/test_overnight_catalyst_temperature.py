from __future__ import annotations

import json
import io
import sqlite3
import urllib.error

from analysis import ai_brief_service, overnight_catalyst_service


def test_deepseek_helper_default_is_unchanged_and_explicit_temperature_is_forwarded(monkeypatch):
    captured = []

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self):
            return json.dumps({"choices": [{"message": {"content": "{}"}}]}).encode()

    def fake_urlopen(request, timeout):
        captured.append((json.loads(request.data.decode())["temperature"], timeout))
        return Response()

    monkeypatch.setattr(ai_brief_service.urllib.request, "urlopen", fake_urlopen)
    cfg = {"base_url": "https://example.invalid/v1", "model": "test", "api_key": "test",
           "timeout_sec": 1}
    ai_brief_service._call_deepseek_json(cfg, "system", "user")
    ai_brief_service._call_deepseek_json(cfg, "system", "user", temperature=0.0)

    assert captured == [(0.15, 1), (0.0, 1)]


def test_overnight_catalyst_scan_uses_zero_temperature_only_for_its_call(monkeypatch):
    captured = {}

    def connect():
        conn = sqlite3.connect(":memory:")
        conn.execute("""CREATE TABLE overnight_catalyst_cache (
            trade_date TEXT PRIMARY KEY, updated_at TEXT NOT NULL,
            news_count INTEGER NOT NULL, watchlist_count INTEGER NOT NULL,
            payload_json TEXT NOT NULL
        )""")
        return conn

    monkeypatch.setattr(overnight_catalyst_service, "_connect", connect)
    monkeypatch.setattr(overnight_catalyst_service, "fetch_jin10_flash_news",
                        lambda limit: [{"time": "2026-12-27 08:00:00", "content": "真实快讯内容足够长"}])
    monkeypatch.setattr(overnight_catalyst_service, "_load_watchlist_pairs",
                        lambda: [("600460", "露笑科技")])
    monkeypatch.setattr(ai_brief_service, "load_llm_config", lambda _path: {"configured": True})

    def fake_deepseek(_cfg, _system, _user, *, max_tokens, temperature):
        captured.update(max_tokens=max_tokens, temperature=temperature)
        return {"market_headline": "基于输入快讯", "matches": []}, {}

    monkeypatch.setattr(ai_brief_service, "_call_deepseek_json", fake_deepseek)
    result = overnight_catalyst_service.scan_overnight_catalysts(force_refresh=True)

    assert result["success"] is True
    assert captured == {"max_tokens": 800, "temperature": 0.0}


def _install_scan_inputs(monkeypatch, *, configured=True):
    connections = []

    def connect():
        conn = sqlite3.connect(":memory:")
        conn.execute("""CREATE TABLE overnight_catalyst_cache (
            trade_date TEXT PRIMARY KEY, updated_at TEXT NOT NULL,
            news_count INTEGER NOT NULL, watchlist_count INTEGER NOT NULL,
            payload_json TEXT NOT NULL
        )""")
        class KeptOpenConnection:
            def __init__(self, wrapped):
                self.wrapped = wrapped

            def __getattr__(self, name):
                return getattr(self.wrapped, name)

            def close(self):
                pass

        kept = KeptOpenConnection(conn)
        connections.append(kept)
        return kept

    news_calls = []
    monkeypatch.setattr(overnight_catalyst_service, "_connect", connect)
    monkeypatch.setattr(overnight_catalyst_service, "_load_watchlist_pairs",
                        lambda: [("600460", "fixture-name")])
    monkeypatch.setattr(overnight_catalyst_service, "fetch_jin10_flash_news",
                        lambda limit: (news_calls.append(limit) or
                            [{"time": "2026-12-27 08:00:00", "content": "fixture news with enough content"}]))
    monkeypatch.setattr(ai_brief_service, "load_llm_config",
                        lambda path: {"configured": configured, "api_key": "unit-test-placeholder",
                                      "base_url": "https://example.invalid/v1", "model": "test",
                                      "timeout_sec": 1})
    monkeypatch.setattr(overnight_catalyst_service, "_llm_config_path",
                        lambda: __import__("pathlib").Path("isolated-user/data/llm_config.json"))
    return connections, news_calls


def test_missing_config_skips_remote_sources_and_does_not_cache_failure(monkeypatch):
    connections, news_calls = _install_scan_inputs(monkeypatch, configured=False)
    model_calls = []
    monkeypatch.setattr(ai_brief_service, "_call_deepseek_json",
                        lambda *args, **kwargs: model_calls.append((args, kwargs)))
    result = overnight_catalyst_service.scan_overnight_catalysts(force_refresh=True)

    assert result["success"] is False
    assert result["reason_code"] == "llm_config_missing"
    assert result["status"] == "not_configured"
    assert "api_key" not in json.dumps(result)
    assert news_calls == []
    assert model_calls == []
    assert connections[0].execute("SELECT COUNT(*) FROM overnight_catalyst_cache").fetchone()[0] == 0


def test_config_path_uses_the_current_single_user_data_root(monkeypatch, tmp_path):
    from webui.services import paths

    monkeypatch.setattr(paths, "user_root", lambda: tmp_path / "current-user")
    assert overnight_catalyst_service._llm_config_path() == tmp_path / "current-user" / "data" / "llm_config.json"


def test_authentication_failure_is_redacted_and_not_cached(monkeypatch):
    connections, news_calls = _install_scan_inputs(monkeypatch, configured=True)

    def reject_auth(_request, timeout):
        assert timeout == 1
        raise urllib.error.HTTPError("https://example.invalid/v1", 401, "unauthorized", {},
                                     io.BytesIO(b"sensitive provider response"))

    # Exercise the real helper, which wraps HTTPError as RuntimeError with a cause.
    monkeypatch.setattr(ai_brief_service.urllib.request, "urlopen", reject_auth)
    result = overnight_catalyst_service.scan_overnight_catalysts(force_refresh=True)

    assert news_calls == [25]
    assert result["success"] is False
    assert result["reason_code"] == "llm_authentication_failed"
    assert "HTTP 401" in result["message"]
    assert "unit-test-placeholder" not in json.dumps(result)
    assert "example.invalid" not in json.dumps(result)
    assert "sensitive provider response" not in json.dumps(result)
    assert connections[0].execute("SELECT COUNT(*) FROM overnight_catalyst_cache").fetchone()[0] == 0
