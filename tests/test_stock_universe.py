from data_store.stock_universe import is_current_stock_universe_member, is_st_security_name


def test_st_prefix_detection_does_not_match_ordinary_english_names():
    assert not is_st_security_name("Stock 600460")
    assert not is_st_security_name("Stellar Data")
    assert is_current_stock_universe_member("600460", "Stock 600460")


def test_supported_chinese_st_prefixes_are_still_recognized():
    for name in ("ST 测试", "ST东时", "*ST泛海", "S*ST新智", "SST中安"):
        assert is_st_security_name(name), name
        assert not is_current_stock_universe_member("600460", name)
