from analysis.factor_inventory import build_factor_inventory


def test_development_use_is_not_conflated_with_historical_pit_or_permission():
    inventory = build_factor_inventory()

    assert inventory["development_data_policy"]["status"] == "usable_when_present"
    assert inventory["development_data_policy"]["pit_is_authorization"] is False
    assert inventory["summary"]["development_usable_when_present"] == inventory["summary"]["total"]
    assert inventory["summary"]["historical_replay_verified"] == 0
    assert all(row["development_use_status"] == "usable_when_present" for row in inventory["factors"])
    assert all(row["historical_replay_status"] == "history_asof_pending" for row in inventory["factors"])
    assert "not a denial of development use" in inventory["status_semantics"]["unknown"]
    assert "不是授权状态" in inventory["field_semantics"]["pit_status"]
