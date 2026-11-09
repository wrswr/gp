"""Offline authenticated daily-forecast API -> real pinned Kronos -> archive smoke.

All market/input/calendar evidence in this check is a synthetic server-side
fixture. The smoke verifies the product code path and must not be read as real
source admission or forecast-effect evidence.
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import os
from pathlib import Path
import socket
import sys
from datetime import datetime

import pandas as pd
import torch
from robyn.testing import TestClient


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
RUN_DIR = ROOT / "lab_tmp" / "c6_kronos_daily_api_archive_smoke_20261103" / datetime.now().strftime("run-%H%M%S")
RUN_DIR.mkdir(parents=True, exist_ok=False)
USER_ROOT = RUN_DIR / "user-data"
USER_ROOT.mkdir()
MODEL_ROOT = ROOT / "lab_tmp" / "c6_kronos_mini_runtime_20261103" / "models"
MODEL_DIR = MODEL_ROOT / "Kronos-mini"
TOKENIZER_DIR = MODEL_ROOT / "Kronos-Tokenizer-2k"
EXPECTED_MODEL_SHA256 = "eb654743c847176651d643be10fee06795123c8f2eac77852e5b78558bdb2a08"
EXPECTED_TOKENIZER_SHA256 = "2cc932c0c789aedd310cfbd3f3ad04b501157895bc7a4220df15118784547419"
TOKEN = "A" * 54
USER_ID = "route-smoke-user"
os.environ["KRONOS_USER_DIR"] = str(USER_ROOT)
os.environ["KRONOS_DATA_DIR"] = str(USER_ROOT / "data")
os.environ["LUMO_KRONOS_MINI_MODEL_DIR"] = str(MODEL_DIR)
os.environ["LUMO_KRONOS_MINI_TOKENIZER_DIR"] = str(TOKENIZER_DIR)
os.environ["OMP_NUM_THREADS"] = "2"
os.environ["MKL_NUM_THREADS"] = "2"
os.environ["OPENBLAS_NUM_THREADS"] = "1"
os.environ["NO_PROXY"] = "*"
os.environ["no_proxy"] = "*"
for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
    os.environ.pop(key, None)
torch.set_num_threads(2)

blocked_network: list[dict[str, str]] = []
_real_getaddrinfo = socket.getaddrinfo
_real_connect = socket.socket.connect
_real_connect_ex = socket.socket.connect_ex


def _is_loopback(host: object) -> bool:
    if host is None:
        return True
    text = str(host).strip("[]").lower().rstrip(".")
    if text == "localhost":
        return True
    try:
        return ipaddress.ip_address(text).is_loopback
    except ValueError:
        return False


def _guard_getaddrinfo(host, *args, **kwargs):
    if not _is_loopback(host):
        blocked_network.append({"operation": "dns", "target": str(host)})
        raise OSError("daily route smoke blocked external DNS")
    return _real_getaddrinfo(host, *args, **kwargs)


def _guard_connect(sock, address):
    host = address[0] if isinstance(address, tuple) and address else address
    if not _is_loopback(host):
        blocked_network.append({"operation": "connect", "target": str(host)})
        raise OSError("daily route smoke blocked external socket")
    return _real_connect(sock, address)


def _guard_connect_ex(sock, address):
    host = address[0] if isinstance(address, tuple) and address else address
    if not _is_loopback(host):
        blocked_network.append({"operation": "connect_ex", "target": str(host)})
        raise OSError("daily route smoke blocked external socket")
    return _real_connect_ex(sock, address)


socket.getaddrinfo = _guard_getaddrinfo
socket.socket.connect = _guard_connect
socket.socket.connect_ex = _guard_connect_ex

# The app import has a legacy background refresher unrelated to C6. Suppress it
# before import, then deny any non-loopback Python socket as a second guard.
from webui.services.market_intelligence import MarketIntelligenceService

MarketIntelligenceService._maybe_refresh_industry_map = lambda self: None
sys.modules.pop("webui.robyn_app", None)
sys.modules.pop("webui.core", None)
import webui.robyn_app as robyn_app
from data_store.daily_forecast_repo import DailyForecastRepository
from data_store import connection as connection_module
from webui.services.model_runtime import _artifact_tree_sha256, run_kronos_daily_bars


class SmokeAuth:
    def user_for_token(self, token: str | None):
        return {"id": USER_ID, "username": "route-smoke"} if token == TOKEN else None


assert _artifact_tree_sha256(MODEL_DIR) == EXPECTED_MODEL_SHA256
assert _artifact_tree_sha256(TOKENIZER_DIR) == EXPECTED_TOKENIZER_SHA256
robyn_app._C6_AUTH_SERVICE = SmokeAuth()
runtime = robyn_app.webui_core._model_runtime_context()
assert runtime.model_available(), "Kronos runtime unavailable"

records = []
dates = pd.bdate_range(end="2026-11-03", periods=64)
for index, day in enumerate(dates):
    close = 10.0 + index * 0.02
    records.append({
        "date": day.strftime("%Y-%m-%d"), "open": close - 0.01,
        "high": close + 0.08, "low": close - 0.08, "close": close,
        "volume": 10000 + index, "amount": (10000 + index) * close,
    })
target_dates = ["2026-11-04", "2026-11-05", "2026-11-06"]
canonical_records = json.dumps(records, sort_keys=True, separators=(",", ":"), allow_nan=False)
read_result = {
    "status": "input_ready_not_accuracy_confirmed",
    "admission": {
        "admitted": True, "status": "input_ready_not_accuracy_confirmed",
        "reasons": [], "forecast_accuracy_confirmed": False,
    },
    "candidate": {
        "data_as_of": records[-1]["date"],
        "input_sha256": hashlib.sha256(canonical_records.encode("utf-8")).hexdigest(),
        "source_id": "synthetic-route-smoke", "received_at": "2026-11-03T16:00:00+08:00",
        "price_adjustment": "qfq",
    },
    "records": records,
    "request_id": "synthetic-route-smoke-request",
    "source_contract_version": "synthetic-route-smoke-v1",
    "storage_schema_version": "daily-ohlcv-v1",
}
calendar_hash = hashlib.sha256(json.dumps(
    target_dates, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()
evidence = {
    "identity_context_verified": True,
    "decision_cutoff": "2026-11-03T16:05:00+08:00",
    "target_calendar": {
        "verified": True, "session_dates": target_dates,
        "calendar_sha256": calendar_hash, "evidence_ref": {"id": "synthetic-calendar"},
    },
    "target_dates": target_dates,
}
robyn_app._C6_DAILY_EVIDENCE_RESOLVER = lambda **_kwargs: evidence

# Keep the production handler and application service. Only inject a harmless
# connection placeholder and synthetic admitted rows; never open the host DB.
connection_module.get_conn = lambda: object()
actual_application_service = robyn_app.run_formal_daily_forecast


def run_with_synthetic_input(**kwargs):
    kwargs["input_reader"] = lambda *_args, **_kwargs: read_result
    return actual_application_service(**kwargs)


robyn_app.run_formal_daily_forecast = run_with_synthetic_input

with TestClient(robyn_app.app) as client:
    loaded = client.post(
        "/api/c6/model/load", json_data={"model_key": "kronos-mini", "device": "cpu"},
        headers={"Authorization": f"Bearer {TOKEN}"},
    )
    forecast_response = client.post(
        "/api/daily-forecast/run",
        json_data={"code": "600000.SH", "requested_start": records[0]["date"],
                   "requested_end": records[-1]["date"], "model": "KRONOS"},
        headers={"Authorization": f"Bearer {TOKEN}"},
    )
    evaluation = client.get(
        "/api/daily-forecast/evaluation", headers={"Authorization": f"Bearer {TOKEN}"},
    )

assert loaded.status_code == 200, loaded.text
assert loaded.json().get("daily_archive_ready") is True, loaded.text
assert forecast_response.status_code == 201, forecast_response.text
body = forecast_response.json()
assert body["success"] is True and body["persisted"] is True, body
assert body["forecast_accuracy_confirmed"] is False
assert body["forecast"]["model_ref"]["weights_sha256"] == EXPECTED_MODEL_SHA256
assert body["forecast"]["model_ref"]["tokenizer_sha256"] == EXPECTED_TOKENIZER_SHA256
assert body["forecast"]["target_contract"]["version"] == "daily-close-target-v1"
assert body["target_contract_compatibility"]["p3_target_version"] == "daily-close-target-v1"
assert body["target_contract_compatibility"]["f2_target_version"] == "close-session-return-v1"
assert body["target_contract_compatibility"]["evidence_status"] == "not_confirmed"
assert evaluation.status_code == 200, evaluation.text
assert evaluation.json()["requested_forecast_denominator"] == 1, evaluation.text
assert evaluation.json()["effect_status"] == "not_confirmed", evaluation.text

archive_root = USER_ROOT / "accounts" / USER_ID / "data"
archived = DailyForecastRepository(archive_root).get_snapshot(body["forecast"]["forecast_id"])
assert archived["forecast_id"] == body["archive"]["forecast_id"]
assert archived["idempotency_hash"] == body["archive"]["idempotency_hash"]
assert len(archived["horizon_results"]) == 3
assert all(item["label_state"] == "pending" for item in archived["horizon_results"])
assert not blocked_network, blocked_network

result = {
    "status": "passed",
    "scope": "actual authenticated Robyn load/formal-daily/evaluation routes + actual application service + actual pinned Kronos predictor + temporary account archive",
    "input_kind": "synthetic_server_side_rows_and_calendar_fixture",
    "source_evidence_kind": "injected_synthetic_test_evidence_not_real_provenance",
    "http_statuses": {
        "model_load": loaded.status_code,
        "formal_forecast": forecast_response.status_code,
        "evaluation": evaluation.status_code,
    },
    "model_sha256": EXPECTED_MODEL_SHA256,
    "tokenizer_sha256": EXPECTED_TOKENIZER_SHA256,
    "input_rows": len(records),
    "forecast_horizons": len(archived["horizon_results"]),
    "archive_readback_hash_matches": True,
    "effect_status": evaluation.json()["effect_status"],
    "forecast_accuracy_confirmed": body["forecast_accuracy_confirmed"],
    "non_loopback_python_socket_attempts": blocked_network,
    "temporary_user_root": str(USER_ROOT),
}
result_path = RUN_DIR / "result.json"
result_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
digest = hashlib.sha256(result_path.read_bytes()).hexdigest()
(RUN_DIR / "result.sha256").write_text(f"{digest}  result.json\n", encoding="ascii")
print("C6_KRONOS_DAILY_API_ARCHIVE_SMOKE_PASSED routes=3 input_rows=64 horizons=3 python_socket_attempts=0")
print(f"RESULT={result_path}")
print(f"RESULT_SHA256={digest}")
