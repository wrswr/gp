from types import SimpleNamespace

from data_store.security_identity_adapter import EastmoneySecurityIdentityAdapter


class _Response:
    content = b"{}"

    def raise_for_status(self):
        return None

    def json(self):
        return {"data": {"diff": [
            {"f12": "600000", "f13": 1, "f14": "*ST 测试"},
            {"f12": "000001", "f13": 0, "f14": "平安银行"},
        ]}}


def test_identity_adapter_batches_names_and_marks_st(monkeypatch):
    from data_store import security_identity_adapter as module
    monkeypatch.setattr(
        "data_store.source_rights_gate.check_source_rights",
        lambda *args, **kwargs: SimpleNamespace(allowed=True, reason_code="allowed"),
    )
    calls = []
    def fake_get(url, **kwargs):
        calls.append((url, kwargs))
        return _Response()
    monkeypatch.setattr(module.requests, "get", fake_get)

    day = module.datetime.now(module.SHANGHAI_TZ).strftime("%Y%m%d")
    batch = EastmoneySecurityIdentityAdapter().acquire(
        "security_identity", {"ts_codes": ["600000.SH", "000001.SZ"], "trade_date": day},
    )

    assert batch.status == "ready"
    assert [row["is_st"] for row in batch.records] == ["1", "0"]
    assert [row["name"] for row in batch.records] == ["*ST 测试", "平安银行"]
    assert all(row["received_at"] and len(row["response_sha256"]) == 64 for row in batch.records)
    assert all(row["source_contract_id"] == "eastmoney-quote-security-identity-v1" for row in batch.records)
    assert calls[0][1]["params"]["secids"] == "1.600000,0.000001"
    assert batch.metadata["identity_as_of"] == day


def test_identity_adapter_never_uses_current_name_for_historical_day(monkeypatch):
    from data_store import security_identity_adapter as module
    monkeypatch.setattr(module.requests, "get", lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("network must not run")))
    batch = EastmoneySecurityIdentityAdapter().acquire(
        "security_identity", {"ts_codes": ["600000.SH"], "trade_date": "20261112"},
    )
    assert batch.status == "unavailable"
    assert batch.metadata["reason"] == "current_identity_cannot_certify_historical_name"


def test_identity_adapter_records_rights_block_without_network(monkeypatch):
    from data_store import security_identity_adapter as module
    monkeypatch.setattr(
        "data_store.source_rights_gate.check_source_rights",
        lambda *args, **kwargs: SimpleNamespace(allowed=False, reason_code="SOURCE_RIGHTS_PENDING"),
    )
    monkeypatch.setattr(module.requests, "get", lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("network must not run")))
    day = module.datetime.now(module.SHANGHAI_TZ).strftime("%Y%m%d")
    batch = EastmoneySecurityIdentityAdapter().acquire(
        "security_identity", {"ts_codes": ["600000.SH"], "trade_date": day},
    )
    assert batch.status == "blocked_source_rights"
    assert batch.error == "SOURCE_RIGHTS_PENDING"


def test_security_identity_normalization_preserves_market_and_rejects_wrong_suffix():
    from data_store.security_identity_adapter import _normalize_ts_code

    assert _normalize_ts_code("601800") == "601800.SH"
    assert _normalize_ts_code("601800.SH") == "601800.SH"
    assert _normalize_ts_code("000001") == "000001.SZ"
    assert _normalize_ts_code("000001.SZ") == "000001.SZ"
    assert _normalize_ts_code("601800.SZ") == ""
    assert _normalize_ts_code("000001.SH") == ""
