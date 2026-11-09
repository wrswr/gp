"""Offline HTTP-route smoke for the real Linux signed-evidence path.

Uses the current mounted application source and Robyn TestClient in an
isolated app image. Rows, signer and source/calendar evidence are generated
inside the container. B1 exercises routing/input/archive wiring; it is not a
real-data or forecast-accuracy test.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import sys
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

SHANGHAI = ZoneInfo("Asia/Shanghai")
BASE_USER_ROOT = Path("/tmp/c6-robyn-daily-route")
USER_ID = "c6-robyn-route-user"
OTHER_USER_ID = "c6-robyn-out-of-scope-user"
TOKEN = "R" * 54
OTHER_TOKEN = "S" * 54
CODE = "600000.SH"
START = date(2026, 10, 1)
END = date(2026, 11, 2)


def _hash(value: object) -> str:
    return hashlib.sha256(json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        allow_nan=False).encode("utf-8")).hexdigest()


def _require(condition: bool, label: str, checks: list[str]) -> None:
    if not condition:
        raise AssertionError(label)
    checks.append(label)


def _weekdays(start: date, end: date) -> list[date]:
    result = []
    day = start
    while day <= end:
        if day.weekday() < 5:
            result.append(day)
        day += timedelta(days=1)
    return result


def _install_ephemeral_signed_bundle(now: datetime, session_dates: list[str]) -> None:
    evidence_dir = Path("/etc/lumo-c6/daily-evidence")
    evidence_dir.mkdir(parents=True, exist_ok=True)
    os.chmod("/etc/lumo-c6", 0o755)
    os.chmod(evidence_dir, 0o755)
    source_contract = {
        "source_id": "synthetic-robyn-route-fixture",
        "dataset": "ohlcv_daily",
        "contract_version": "c6-robyn-route-v1",
        "capability_status": "available",
        "permission_status": "verified",
        "event_time_semantics": "daily_bar_date",
        "receipt_time_semantics": "system_observed_only",
        "adjustment_basis": "qfq",
        "evidence_ref": "synthetic://robyn-route/source-contract",
        "checked_at": (now - timedelta(minutes=10)).isoformat(timespec="seconds"),
        "valid_until": (now + timedelta(days=30)).isoformat(timespec="seconds"),
    }
    requested_sessions = [item for item in session_dates if item <= END.isoformat()]
    closes = {
        item: datetime.combine(date.fromisoformat(item), time(15, 0), SHANGHAI).isoformat()
        for item in requested_sessions
    }
    bundle = {
        "schema_version": "lumo-c6-daily-source-evidence-v1",
        "issued_at": (now - timedelta(minutes=5)).isoformat(timespec="seconds"),
        "expires_at": (now + timedelta(days=1)).isoformat(timespec="seconds"),
        "scope": {"user_ids": [USER_ID], "instruments": [CODE]},
        "source_contract": source_contract,
        "calendar": {
            "session_dates": session_dates,
            "session_closes_at": closes,
            "evidence_ref": "synthetic://robyn-route/calendar",
        },
        "hashes": {
            "adjustment_definition_sha256": hashlib.sha256(b"fixture-qfq-definition").hexdigest(),
            "source_sha256": hashlib.sha256(b"fixture-adapter").hexdigest(),
            "feature_sha256": hashlib.sha256(b"fixture-feature-contract").hexdigest(),
        },
        "feature_available_at": {
            "daily_ohlcv": (now - timedelta(minutes=2)).isoformat(timespec="seconds")
        },
        "max_input_age_seconds": 86400,
    }
    raw = json.dumps(bundle, sort_keys=True, separators=(",", ":"),
                     ensure_ascii=False, allow_nan=False).encode("utf-8")
    key_dir = Path(tempfile.mkdtemp(prefix="c6-robyn-route-key-"))
    private_key, public_key = key_dir / "private.pem", key_dir / "public.pem"
    payload, signature = key_dir / "bundle.json", key_dir / "bundle.sig"
    payload.write_bytes(raw)
    subprocess.run(["openssl", "genpkey", "-algorithm", "ED25519", "-out", str(private_key)],
                   check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10)
    subprocess.run(["openssl", "pkey", "-in", str(private_key), "-pubout", "-out", str(public_key)],
                   check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10)
    subprocess.run(["openssl", "pkeyutl", "-sign", "-rawin", "-inkey", str(private_key),
                    "-in", str(payload), "-out", str(signature)],
                   check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10)
    public = public_key.read_bytes()
    files = {
        evidence_dir / "approved-signer.sha256": hashlib.sha256(public).hexdigest().encode("ascii") + b"\n",
        evidence_dir / "source-bundle.json": raw,
        evidence_dir / "source-bundle.sig": signature.read_bytes(),
        evidence_dir / "approved-signer.pem": public,
    }
    for path, content in files.items():
        path.write_bytes(content)
        os.chmod(path, 0o444)
    os.chmod(private_key, 0o600)


def _fixture_db(now: datetime) -> sqlite3.Connection:
    from data_store.schema import migrate
    from data_store.source_contract_repo import upsert_contract

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    migrate(conn)
    upsert_contract(
        conn, source_id="synthetic-robyn-route-fixture", dataset="ohlcv_daily",
        contract_version="c6-robyn-route-v1", capability_status="available",
        permission_status="verified", event_time_semantics="daily_bar_date",
        receipt_time_semantics="system_observed_only", adjustment_basis="qfq",
        evidence_ref="synthetic://robyn-route/source-contract",
        checked_at=(now - timedelta(minutes=10)).isoformat(timespec="seconds"),
        valid_until=(now + timedelta(days=30)).isoformat(timespec="seconds"),
    )
    sessions = _weekdays(START, END)
    received = now.isoformat(timespec="seconds")
    started = (now - timedelta(minutes=1)).isoformat(timespec="seconds")
    request_id = "c6-robyn-route-synthetic-fetch"
    conn.execute(
        """INSERT INTO market_data_fetch_range
           (request_id,dataset,instrument,frequency,requested_start,requested_end,
            source_id,adjustment_basis,coverage_status,row_count,recorded_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
        (request_id, "ohlcv", CODE, "1d", START.isoformat(), END.isoformat(),
         "synthetic-robyn-route-fixture", "qfq", "provider_returned", len(sessions), received),
    )
    conn.execute(
        """INSERT INTO market_data_fetch_attempt
           (request_id,dataset,instrument,frequency,requested_start,requested_end,
            source_id,status,started_at,finished_at,row_count,error_class,selected,adjustment_basis)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (request_id, "ohlcv", CODE, "1d", START.isoformat(), END.isoformat(),
         "synthetic-robyn-route-fixture", "returned", started, received,
         len(sessions), None, 1, "qfq"),
    )
    for index, day in enumerate(sessions):
        close = 10.0 + index * 0.025 + 0.08 * __import__("math").sin(index / 3.0)
        values = {"open": close * .999, "high": close * 1.01, "low": close * .99,
                  "close": close, "volume": 1000.0 + index * 10,
                  "amount": 10000.0 + index * 100}
        conn.execute(
            """INSERT INTO market_data_observation
               (dataset,instrument,frequency,event_at,source_id,adjustment_basis,
                source_contract_version,received_at,recorded_at,payload_hash,
                open,high,low,close,volume,amount)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            ("ohlcv", CODE, "1d", f"{day.isoformat()} 15:00:00",
             "synthetic-robyn-route-fixture", "qfq", "daily-ohlcv-v1",
             received, received, _hash(values), values["open"], values["high"],
             values["low"], values["close"], values["volume"], values["amount"]),
        )
    conn.commit()
    return conn


class _FakeAuth:
    def user_for_token(self, token: str | None):
        mapping = {
            TOKEN: {"id": USER_ID, "username": "route-fixture"},
            OTHER_TOKEN: {"id": OTHER_USER_ID, "username": "out-of-scope"},
        }
        return mapping.get(token)


def main() -> None:
    if os.name != "posix" or os.geteuid() != 0:
        raise SystemExit("run as root only inside the isolated container to provision tmpfs evidence")
    os.environ["KRONOS_DISABLE_TORCH"] = "1"
    os.environ["KRONOS_USER_DIR"] = str(BASE_USER_ROOT)
    os.environ["KRONOS_DATA_DIR"] = str(BASE_USER_ROOT / "data")
    os.environ["KRONOS_SQLITE_PATH"] = str(BASE_USER_ROOT / "data" / "lumo_data.sqlite")
    os.environ["KRONOS_RESULTS_DIR"] = str(BASE_USER_ROOT / "results")
    os.environ["KRONOS_CONFIG_DIR"] = str(BASE_USER_ROOT / "config")
    os.environ["KRONOS_PROJECT_ROOT"] = str(ROOT)
    os.environ["HF_HOME"] = str(BASE_USER_ROOT / "models" / "huggingface")
    os.environ["MODELSCOPE_CACHE"] = str(BASE_USER_ROOT / "models" / "modelscope")
    os.environ["NO_PROXY"] = "*"
    os.environ["no_proxy"] = "*"
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        os.environ.pop(key, None)
    BASE_USER_ROOT.mkdir(parents=True, exist_ok=True)
    os.chmod(BASE_USER_ROOT, 0o777)

    # Suppress the app's unrelated import-time background industry refresh.
    from webui.services.market_intelligence import MarketIntelligenceService
    MarketIntelligenceService._maybe_refresh_industry_map = lambda _self: None
    import webui.robyn_app as robyn_app
    from robyn.testing import TestClient
    from data_store import connection as connection_module
    from data_store.connection import db_path as current_db_path
    from data_store.daily_forecast_repo import DailyForecastRepository

    now = datetime.now(SHANGHAI)
    past_sessions = _weekdays(START, END)
    targets: list[date] = []
    day = END + timedelta(days=1)
    while len(targets) < 3:
        if day.weekday() < 5:
            targets.append(day)
        day += timedelta(days=1)
    session_dates = [item.isoformat() for item in past_sessions + targets]
    _install_ephemeral_signed_bundle(now, session_dates)
    conn = _fixture_db(now)
    opened_path_requests: list[str] = []

    def get_conn_fixture():
        opened_path_requests.append(str(current_db_path().resolve()))
        return conn

    # Evidence provisioning above needs root for root-owned files under /etc.
    # Exercise the actual app routes as an unprivileged container identity.
    os.setgroups([])
    os.setgid(65534)
    os.setuid(65534)

    connection_module.get_conn = get_conn_fixture
    robyn_app._C6_AUTH_SERVICE = _FakeAuth()
    robyn_app._C6_DAILY_EVIDENCE_RESOLVER = None

    checks: list[str] = []
    _require(os.geteuid() == 65534 and os.getegid() == 65534,
             "robyn_http_routes_run_as_unprivileged_uid", checks)
    baseline_changes = conn.total_changes
    with TestClient(robyn_app.app) as client:
        unauthorized = client.post(
            "/api/daily-forecast/run",
            json_data={"code": CODE, "requested_start": START.isoformat(),
                       "requested_end": END.isoformat(), "model": "B1"},
        )
        _require(unauthorized.status_code == 401,
                 "unauthenticated_http_request_rejected", checks)
        _require(len(opened_path_requests) == 0,
                 "unauthenticated_request_did_not_open_database", checks)

        denied = client.post(
            "/api/daily-forecast/run",
            json_data={"code": CODE, "requested_start": START.isoformat(),
                       "requested_end": END.isoformat(), "model": "B1",
                       "evidence": {"identity_context_verified": True,
                                    "source_contract_version": "client-spoof"}},
            headers={"Authorization": f"Bearer {OTHER_TOKEN}"},
        )
        _require(denied.status_code == 409 and
                 "trusted_daily_evidence_unavailable" in denied.json().get("reasons", []),
                 "signed_bundle_scope_rejected_other_authenticated_user", checks)
        _require(len(opened_path_requests) == 0,
                 "out_of_scope_http_request_did_not_open_database", checks)

        valid = client.post(
            "/api/daily-forecast/run",
            json_data={"code": CODE, "requested_start": START.isoformat(),
                       "requested_end": END.isoformat(), "model": "B1",
                       "evidence": {"identity_context_verified": True,
                                    "source_contract_version": "client-spoof"}},
            headers={"Authorization": f"Bearer {TOKEN}"},
        )
        body = valid.json()
        _require(valid.status_code == 201 and body.get("success") is True,
                 "signed_linux_http_route_completed_formal_forecast", checks)
        _require(body["admission"]["admitted"] is True,
                 "actual_sqlite_reader_admitted_signed_fixture", checks)
        _require(len(opened_path_requests) == 1,
                 "database_opened_only_after_auth_and_signed_scope", checks)
        expected_account_db = (BASE_USER_ROOT / "accounts" / USER_ID / "data" / "lumo_data.sqlite").resolve()
        _require(Path(opened_path_requests[0]).resolve() == expected_account_db,
                 "request_identity_selected_isolated_account_db_path", checks)
        _require(conn.total_changes == baseline_changes,
                 "formal_route_market_read_did_not_mutate_sqlite", checks)
        _require(body["forecast_accuracy_confirmed"] is False,
                 "forecast_accuracy_not_confirmed_for_synthetic_fixture", checks)
        _require(len(body["forecast"]["horizon_results"]) == 3,
                 "formal_route_produced_three_forecast_horizons", checks)

        evaluation = client.get(
            "/api/daily-forecast/evaluation",
            headers={"Authorization": f"Bearer {TOKEN}"},
        )
        _require(evaluation.status_code == 200 and
                 evaluation.json().get("effect_status") == "not_confirmed",
                 "evaluation_route_kept_effect_unconfirmed", checks)

    archive_root = BASE_USER_ROOT / "accounts" / USER_ID / "data"
    forecast_id = body["forecast"]["forecast_id"]
    archived = DailyForecastRepository(archive_root).get_snapshot(forecast_id)
    _require(archived["forecast_id"] == forecast_id and
             archived["idempotency_hash"] == body["archive"]["idempotency_hash"],
             "authenticated_route_archive_readback_identity_matches", checks)
    conn.close()
    print(json.dumps({
        "status": "C6_DAILY_FORMAL_ROBYN_LINUX_ROUTE_PASS",
        "checks_expected": 14,
        "checks_passed": len(checks),
        "checks": checks,
        "http": {"unauthenticated": unauthorized.status_code,
                 "out_of_scope": denied.status_code, "valid": valid.status_code,
                 "evaluation": evaluation.status_code},
        "fixture": "synthetic_offline_rows_and_ephemeral_ed25519_bundle",
        "input_rows": len(past_sessions),
        "forecast_horizons": 3,
        "forecast_accuracy_confirmed": False,
        "effect_status": evaluation.json()["effect_status"],
        "network": "disabled_by_container",
        "production_database_or_service": False,
    }, sort_keys=True))


if __name__ == "__main__":
    main()
