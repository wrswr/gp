"""Offline smoke of the actual C6 model-load route with hash-pinned local weights."""
from __future__ import annotations

import hashlib
import ipaddress
import json
import os
from pathlib import Path
import socket
import sys
from datetime import datetime


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
RUN_DIR = ROOT / "lab_tmp" / "c6_kronos_real_model_route_smoke_20261103" / datetime.now().strftime("run-%H%M%S")
RUN_DIR.mkdir(parents=True, exist_ok=False)
USER_ROOT = RUN_DIR / "user-data"
USER_ROOT.mkdir()
MODEL_ROOT = ROOT / "lab_tmp" / "c6_kronos_mini_runtime_20261103" / "models"
MODEL_DIR = MODEL_ROOT / "Kronos-mini"
TOKENIZER_DIR = MODEL_ROOT / "Kronos-Tokenizer-2k"
EXPECTED_MODEL_SHA256 = "eb654743c847176651d643be10fee06795123c8f2eac77852e5b78558bdb2a08"
EXPECTED_TOKENIZER_SHA256 = "2cc932c0c789aedd310cfbd3f3ad04b501157895bc7a4220df15118784547419"
os.environ["KRONOS_USER_DIR"] = str(USER_ROOT)
os.environ["KRONOS_DATA_DIR"] = str(USER_ROOT / "data")
os.environ.pop("KRONOS_DISABLE_TORCH", None)
os.environ["LUMO_KRONOS_MINI_MODEL_DIR"] = str(MODEL_DIR)
os.environ["LUMO_KRONOS_MINI_TOKENIZER_DIR"] = str(TOKENIZER_DIR)
os.environ["OMP_NUM_THREADS"] = "2"
os.environ["MKL_NUM_THREADS"] = "2"
os.environ["OPENBLAS_NUM_THREADS"] = "1"
os.environ["NO_PROXY"] = "*"
os.environ["no_proxy"] = "*"
for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
    os.environ.pop(key, None)

# Defense in depth: local hash-pinned files are sufficient; deny external Python sockets.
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
        raise OSError("offline model-route smoke blocked external DNS lookup")
    return _real_getaddrinfo(host, *args, **kwargs)


def _guard_connect(sock, address):
    host = address[0] if isinstance(address, tuple) and address else address
    if not _is_loopback(host):
        blocked_network.append({"operation": "connect", "target": str(host)})
        raise OSError("offline model-route smoke blocked external socket connect")
    return _real_connect(sock, address)


def _guard_connect_ex(sock, address):
    host = address[0] if isinstance(address, tuple) and address else address
    if not _is_loopback(host):
        blocked_network.append({"operation": "connect_ex", "target": str(host)})
        raise OSError("offline model-route smoke blocked external socket connect_ex")
    return _real_connect_ex(sock, address)


socket.getaddrinfo = _guard_getaddrinfo
socket.socket.connect = _guard_connect
socket.socket.connect_ex = _guard_connect_ex

# Prevent the unrelated, pre-existing startup warmer from launching a market fetch.
from webui.services.market_intelligence import MarketIntelligenceService

MarketIntelligenceService._maybe_refresh_industry_map = lambda self: None
sys.modules.pop("webui.robyn_app", None)
sys.modules.pop("webui.core", None)
import webui.robyn_app as robyn_app
from robyn.testing import TestClient
from webui.services.model_runtime import _artifact_tree_sha256, run_kronos_daily_bars


class SmokeAuth:
    token = "A" * 54

    def user_for_token(self, token: str | None):
        return {"id": "route-smoke-user", "username": "route-smoke"} if token == self.token else None


def _finite(value: float) -> bool:
    return isinstance(value, (int, float)) and value == value and abs(value) != float("inf")


def _rss_bytes() -> int:
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        class ProcessMemoryCounters(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        counters = ProcessMemoryCounters()
        counters.cb = ctypes.sizeof(counters)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        psapi = ctypes.WinDLL("psapi", use_last_error=True)
        psapi.GetProcessMemoryInfo.argtypes = (
            wintypes.HANDLE, ctypes.POINTER(ProcessMemoryCounters), wintypes.DWORD,
        )
        psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
        ok = psapi.GetProcessMemoryInfo(kernel32.GetCurrentProcess(), ctypes.byref(counters), counters.cb)
        if not ok:
            raise OSError("GetProcessMemoryInfo failed")
        return int(counters.WorkingSetSize)
    import resource
    value = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return int(value * (1024 if value < 10**10 else 1))


assert _artifact_tree_sha256(MODEL_DIR) == EXPECTED_MODEL_SHA256
assert _artifact_tree_sha256(TOKENIZER_DIR) == EXPECTED_TOKENIZER_SHA256
robyn_app._C6_AUTH_SERVICE = SmokeAuth()
runtime = robyn_app.webui_core._model_runtime_context()
assert runtime.model_available(), "repository Kronos implementation did not import"
import torch

torch.set_num_threads(2)
memory_before = _rss_bytes()
with TestClient(robyn_app.app) as client:
    response = client.post(
        "/api/c6/model/load",
        json_data={"model_key": "kronos-mini", "device": "cpu"},
        headers={"Authorization": f"Bearer {SmokeAuth.token}"},
    )
assert response.status_code == 200, response.text
payload = response.json()
assert payload.get("success") is True, payload
assert payload.get("daily_archive_ready") is True, payload
assert payload["model_info"]["artifact_sha256"] == EXPECTED_MODEL_SHA256
assert payload["model_info"]["tokenizer_sha256"] == EXPECTED_TOKENIZER_SHA256

loaded_runtime = robyn_app.webui_core._model_runtime_context()
predictor = loaded_runtime.get_predictor()
descriptor = loaded_runtime.get_loaded_model_descriptor()
assert predictor is not None and descriptor is not None
import pandas as pd

dates = pd.bdate_range("2026-01-05", periods=67)
records = []
for index, day in enumerate(dates[:64]):
    close = 10.0 + index * 0.02
    records.append({"date": day.strftime("%Y-%m-%d"), "open": close - 0.01,
                    "high": close + 0.08, "low": close - 0.08,
                    "close": close, "volume": 10000 + index})
bars, used_descriptor = run_kronos_daily_bars(
    records,
    [day.strftime("%Y-%m-%d") for day in dates[64:67]],
    predictor=predictor,
    pandas=pd,
    model_ref=descriptor,
)
assert len(bars) == 3 and all(_finite(row["close"]) for row in bars), bars
assert used_descriptor["weights_sha256"] == EXPECTED_MODEL_SHA256
assert used_descriptor["tokenizer_sha256"] == EXPECTED_TOKENIZER_SHA256
assert not blocked_network, blocked_network
assert not (USER_ROOT / "data" / "daily_forecasts.sqlite").exists(), "smoke must not archive a forecast"
memory_after = _rss_bytes()

result = {
    "status": "passed",
    "scope": "actual authenticated Robyn model-load route + actual local Kronos-mini inference helper",
    "data_kind": "synthetic_daily_ohlcv",
    "model_source": "local_hash_pinned",
    "model_sha256": EXPECTED_MODEL_SHA256,
    "tokenizer_sha256": EXPECTED_TOKENIZER_SHA256,
    "device": "cpu",
    "http_status": response.status_code,
    "daily_archive_ready": payload["daily_archive_ready"],
    "synthetic_input_rows": len(records),
    "forecast_rows": len(bars),
    "forecast_closes_finite": True,
    "archive_created": False,
    "non_loopback_python_socket_attempts": blocked_network,
    "rss_before_bytes": memory_before,
    "rss_after_bytes": memory_after,
    "user_root": str(USER_ROOT),
}
result_path = RUN_DIR / "result.json"
result_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
digest = hashlib.sha256(result_path.read_bytes()).hexdigest()
(RUN_DIR / "result.sha256").write_text(f"{digest}  result.json\n", encoding="ascii")
print(f"C6_KRONOS_REAL_MODEL_ROUTE_SMOKE_PASSED input_rows={len(records)} forecast_rows={len(bars)} python_socket_attempts=0")
print(f"RESULT={result_path}")
print(f"RESULT_SHA256={digest}")
