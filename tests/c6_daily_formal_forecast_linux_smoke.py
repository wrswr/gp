"""Offline Linux integration smoke for the signed daily-forecast application path.

Run only in the pinned Kronos smoke image, with this repository and the pinned
mini model artifacts mounted read-only. All market rows and signer evidence
are generated ephemerally inside the container. This validates wiring and
fail-closed behavior; it does not validate source rights or forecast accuracy.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np
import pandas as pd
from model import Kronos, KronosPredictor, KronosTokenizer

from data_store.schema import migrate
from data_store.source_contract_repo import upsert_contract
from webui.services.c6_daily_evidence_resolver import (
    SCHEMA as EVIDENCE_SCHEMA,
    configured_daily_evidence_resolver,
)
from webui.services.daily_forecast_application_service import run_formal_daily_forecast
from webui.services.model_runtime import (
    ModelRuntimeContext,
    load_model_payload,
    run_kronos_daily_bars,
)
from webui.services.user_context import user_scope


SHANGHAI = ZoneInfo("Asia/Shanghai")
USER_ID = "c6-linux-smoke-user"
CODE = "600000.SH"
START = date(2026, 10, 1)
END = date(2026, 11, 2)
PROFILE = {
    "kronos-mini": {
        "name": "Kronos-mini",
        "model_id": "northwind9898/Kronos-mini",
        "tokenizer_id": "northwind9898/Kronos-Tokenizer-2k",
        "context_length": 2048,
        "params": "4.1M",
        "description": "offline integration fixture",
        "local_artifacts": {
            "model_id": "NeoQuasar/Kronos-mini",
            "tokenizer_id": "NeoQuasar/Kronos-Tokenizer-2k",
            "model_revision": "f4e68697d9d5aed55cef5c96aabc3376bcad9f81",
            "tokenizer_revision": "26966d0035065a0cae0ebad7af8ece35bc1fb51c",
            "model_path_env": "LUMO_KRONOS_MINI_MODEL_DIR",
            "tokenizer_path_env": "LUMO_KRONOS_MINI_TOKENIZER_DIR",
            "model_tree_sha256": "eb654743c847176651d643be10fee06795123c8f2eac77852e5b78558bdb2a08",
            "tokenizer_tree_sha256": "2cc932c0c789aedd310cfbd3f3ad04b501157895bc7a4220df15118784547419",
        },
    }
}


def _canonical_hash(value: object) -> str:
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"),
                         ensure_ascii=False, allow_nan=False).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _require(condition: bool, label: str, checks: list[str]) -> None:
    if not condition:
        raise AssertionError(label)
    checks.append(label)


def _business_dates(start: date, end: date) -> list[date]:
    values: list[date] = []
    current = start
    while current <= end:
        if current.weekday() < 5:
            values.append(current)
        current += timedelta(days=1)
    return values


def _signed_evidence(now: datetime, session_dates: list[str]) -> None:
    evidence_root = Path("/etc/lumo-c6/daily-evidence")
    evidence_root.mkdir(parents=True, exist_ok=True)
    os.chmod("/etc/lumo-c6", 0o755)
    os.chmod(evidence_root, 0o755)

    source_contract = {
        "source_id": "synthetic-offline-fixture",
        "dataset": "ohlcv_daily",
        "contract_version": "c6-linux-integration-v1",
        "capability_status": "available",
        "permission_status": "verified",
        "event_time_semantics": "daily_bar_date",
        "receipt_time_semantics": "system_observed_only",
        "adjustment_basis": "qfq",
        "evidence_ref": "synthetic://offline-linux-smoke/source-contract",
        "checked_at": (now - timedelta(minutes=10)).isoformat(timespec="seconds"),
        "valid_until": (now + timedelta(days=30)).isoformat(timespec="seconds"),
    }
    requested_sessions = [item for item in session_dates if item <= END.isoformat()]
    closes = {
        item: datetime.combine(date.fromisoformat(item), time(15, 0), SHANGHAI).isoformat()
        for item in requested_sessions
    }
    bundle = {
        "schema_version": EVIDENCE_SCHEMA,
        "issued_at": (now - timedelta(minutes=5)).isoformat(timespec="seconds"),
        "expires_at": (now + timedelta(days=1)).isoformat(timespec="seconds"),
        "scope": {"user_ids": [USER_ID], "instruments": [CODE]},
        "source_contract": source_contract,
        "calendar": {
            "session_dates": session_dates,
            "session_closes_at": closes,
            "evidence_ref": "synthetic://offline-linux-smoke/calendar",
        },
        "hashes": {
            "adjustment_definition_sha256": hashlib.sha256(b"fixture-qfq-definition").hexdigest(),
            "source_sha256": hashlib.sha256(b"fixture-provider-adapter").hexdigest(),
            "feature_sha256": hashlib.sha256(b"fixture-daily-feature-contract").hexdigest(),
        },
        "feature_available_at": {
            "daily_ohlcv": (now - timedelta(minutes=2)).isoformat(timespec="seconds")
        },
        "max_input_age_seconds": 86400,
    }
    raw = json.dumps(bundle, sort_keys=True, separators=(",", ":"),
                     ensure_ascii=False, allow_nan=False).encode("utf-8")
    temp = Path(tempfile.mkdtemp(prefix="c6-linux-signer-"))
    private_key, public_key = temp / "private.pem", temp / "public.pem"
    payload, signature = temp / "bundle.json", temp / "bundle.sig"
    payload.write_bytes(raw)
    subprocess.run(["openssl", "genpkey", "-algorithm", "ED25519", "-out", str(private_key)],
                   check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10)
    subprocess.run(["openssl", "pkey", "-in", str(private_key), "-pubout", "-out", str(public_key)],
                   check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10)
    subprocess.run(["openssl", "pkeyutl", "-sign", "-rawin", "-inkey", str(private_key),
                    "-in", str(payload), "-out", str(signature)],
                   check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10)
    pub_bytes = public_key.read_bytes()
    files = {
        evidence_root / "approved-signer.sha256": hashlib.sha256(pub_bytes).hexdigest().encode("ascii") + b"\n",
        evidence_root / "source-bundle.json": raw,
        evidence_root / "source-bundle.sig": signature.read_bytes(),
        evidence_root / "approved-signer.pem": pub_bytes,
    }
    for path, data in files.items():
        path.write_bytes(data)
        os.chmod(path, 0o444)
    os.chmod(private_key, 0o600)


def _fixture_database(now: datetime) -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    migrate(conn)
    checked_at = (now - timedelta(minutes=10)).isoformat(timespec="seconds")
    valid_until = (now + timedelta(days=30)).isoformat(timespec="seconds")
    upsert_contract(
        conn,
        source_id="synthetic-offline-fixture",
        dataset="ohlcv_daily",
        contract_version="c6-linux-integration-v1",
        capability_status="available",
        permission_status="verified",
        event_time_semantics="daily_bar_date",
        receipt_time_semantics="system_observed_only",
        adjustment_basis="qfq",
        evidence_ref="synthetic://offline-linux-smoke/source-contract",
        checked_at=checked_at,
        valid_until=valid_until,
    )
    dates = _business_dates(START, END)
    received_at = now.isoformat(timespec="seconds")
    started_at = (now - timedelta(minutes=1)).isoformat(timespec="seconds")
    values_by_day: list[tuple[date, dict[str, float]]] = []
    for index, day in enumerate(dates):
        close = 10.0 + index * 0.025 + 0.08 * np.sin(index / 3.0)
        values_by_day.append((day, {
            "open": float(close * 0.999), "high": float(close * 1.01),
            "low": float(close * 0.99), "close": float(close),
            "volume": float(1000 + index * 10), "amount": float(10000 + index * 100),
        }))
    request_id = "c6-linux-synthetic-request"
    conn.execute(
        """INSERT INTO market_data_fetch_range
           (request_id,dataset,instrument,frequency,requested_start,requested_end,
            source_id,adjustment_basis,coverage_status,row_count,recorded_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
        (request_id, "ohlcv", CODE, "1d", START.isoformat(), END.isoformat(),
         "synthetic-offline-fixture", "qfq", "provider_returned", len(dates), received_at),
    )
    conn.execute(
        """INSERT INTO market_data_fetch_attempt
           (request_id,dataset,instrument,frequency,requested_start,requested_end,
            source_id,status,started_at,finished_at,row_count,error_class,selected,adjustment_basis)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (request_id, "ohlcv", CODE, "1d", START.isoformat(), END.isoformat(),
         "synthetic-offline-fixture", "returned", started_at, received_at,
         len(dates), None, 1, "qfq"),
    )
    for day, values in values_by_day:
        conn.execute(
            """INSERT INTO market_data_observation
               (dataset,instrument,frequency,event_at,source_id,adjustment_basis,
                source_contract_version,received_at,recorded_at,payload_hash,
                open,high,low,close,volume,amount)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            ("ohlcv", CODE, "1d", f"{day.isoformat()} 15:00:00",
             "synthetic-offline-fixture", "qfq", "daily-ohlcv-v1",
             received_at, received_at, _canonical_hash(values), values["open"],
             values["high"], values["low"], values["close"], values["volume"],
             values["amount"]),
        )
    conn.commit()
    return conn


def main() -> None:
    if os.name != "posix" or os.geteuid() != 0:
        raise SystemExit("run this fixture as root inside the isolated Linux container")
    torch_threads = int(os.environ.get("C6_TORCH_THREADS", "1"))
    import torch
    torch.set_num_threads(torch_threads)
    now = datetime.now(SHANGHAI)
    past = _business_dates(START, END)
    future: list[date] = []
    day = END + timedelta(days=1)
    while len(future) < 3:
        if day.weekday() < 5:
            future.append(day)
        day += timedelta(days=1)
    sessions = [item.isoformat() for item in past + future]
    _signed_evidence(now, sessions)
    resolver = configured_daily_evidence_resolver()
    if resolver is None:
        raise AssertionError("linux_signed_resolver_not_configured")

    captured: dict[str, object] = {}
    model_user_root = Path("/tmp/c6-linux-model-user")
    model_user_root.mkdir(parents=True, exist_ok=True)
    context = ModelRuntimeContext(
        model_available=lambda: True,
        get_predictor=lambda: captured.get("predictor"),
        set_loaded_model=lambda tokenizer, model, predictor: captured.update(
            tokenizer=tokenizer, model=model, predictor=predictor),
        available_models=PROFILE,
        user_root=model_user_root,
        kronos_cls=Kronos,
        tokenizer_cls=KronosTokenizer,
        predictor_cls=KronosPredictor,
        pandas=pd,
        load_data_file=lambda _path: (None, "unused"),
        create_prediction_chart=lambda *_args, **_kwargs: "{}",
        save_prediction_results=lambda **_kwargs: None,
        set_loaded_model_descriptor=lambda descriptor: captured.update(descriptor=descriptor),
    )
    load_result, http_status = load_model_payload({"model_key": "kronos-mini", "device": "cpu"}, context)
    if http_status != 200 or not load_result.get("daily_archive_ready"):
        raise AssertionError(f"local_pinned_kronos_load_failed:{load_result}")
    descriptor = captured.get("descriptor")
    predictor = captured.get("predictor")
    if not isinstance(descriptor, dict) or predictor is None:
        raise AssertionError("local_pinned_kronos_identity_or_predictor_missing")

    conn = _fixture_database(now)
    calls = {"connection_factory": 0}

    def connection_factory() -> sqlite3.Connection:
        calls["connection_factory"] += 1
        return conn

    def kronos_runner(records: list[dict], target_dates: list[str]):
        return run_kronos_daily_bars(
            records, target_dates, predictor=predictor, pandas=pd, model_ref=descriptor)

    checks: list[str] = []
    archive_root = Path("/tmp/c6-linux-forecast-archive")
    with user_scope("not-authorized-user"):
        denied = run_formal_daily_forecast(
            code=CODE, requested_start=START.isoformat(), requested_end=END.isoformat(),
            model="KRONOS", evidence_resolver=resolver,
            connection_factory=connection_factory, user_data_root=archive_root / "denied",
            kronos_runner=kronos_runner, kronos_model_ref=descriptor,
        )
    _require(not denied["success"] and not denied["persisted"],
             "out_of_scope_identity_rejected", checks)
    _require(calls["connection_factory"] == 0,
             "out_of_scope_rejected_before_database_access", checks)

    before_changes = conn.total_changes
    with user_scope(USER_ID):
        result = run_formal_daily_forecast(
            code=CODE, requested_start=START.isoformat(), requested_end=END.isoformat(),
            model="KRONOS", evidence_resolver=resolver,
            connection_factory=connection_factory, user_data_root=archive_root / USER_ID,
            kronos_runner=kronos_runner, kronos_model_ref=descriptor,
        )
    if result.get("success") is not True:
        raise AssertionError("formal_forecast_service_rejected_fixture:" + json.dumps(
            {key: result.get(key) for key in ("status", "reasons", "admission")},
            sort_keys=True))
    _require(True, "signed_input_reached_formal_forecast_service", checks)
    _require(result["admission"]["admitted"] is True, "actual_sqlite_input_reader_admitted_fixture", checks)
    _require(conn.total_changes == before_changes, "sqlite_input_read_path_made_no_mutations", checks)
    forecast = result["forecast"]
    _require(len(forecast["horizon_results"]) == 3,
             "pinned_kronos_produced_three_daily_horizons", checks)
    _require(result["persisted"] is True and result["archive"]["status"] == "created",
             "forecast_archived_through_application_repository", checks)
    snapshot_path = Path(result["archive"]["path"]) / "snapshot.jsonl"
    _require(snapshot_path.is_file(), "immutable_snapshot_file_created", checks)
    _require(result["forecast_accuracy_confirmed"] is False
             and result["status"] == "forecast_generated_not_accuracy_confirmed",
             "accuracy_remains_unconfirmed_for_synthetic_rows", checks)
    _require(result["archive"]["path"].startswith(str(archive_root / USER_ID)),
             "archive_written_under_fixture_user_root", checks)

    print(json.dumps({
        "status": "C6_DAILY_FORMAL_LINUX_INTEGRATION_PASS",
        "checks_expected": 10,
        "checks_passed": len(checks),
        "checks": checks,
        "fixture": "synthetic_offline_market_rows_and_ephemeral_signed_evidence",
        "market_rows": len(past),
        "forecast_horizons": 3,
        "model_artifact_source": descriptor["artifact_source"],
        "model_device": descriptor["device"],
        "forecast_accuracy_confirmed": False,
        "network": "disabled_by_container",
        "production_database_or_service": False,
    }, sort_keys=True))
    conn.close()


if __name__ == "__main__":
    main()
