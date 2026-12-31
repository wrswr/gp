from __future__ import annotations
import json, os, sys, time
from datetime import datetime
from zoneinfo import ZoneInfo as _ZoneInfo
_CN_TZ = _ZoneInfo("Asia/Shanghai")
def _cn_now():
    return datetime.now(_CN_TZ)

from pathlib import Path
import httpx

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "lab_tmp" / "onsite_acceptance" / "stage0_sina_600000" / "diagnostic.json"
URL = "http://money.finance.sina.com.cn/quotes_service/api/json_v2.php/CN_MarketData.getKLineData?symbol=sh600000&scale=5&ma=no&datalen=30"
os.environ["TUSHARE_TOKEN"] = ""
for name, value in {
    "KRONOS_PROJECT_ROOT": str(ROOT),
    "KRONOS_USER_DIR": str(ROOT / "lab_tmp" / "user"),
    "KRONOS_SQLITE_PATH": str(ROOT / "lab_tmp" / "diagnostic.sqlite"),
    "KRONOS_DATA_DIR": str(ROOT / "lab_tmp" / "data"),
    "KRONOS_CONFIG_DIR": str(ROOT / "lab_tmp" / "config"),
    "KRONOS_RESULTS_DIR": str(ROOT / "lab_tmp" / "results"),
    "KRONOS_LOGS_DIR": str(ROOT / "lab_tmp" / "logs"),
    "KRONOS_MODELS_DIR": str(ROOT / "lab_tmp" / "models"),
}.items():
    os.environ[name] = value

request_events = 0
def count_request(request: httpx.Request) -> None:
    global request_events
    request_events += 1

started = _cn_now().astimezone().isoformat(timespec="seconds")
t0 = time.monotonic()
status = None
status_class = None
record_count = 0
latest = None
error_type = None
parse_ok = False
transport_retries = None
try:
    with httpx.Client(
        timeout=httpx.Timeout(10.0, connect=3.0, read=5.0, write=3.0, pool=3.0),
        follow_redirects=False,
        trust_env=True,
        event_hooks={"request": [count_request]},
    ) as client:
        transport_retries = client._transport._pool._retries
        if transport_retries != 0:
            raise RuntimeError("transport_retry_configuration_unexpected")
        response = client.get(URL, headers={
            "User-Agent": "Mozilla/5.0",
            "Accept": "application/json,text/plain,*/*",
            "Referer": "https://finance.sina.com.cn/",
        })
        status = response.status_code
        status_class = f"{status // 100}xx"
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, list):
            raise ValueError("response_not_list")
        parse_ok = True
        record_count = len(payload)
        times = []
        for row in payload:
            if isinstance(row, dict):
                value = next((row.get(k) for k in ("day", "date", "datetime", "time", "timestamp") if row.get(k) is not None), None)
                if value is not None:
                    times.append(str(value))
        latest = max(times) if times else None
except Exception as exc:
    error_type = type(exc).__name__

result = {
    "probe": "sina_single_readonly_kline", "symbol": "600000", "interval": "5m",
    "request_events": request_events, "transport_retries": transport_retries,
    "follow_redirects": False, "trust_env": True, "timeout_seconds": 10,
    "http_status": status, "http_status_class": status_class, "error_type": error_type,
    "elapsed_ms": round((time.monotonic() - t0) * 1000, 1),
    "parsed_as_list": parse_ok, "record_count": record_count, "latest_record_time": latest,
    "started_at": started, "finished_at": _cn_now().astimezone().isoformat(timespec="seconds"),
}
OUT.parent.mkdir(parents=True, exist_ok=True)
OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
print(json.dumps(result, ensure_ascii=False))
sys.exit(0 if request_events == 1 and status is not None and 200 <= status < 300 and parse_ok else 1)
