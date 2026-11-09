import json

import pytest

from webui.services.jvquant_settings_service import JvQuantSettingsService


def test_secret_never_returned_blank_preserves_and_clear_disables(tmp_path):
    service = JvQuantSettingsService(tmp_path)
    token = "fixture-token-never-real-12345"
    result = service.save({"token": token, "single_stock_enabled": True})
    assert result["configured"] and result["single_stock_enabled"]
    assert token not in json.dumps(result)
    assert "token" not in result
    assert service.save({"token": ""})["configured"]
    assert service.load()["token"] == token
    cleared = service.save({"clear_token": True})
    assert not cleared["configured"] and not cleared["single_stock_enabled"]


@pytest.mark.parametrize("payload", [
    {"token": "bad value"}, {"daily_query_limit": True}, {"daily_query_limit": -1},
    {"daily_symbol_limit": 501}, {"single_stock_enabled": "false"},
    {"batch_enabled": True}, {"level2_enabled": True}, {"daily_query_limit": 1.5},
    {"token": "fixture-token-123456", "clear_token": True},
])
def test_invalid_settings_preserve_file(tmp_path, payload):
    service = JvQuantSettingsService(tmp_path)
    service.save({"token": "fixture-token-123456"})
    before = service.path.read_bytes()
    with pytest.raises(ValueError):
        service.save(payload)
    assert service.path.read_bytes() == before


def test_accounts_isolated_and_corrupt_file_not_replaced(tmp_path):
    a = JvQuantSettingsService(tmp_path / "a")
    b = JvQuantSettingsService(tmp_path / "b")
    a.save({"token": "fixture-token-123456"})
    assert not b.public()["configured"]
    a.path.write_text("{broken", encoding="utf-8")
    with pytest.raises(ValueError):
        a.save({"account_name": "remark"})
    assert a.path.read_text(encoding="utf-8") == "{broken"


def test_settings_do_not_claim_connection_or_enforced_limits(tmp_path):
    result = JvQuantSettingsService(tmp_path).public()
    assert result["connection_status"] == "not_tested"
    assert result["runtime_status"] == "individual_daily_fallback_ready"
    assert result["limits_enforced"] is True
    assert result["batch_enabled"] is False
    assert result["level2_enabled"] is False
