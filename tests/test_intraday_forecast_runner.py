from __future__ import annotations

import datetime as dt
import base64
import importlib.util
import json
import os
import subprocess
import sys
import socket
import sqlite3
import tempfile
import time
import unittest
import traceback
import uuid
from types import SimpleNamespace
import gc
from pathlib import Path
from urllib.parse import urlsplit
from unittest.mock import patch
import httpx

from data_store.capture_task_repo import CaptureTaskRepository
from webui.services.market_intelligence import MarketIntelligenceService
with patch.object(MarketIntelligenceService, "_maybe_refresh_industry_map", lambda _self: None):
    from scripts import intraday_forecast_monitor as monitor
from scripts import intraday_forecast_runner as runner

NETWORK_GUARD_LOG = Path(__file__).resolve().parents[1] / "lab_tmp" / "intraday_runner_network_guard_20261024.jsonl"
WORKING_ROOT = Path(__file__).resolve().parents[1]
COORDINATION_ROOT = (WORKING_ROOT / "lab_tmp").resolve()


def _pool_file(path: Path, codes=("600000", "000001"), version="test-v1") -> Path:
    payload = {
        "selection_purpose": "capacity_research",
        "selection_version": version,
        "stocks": [{"code": code, "name": f"测试{code}"} for code in codes],
    }
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


class IntradayForecastRunnerTests(unittest.TestCase):
    def setUp(self):
        COORDINATION_ROOT.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix="runner-", dir=COORDINATION_ROOT)
        self.tmp = Path(self.temp.name)
        self.assertTrue(self.tmp.resolve().is_relative_to(COORDINATION_ROOT))
        self._observed_artifact_paths = set()
        self.network_attempts = []
        self._open_connections = []
        # The production monitor lazily starts a daemon that fetches Sina's
        # industry map while writing reports. These runner tests use fixture
        # data and must stay completely offline, so disable only that refresh.
        self._industry_refresh_patch = patch.object(
            type(monitor.MARKET_SERVICE), "_maybe_refresh_industry_map", lambda _self: None
        )
        self._industry_refresh_patch.start()
        self.addCleanup(self._industry_refresh_patch.stop)

        def blocked_connect(_sock, address):
            self.network_attempts.append({**self._network_target(address), "stack": traceback.format_stack(limit=40)})
            raise OSError("network disabled by intraday runner test guard")

        def blocked_create_connection(address, *args, **kwargs):
            self.network_attempts.append({**self._network_target(address), "stack": traceback.format_stack(limit=40)})
            raise OSError("network disabled by intraday runner test guard")

        def blocked_dns(host, *args, **kwargs):
            self.network_attempts.append({"dns_host": str(host)[:200], "stack": traceback.format_stack(limit=40)})
            raise OSError("DNS/network disabled by intraday runner test guard")

        def blocked_httpx(_client, method, url, *args, **kwargs):
            parts = urlsplit(str(url))
            self.network_attempts.append({
                "httpx_method": str(method), "host": parts.hostname, "path": parts.path,
                "stack": traceback.format_stack(limit=40),
            })
            raise OSError("httpx disabled by intraday runner test guard")

        self._network_patches = [
            patch.object(socket.socket, "connect", blocked_connect),
            patch.object(socket.socket, "connect_ex", blocked_connect),
            patch("socket.create_connection", blocked_create_connection),
            patch("socket.getaddrinfo", blocked_dns),
            patch("socket.gethostbyname", blocked_dns),
            patch.object(httpx.Client, "request", blocked_httpx),
            patch.object(httpx.AsyncClient, "request", blocked_httpx),
        ]
        for item in self._network_patches:
            item.start()
        self.addCleanup(lambda: [item.stop() for item in reversed(self._network_patches)])

    @staticmethod
    def _network_target(address):
        if isinstance(address, tuple) and address:
            return {"host": str(address[0]), "port": address[1] if len(address) > 1 else None}
        return {"target": str(address)[:200]}

    def _record_artifact_tree(self, root: Path) -> None:
        paths = [root, *root.rglob("*")]
        for path in paths:
            resolved = path.resolve()
            self.assertTrue(resolved.is_relative_to(COORDINATION_ROOT), f"artifact escaped coordination root: {resolved}")
            self._observed_artifact_paths.add(str(resolved))

    class _MonkeyPatch:
        def __init__(self):
            self._undo = []

        def setattr(self, target, name, value):
            old = getattr(target, name)
            self._undo.append(lambda: setattr(target, name, old))
            setattr(target, name, value)

        def setenv(self, name, value):
            existed = name in os.environ
            old = os.environ.get(name)
            self._undo.append(lambda: os.environ.__setitem__(name, old) if existed else os.environ.pop(name, None))
            os.environ[name] = str(value)

        def delenv(self, name, raising=True):
            existed = name in os.environ
            old = os.environ.get(name)
            if not existed and raising:
                raise KeyError(name)
            self._undo.append(lambda: os.environ.__setitem__(name, old) if existed else os.environ.pop(name, None))
            os.environ.pop(name, None)

        def undo(self):
            for restore in reversed(self._undo):
                restore()
            self._undo.clear()

    def tearDown(self):
        existing_paths = {self.tmp.resolve(), *(path.resolve() for path in self.tmp.rglob("*"))}
        existing_paths.update(Path(path) for path in self._observed_artifact_paths)
        existing_paths = list(existing_paths)
        escaped_paths = [str(path) for path in existing_paths if not path.is_relative_to(COORDINATION_ROOT)]
        category_paths = {
            "sqlite_db": [str(path) for path in existing_paths if path.suffix.lower() in {".sqlite", ".db"}],
            "results": [str(path) for path in existing_paths if "results" in {part.lower() for part in path.parts}],
            "state": [str(path) for path in existing_paths if any(part.lower() == "state" or part.lower().startswith("state-") for part in path.parts)],
            "logs": [str(path) for path in existing_paths if "logs" in {part.lower() for part in path.parts} or path.suffix.lower() == ".log"],
        }
        NETWORK_GUARD_LOG.parent.mkdir(parents=True, exist_ok=True)
        with NETWORK_GUARD_LOG.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({
                "test": self.id(), "network_attempt_count": len(self.network_attempts),
                "attempts": self.network_attempts, "coordination_root": str(COORDINATION_ROOT),
                "temp_root": str(self.tmp.resolve()), "artifact_paths": category_paths,
                "escaped_paths": escaped_paths,
            }, ensure_ascii=False) + "\n")
        try:
            self.assertEqual(escaped_paths, [], "test artifact path escaped the coordination root")
            self.assertEqual(self.network_attempts, [], "unit test attempted external network; see durable network guard log")
        finally:
            for connection in self._open_connections:
                connection.close()
            gc.collect()
            self.temp.cleanup()

    def test_repo_baseline_control_legacy_ignores_different_candidate_pool_for_existing_key(self):
        repo = CaptureTaskRepository(self.tmp / "baseline.sqlite")
        now = dt.datetime(2026, 10, 24, 10, tzinfo=dt.timezone.utc)
        first, _ = repo.get_or_create_active_run(
            idempotency_key="campaign:baseline:2026-10-26:test-v1", trade_date="2026-10-26",
            pool=[{"code": "600000", "name": "A"}], seed=1, selection_version="test-v1", now=now,
        )
        second, created = repo.get_or_create_active_run(
            idempotency_key="campaign:baseline:2026-10-26:test-v1", trade_date="2026-10-26",
            pool=[{"code": "600001", "name": "B"}], seed=2, selection_version="test-v1", now=now,
        )
        self.assertFalse(created)
        self.assertEqual(second["pool"][0]["code"], "600000")
        self.assertEqual(second["pool_sha256"], first["pool_sha256"])

    def test_pool_contract_separates_campaign_hash_from_repository_hash(self):
        pool = _pool_file(self.tmp / "pool.json")
        payload, campaign_hash, repo_hash = runner._load_pool_file(pool)
        stocks, monitor_repo_hash, monitor_campaign_hash = monitor._load_frozen_capacity_pool(pool)
        self.assertEqual(payload["selection_purpose"], "capacity_research")
        self.assertEqual(stocks, payload["stocks"])
        self.assertEqual(campaign_hash, monitor_campaign_hash)
        self.assertEqual(repo_hash, monitor_repo_hash)
        self.assertNotEqual(campaign_hash, repo_hash)

    def test_invalid_pool_is_rejected_without_filtering_or_reselection(self):
        for index, codes in enumerate((("600000", "600000"), ("300001",), ("600000", ""))):
            with self.subTest(codes=codes):
                path = _pool_file(self.tmp / f"bad-{index}.json", codes=codes)
                with self.assertRaises(runner.RunnerError):
                    runner._load_pool_file(path)

    def test_five_day_campaign_resumes_after_crash_without_replaying_completed_day(self):
        days = [f"2026-10-{day}" for day in range(26, 31)]
        pool_file = _pool_file(self.tmp / "input-pool.json")
        monitor_script = self.tmp / "monitor.py"
        monitor_script.write_text("# injected launcher target\n", encoding="utf-8")
        campaign_hash = runner._load_pool_file(pool_file)[1]
        repository_hash = runner._load_pool_file(pool_file)[2]
        now = {"value": dt.datetime(2026, 10, 26, 9, 30, tzinfo=runner.TZ)}
        launches = []
        launched_days = []
        crash_second_day_once = {"value": True}

        def fake_sleep(_seconds):
            now["value"] += dt.timedelta(days=1)

        def fake_schedule_wait(_seconds, *, sleep_fn, stop_check):
            if stop_check():
                return False
            sleep_fn(_seconds)
            return True

        def fake_launcher(argv, log_path, *, stop_check):
            day = argv[argv.index("--trade-date") + 1]
            launches.append(argv)
            launched_days.append(day)
            if day == days[1] and crash_second_day_once["value"]:
                crash_second_day_once["value"] = False
                raise KeyboardInterrupt("simulated runner process interruption")
            results = self.tmp / "runtime" / "results"
            results.mkdir(parents=True, exist_ok=True)
            (results / f"intraday_monitor_{day.replace('-', '')}_manifest.json").write_text(json.dumps({
                "status": "finished", "campaign_id": "audit-202610",
                "campaign_pool_sha256": campaign_hash, "pool_sha256": repository_hash, "monitor_date": day,
            }), encoding="utf-8")
            return {"returncode": 0, "stopped": False}

        args = dict(
            campaign_id="audit-202610", pool_file=pool_file, days=days,
            state_dir=self.tmp / "state", log_dir=self.tmp / "logs", monitor_script=monitor_script,
            now_fn=lambda: now["value"], sleep_fn=fake_sleep,
            calendar_status_fn=lambda _day: "open", launcher=fake_launcher,
        )
        with (
            patch.object(runner, "ROOT", self.tmp), patch.object(runner, "_sleep_interruptibly", fake_schedule_wait),
            patch.dict(os.environ, {"KRONOS_USER_DIR": str(self.tmp / "runtime"), "KRONOS_RESULTS_DIR": str(self.tmp / "runtime" / "results")}),
        ):
            with self.assertRaisesRegex(KeyboardInterrupt, "simulated runner process interruption"):
                runner.run_campaign(**args)
            state_path = self.tmp / "state" / "audit-202610.json"
            state = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(state["contract_version"], runner.CAMPAIGN_CONTRACT_VERSION)
            self.assertEqual(state["status"], "running")
            self.assertEqual(state["day_runs"][days[0]]["status"], "completed")
            self.assertEqual(state["day_runs"][days[1]]["status"], "running")
            self.assertEqual(state["day_runs"][days[1]]["attempts"], 1)
            self.assertEqual(launched_days, days[:2])
            self.assertEqual(runner.run_campaign(**args), 0)
            state = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(state["status"], "completed")
            self.assertTrue(all(item["status"] == "completed" for item in state["day_runs"].values()))
            self.assertEqual(launched_days, [days[0], days[1], *days[1:]])
            self.assertTrue(all("--campaign-id" in argv and "audit-202610" in argv for argv in launches))
            # A terminal resume is also idempotent and does not relaunch children.
            launch_count = len(launches)
            self.assertEqual(runner.run_campaign(**args), 0)
            self.assertEqual(len(launches), launch_count)
            changed_pool = _pool_file(self.tmp / "changed-pool.json", codes=("600002", "000001"))
            with self.assertRaisesRegex(runner.RunnerError, "不匹配"):
                runner.run_campaign(**{**args, "pool_file": changed_pool})

    def test_calendar_unknown_or_closed_fails_before_creating_campaign(self):
        pool = _pool_file(self.tmp / "pool.json")
        monitor_script = self.tmp / "monitor.py"
        monitor_script.write_text("# test\n", encoding="utf-8")
        days = [f"2026-10-{day}" for day in range(26, 31)]
        for status in ("unknown", "closed"):
            with self.subTest(status=status), patch.object(runner, "ROOT", self.tmp):
                with self.assertRaises(runner.RunnerError):
                    runner.run_campaign(
                        campaign_id=f"calendar-{status}", pool_file=pool, days=days,
                        state_dir=self.tmp / "state", log_dir=self.tmp / "logs", monitor_script=monitor_script,
                        calendar_status_fn=lambda _day, result=status: result,
                        launcher=lambda *a, **k: self.fail("calendar fail-closed must not launch child"),
                    )
        self.assertFalse((self.tmp / "state" / "calendar-unknown.json").exists())

    def test_late_start_is_marked_incomplete_not_completed(self):
        pool = _pool_file(self.tmp / "pool.json")
        monitor_script = self.tmp / "monitor.py"
        monitor_script.write_text("# test\n", encoding="utf-8")
        now = dt.datetime(2026, 10, 26, 10, 0, tzinfo=runner.TZ)
        day = "2026-10-26"
        campaign_hash = runner._load_pool_file(pool)[1]
        repository_hash = runner._load_pool_file(pool)[2]

        def schedule_wait(_seconds, *, sleep_fn, stop_check):
            if stop_check():
                return False
            sleep_fn(_seconds)
            return True

        with (
            patch.object(runner, "ROOT", self.tmp), patch.object(runner, "_sleep_interruptibly", schedule_wait),
            patch.dict(os.environ, {"KRONOS_USER_DIR": str(self.tmp / "runtime"), "KRONOS_RESULTS_DIR": str(self.tmp / "runtime" / "results")}),
        ):
            now_value = {"value": now}

            def advance_day(_seconds):
                now_value["value"] += dt.timedelta(days=1)

            def fake_launcher(argv, log_path, *, stop_check):
                current_day = argv[argv.index("--trade-date") + 1]
                results = self.tmp / "runtime" / "results"
                results.mkdir(parents=True, exist_ok=True)
                (results / f"intraday_monitor_{current_day.replace('-', '')}_manifest.json").write_text(json.dumps({
                    "status": "finished", "campaign_id": "late-audit",
                    "campaign_pool_sha256": campaign_hash, "pool_sha256": repository_hash, "monitor_date": current_day,
                }), encoding="utf-8")
                return {"returncode": 0, "stopped": False}

            result = runner.run_campaign(
                campaign_id="late-audit", pool_file=pool,
                days=[day, "2026-10-27", "2026-10-28", "2026-10-29", "2026-10-30"],
                state_dir=self.tmp / "state", log_dir=self.tmp / "logs", monitor_script=monitor_script,
                now_fn=lambda: now_value["value"], sleep_fn=advance_day,
                calendar_status_fn=lambda _day: "open",
                launcher=fake_launcher,
            )
        self.assertEqual(result, 1)
        state = json.loads((self.tmp / "state" / "late-audit.json").read_text(encoding="utf-8"))
        self.assertEqual(state["day_runs"][day]["status"], "incomplete")
        self.assertEqual(state["day_runs"][day]["reason"], "runner_started_after_realtime_session_open")

    def test_monitor_uses_campaign_pool_and_rejects_pool_drift(self):
        day = "2026-10-26"
        fixed_now = dt.datetime(2026, 10, 26, 10, 0, tzinfo=monitor.TZ)

        class FakeDateTime(dt.datetime):
            @classmethod
            def now(cls, tz=None):
                return fixed_now if tz else fixed_now.replace(tzinfo=None)

        date_module = type("DateModule", (), {"datetime": FakeDateTime, "date": dt.date, "time": dt.time, "timedelta": dt.timedelta})
        db_path = self.tmp / "capture.sqlite"
        results = self.tmp / "results"
        results.mkdir()
        business_connections = []

        def business_connection():
            connection = sqlite3.connect(db_path)
            business_connections.append(connection)
            self._open_connections.append(connection)
            return connection

        input_pool = _pool_file(self.tmp / "pool.json", codes=("600123",))
        argv = ["monitor", "--count", "1", "--pool-file", str(input_pool), "--campaign-id", "unit-campaign", "--trade-date", day, "--close-time", "10:00"]
        with (
            patch.object(monitor, "dt", date_module),
            patch.object(monitor, "db_path", lambda: db_path),
            patch.object(monitor, "get_conn", business_connection),
            patch.object(monitor, "_assert_lab_runtime_paths", lambda: None),
            patch.object(monitor.calendar_repo, "has_data", lambda: True),
            patch.object(monitor.calendar_repo, "open_days", lambda: [day.replace("-", "")]),
            patch.object(monitor, "_preflight_stocks", lambda stocks, now: []),
            patch.object(monitor, "_poll_once", lambda *args, **kwargs: None),
            patch.object(monitor, "_get_stock_kline_payload", lambda *args, **kwargs: ({"records": [], "source": "fixture"}, None)),
            patch.object(monitor, "_manifest_path", lambda _day: results / f"intraday_monitor_{day.replace('-', '')}_manifest.json"),
            patch.object(monitor, "RESULTS_DIR", results),
            patch.object(runner, "ROOT", self.tmp),
            patch.dict(os.environ, {"KRONOS_USER_DIR": str(self.tmp / "runtime"), "KRONOS_RESULTS_DIR": str(results)}),
            patch("sys.argv", argv),
        ):
            calls = {"count": 0}
            original_report = monitor._write_report

            def fail_once(*args, **kwargs):
                calls["count"] += 1
                if calls["count"] == 1:
                    raise RuntimeError("simulate crash after persisted run enters finalizing")
                return original_report(*args, **kwargs)

            with patch.object(monitor, "_write_report", fail_once):
                with self.assertRaisesRegex(RuntimeError, "simulate crash"):
                    monitor.main()
                repo = CaptureTaskRepository(db_path)
                key = monitor._campaign_run_key("unit-campaign", day, "test-v1")
                run = repo.get_run_by_key(key)
                self.assertIsNotNone(run)
                self.assertEqual(run["status"], "finalizing")
                self.assertEqual(run["pool"][0]["code"], "600123")
                self.assertEqual(monitor.main(), 0)

            finished = repo.get_run_by_key(key)
            self.assertEqual(finished["run_id"], run["run_id"])
            self.assertEqual(finished["pool"][0]["code"], "600123")
            self.assertEqual(finished["status"], "finished")
            campaign_hash = runner._load_pool_file(input_pool)[1]
            self.assertTrue(runner._manifest_matches(day, "unit-campaign", campaign_hash, finished["pool_sha256"]))
            manifest_path = results / f"intraday_monitor_{day.replace('-', '')}_manifest.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["pool_sha256"] = "wrong-membership-hash"
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            self.assertFalse(runner._manifest_matches(day, "unit-campaign", campaign_hash, finished["pool_sha256"]))
            manifest["pool_sha256"] = finished["pool_sha256"]
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            repo.set_run_status(run["run_id"], "paused")
            changed_pool = _pool_file(self.tmp / "changed.json", codes=("600124",), version="test-v1")
            with patch("sys.argv", ["monitor", "--count", "1", "--pool-file", str(changed_pool), "--campaign-id", "unit-campaign", "--trade-date", day, "--close-time", "10:00"]):
                self.assertEqual(monitor.main(), 12)

    def test_monitor_refuses_past_trade_date(self):
        fixed_now = dt.datetime(2026, 10, 26, 10, 0, tzinfo=monitor.TZ)

        class FakeDateTime(dt.datetime):
            @classmethod
            def now(cls, tz=None):
                return fixed_now

        date_module = type("DateModule", (), {"datetime": FakeDateTime, "date": dt.date, "time": dt.time, "timedelta": dt.timedelta})
        with patch.object(monitor, "dt", date_module), patch("sys.argv", ["monitor", "--trade-date", "2026-10-23"]):
            self.assertEqual(monitor.main(), 11)

    def test_monitor_default_daily_screen_path_keeps_existing_idempotency_contract(self):
        day = "2026-10-26"
        fixed_now = dt.datetime(2026, 10, 26, 10, 0, tzinfo=monitor.TZ)

        class FakeDateTime(dt.datetime):
            @classmethod
            def now(cls, tz=None):
                return fixed_now if tz else fixed_now.replace(tzinfo=None)

        date_module = type("DateModule", (), {"datetime": FakeDateTime, "date": dt.date, "time": dt.time, "timedelta": dt.timedelta})
        db_path = self.tmp / "legacy.sqlite"
        results = self.tmp / "results-legacy"
        results.mkdir()
        selected = [{"code": "600321", "name": "兼容样本"}]
        with (
            patch.object(monitor, "dt", date_module),
            patch.object(monitor, "db_path", lambda: db_path),
            patch.object(monitor, "get_conn", lambda: sqlite3.connect(db_path)),
            patch.object(monitor, "_assert_lab_runtime_paths", lambda: None),
            patch.object(monitor.calendar_repo, "has_data", lambda: True),
            patch.object(monitor.calendar_repo, "open_days", lambda: [day.replace("-", "")]),
            patch.object(monitor, "_select_stocks", lambda count, now, seed: (selected, [])),
            patch.object(monitor, "_preflight_stocks", lambda stocks, now: []),
            patch.object(monitor, "_poll_once", lambda *args, **kwargs: None),
            patch.object(monitor, "_manifest_path", lambda _day: results / "manifest.json"),
            patch.object(monitor, "RESULTS_DIR", results),
            patch.object(monitor, "_write_report", lambda *args, **kwargs: results / "report.md"),
            patch("sys.argv", ["monitor", "--count", "1", "--close-time", "10:00"]),
        ):
            self.assertEqual(monitor.main(), 0)
        repo = CaptureTaskRepository(db_path)
        run = repo.get_run_by_key(f"intraday-monitor:{day}:{monitor.SELECTION_VERSION}")
        self.assertIsNotNone(run)
        self.assertEqual(run["pool"], selected)
        self.assertIsNone(run["selection_metadata"].get("campaign_id"))

    def test_existing_monitor_recovery_retry_and_freshness_regressions_offline(self):
        fake_pytest = SimpleNamespace(fixture=lambda function=None, **_kwargs: function)
        with patch.object(monitor, "ROOT", self.tmp), patch.dict("sys.modules", {"pytest": fake_pytest}):
            spec = importlib.util.spec_from_file_location(
                "intraday_monitor_integration_fixture", Path(__file__).with_name("test_intraday_forecast_monitor_integration.py"),
            )
            integration = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(integration)
        cases = (
            "test_main_recovers_frozen_run_pool_hash_and_polls_through_real_entry",
            "test_provider_failure_has_stable_reason_no_success_receipt_and_recovers",
            "test_poll_rejects_provider_cache_hit_before_prediction_or_snapshot",
            "test_poll_fails_closed_before_provider_or_cache_when_timeline_is_untrusted",
        )
        for case_name in cases:
            with self.subTest(case=case_name):
                monkeypatch = self._MonkeyPatch()
                env_fixture = integration.monitor_env(monkeypatch)
                env = next(env_fixture)
                try:
                    getattr(integration, case_name)(monkeypatch, env)
                finally:
                    self._record_artifact_tree(env["base"])
                    env_fixture.close()
                    monkeypatch.undo()

    def test_stop_sends_graceful_signal_then_terminates_kills_and_reaps(self):
        events = []

        class FakeChild:
            def __init__(self, *args, **kwargs):
                self.returncode = None
                self.wait_calls = 0

            def poll(self):
                return self.returncode

            def send_signal(self, sig):
                events.append(("signal", sig))

            def wait(self, timeout=None):
                self.wait_calls += 1
                if self.wait_calls <= 2:
                    raise runner.subprocess.TimeoutExpired("child", timeout)
                self.returncode = -9
                events.append(("wait", timeout))
                return self.returncode

            def terminate(self):
                events.append(("terminate",))

            def kill(self):
                events.append(("kill",))
                self.returncode = -9

            def finish(self, timeout=None):
                events.append(("finish", timeout))
                self.returncode = -9

        if os.name == "nt":
            with patch.object(runner, "_spawn_windows_job_child", return_value=FakeChild()):
                outcome = runner._spawn_and_wait(["python", "mon.py"], self.tmp / "child.log", stop_check=lambda: True)
        else:
            self.skipTest("Windows Job Object stop escalation is tested by the process-level Windows test")
        self.assertEqual(outcome, {"returncode": -9, "stopped": True})
        self.assertEqual(events[0][0], "signal")
        self.assertIn(("terminate",), events)
        self.assertIn(("kill",), events)
        self.assertGreaterEqual(sum(1 for event in events if event[0] == "wait"), 1)

    @unittest.skipUnless(os.name == "nt", "requires Windows Job Object process containment")
    def test_windows_parent_kill_contains_descendants_then_same_campaign_resumes_once(self):
        """Exercise the real runner OS process, crash recovery, and same-pool resume offline."""
        root = self.tmp
        pool = _pool_file(root / "pool.json", codes=("600519",), version="job-object-v1")
        days = [f"2026-10-{day}" for day in range(26, 31)]
        (root / "clock.txt").write_text("2026-10-26T09:30:00+08:00", encoding="utf-8")
        nonce = uuid.uuid4().hex
        guard_log = root / "network-attempts.jsonl"
        monitor_path = root / f"fake monitor_隔离_{nonce}.py"
        helper_path = root / "runner helper_隔离.py"
        site_path = root / "sitecustomize.py"

        # Every Python process in this test gets the same hard network/DNS deny.
        site_path.write_text(r'''import json, os, socket, sys, time
_path = os.environ["LUMO_OS_TEST_NETWORK_GUARD"]
def _deny(kind, address=None):
    with open(_path, "a", encoding="utf-8") as _stream:
        _stream.write(json.dumps({"pid": os.getpid(), "kind": kind, "address": repr(address)[:200]}) + "\n")
    raise OSError("network disabled by runner OS test guard")
_Socket = socket.socket
def _connect(self, address, *args, **kwargs): return _deny("connect", address)
def _connect_ex(self, address, *args, **kwargs): return _deny("connect_ex", address)
def _sendto(self, data, *args, **kwargs): return _deny("sendto", args[0] if args else kwargs.get("address"))
_Socket.connect = _connect
_Socket.connect_ex = _connect_ex
_Socket.sendto = _sendto
def _audit(event, args):
    if event == "socket.__new__" and args and args[0] in (socket.AF_INET, socket.AF_INET6):
        _deny("socket_create", args[0])
sys.addaudithook(_audit)
socket.create_connection = lambda address, *args, **kwargs: _deny("create_connection", address)
socket.getaddrinfo = lambda host, *args, **kwargs: _deny("getaddrinfo", host)
socket.gethostbyname = lambda host: _deny("gethostbyname", host)
socket.gethostbyaddr = lambda host: _deny("gethostbyaddr", host)
socket.getnameinfo = lambda address, flags: _deny("getnameinfo", address)
''', encoding="utf-8")

        monitor_path.write_text(r'''import datetime, json, os, subprocess, sys, time
from pathlib import Path
root = Path(os.environ["LUMO_OS_TEST_ROOT"])
repo = Path(os.environ["LUMO_OS_TEST_REPO"])
token = os.environ["LUMO_OS_TEST_TOKEN"]
day = sys.argv[sys.argv.index("--trade-date") + 1]
campaign = sys.argv[sys.argv.index("--campaign-id") + 1]
pool_path = sys.argv[sys.argv.index("--pool-file") + 1]
with (root / "starts.jsonl").open("a", encoding="utf-8") as _stream:
    _stream.write(json.dumps({"day": day, "pid": os.getpid(), "ppid": os.getppid(), "token": token}) + "\n")
if token == "first" and day == "2026-10-27":
    grandchild = r"""import json, os, sys, time
from pathlib import Path
r=Path(sys.argv[1]); n=sys.argv[2]
(r/"grandchild.json").write_text(json.dumps({"pid":os.getpid(),"ppid":os.getppid(),"nonce":n,"exe":sys.executable}),encoding="utf-8")
while not (r/"release-grandchild.flag").exists(): time.sleep(.05)
"""
    proc = subprocess.Popen([sys.executable, "-c", grandchild, str(root), os.environ["LUMO_OS_TEST_NONCE"]], cwd=str(repo), shell=False)
    (root / "child.json").write_text(json.dumps({"pid": os.getpid(), "ppid": os.getppid(), "grandchild_pid": proc.pid, "exe": sys.executable, "token": token, "day": day, "nonce": os.environ["LUMO_OS_TEST_NONCE"]}), encoding="utf-8")
    while not (root / "release-child.flag").exists(): time.sleep(.05)
    (root / "release-grandchild.flag").write_text("release", encoding="utf-8")
    proc.wait(timeout=10)
    raise SystemExit(0)

sys.path.insert(0, str(repo))
from scripts.intraday_forecast_runner import _load_pool_file
_, campaign_hash, pool_hash = _load_pool_file(pool_path)
manifest = Path(os.environ["KRONOS_RESULTS_DIR"]) / f"intraday_monitor_{day.replace('-', '')}_manifest.json"
manifest.write_text(json.dumps({"status":"finished", "campaign_id":campaign,
    "campaign_pool_sha256":campaign_hash, "pool_sha256":pool_hash, "monitor_date":day}), encoding="utf-8")
next_day = (datetime.date.fromisoformat(day) + datetime.timedelta(days=1)).isoformat()
(root / "clock.txt").write_text(f"{next_day}T09:30:00+08:00", encoding="utf-8")
''', encoding="utf-8")

        helper_path.write_text(r'''import datetime, json, os, sys, time
from pathlib import Path
repo=Path(os.environ["LUMO_OS_TEST_REPO"]); root=Path(os.environ["LUMO_OS_TEST_ROOT"])
sys.path.insert(0,str(repo))
from scripts import intraday_forecast_runner as runner
(root / ("runner-"+os.environ["LUMO_OS_TEST_TOKEN"]+".json")).write_text(json.dumps({"pid":os.getpid(),"ppid":os.getppid(),"exe":sys.executable,"token":os.environ["LUMO_OS_TEST_TOKEN"],"nonce":os.environ["LUMO_OS_TEST_NONCE"]}),encoding="utf-8")
def now(): return datetime.datetime.fromisoformat((root/"clock.txt").read_text(encoding="utf-8"))
raise SystemExit(runner.run_campaign(campaign_id="job-object-resume", pool_file=root/"pool.json",
    days=["2026-10-26","2026-10-27","2026-10-28","2026-10-29","2026-10-30"],
    state_dir=root/"state", log_dir=root/"logs", monitor_script=Path(os.environ["LUMO_OS_TEST_MONITOR"]),
    now_fn=now, calendar_status_fn=lambda _day:"open"))
''', encoding="utf-8")

        env = os.environ.copy()
        env["PYTHONPATH"] = os.pathsep.join([str(root), str(WORKING_ROOT), env.get("PYTHONPATH", "")]).rstrip(os.pathsep)
        env.update({
            "PYTHONDONTWRITEBYTECODE": "1", "LUMO_OS_TEST_ROOT": str(root),
            "LUMO_OS_TEST_REPO": str(WORKING_ROOT), "LUMO_OS_TEST_NETWORK_GUARD": str(guard_log),
            "LUMO_OS_TEST_MONITOR": str(monitor_path),
            "KRONOS_USER_DIR": str(root / "runtime"),
            "KRONOS_RESULTS_DIR": str(root / "runtime" / "results"),
            "KRONOS_DATA_DIR": str(root / "data"),
        })
        for name in ("state", "logs", "data", "runtime", "runtime/results"):
            (root / name).mkdir(parents=True, exist_ok=True)

        def start_runner(token):
            child_env = env.copy()
            child_env["LUMO_OS_TEST_TOKEN"] = token
            child_env["LUMO_OS_TEST_NONCE"] = nonce
            out = (root / f"runner-{token}.stdout").open("wb")
            err = (root / f"runner-{token}.stderr").open("wb")
            process = subprocess.Popen([sys.executable, str(helper_path), nonce, token], cwd=str(WORKING_ROOT), env=child_env,
                                       stdin=subprocess.DEVNULL, stdout=out, stderr=err, shell=False,
                                       creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
            out.close(); err.close()
            return process

        def process_info(pid):
            command = (
                f"$p=Get-CimInstance Win32_Process -Filter 'ProcessId = {int(pid)}' -ErrorAction SilentlyContinue; "
                "$j=$p|Select-Object ProcessId,ParentProcessId,ExecutablePath,CommandLine,CreationDate|ConvertTo-Json -Compress; "
                "if($j){[Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($j))}"
            )
            result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
                                    capture_output=True, text=True, timeout=10, check=False)
            if result.returncode or not result.stdout.strip():
                return None
            payload = base64.b64decode(result.stdout.strip()).decode("utf-8")
            return json.loads(payload)

        def wait_until(predicate, process, timeout=20):
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                if predicate():
                    return True
                if process is not None and process.poll() is not None:
                    return False
                time.sleep(.05)
            return False

        first = start_runner("first")
        second = None
        child_marker = grandchild_marker = None
        try:
            self.assertTrue(wait_until(lambda: (root / "child.json").is_file(), first),
                            f"first runner failed before its day-2 child; stderr={(root / 'runner-first.stderr').read_text(encoding='utf-8', errors='replace')}")
            first_runner = json.loads((root / "runner-first.json").read_text(encoding="utf-8"))
            child_marker = json.loads((root / "child.json").read_text(encoding="utf-8"))
            runner_live = process_info(first_runner["pid"])
            self.assertIsNotNone(runner_live)
            self.assertEqual(first_runner["pid"], first.pid)
            self.assertEqual(first_runner["ppid"], os.getpid())
            self.assertEqual(first_runner["nonce"], nonce)
            self.assertEqual(int(runner_live["ParentProcessId"]), os.getpid())
            self.assertEqual(Path(runner_live["ExecutablePath"]).resolve(), Path(sys.executable).resolve())
            self.assertIn(str(helper_path).lower(), runner_live["CommandLine"].lower())
            self.assertIn(nonce, runner_live["CommandLine"])
            self.assertTrue(runner_live["CreationDate"])
            self.assertEqual(child_marker["ppid"], first.pid)
            self.assertEqual(child_marker["day"], "2026-10-27")
            self.assertEqual(child_marker["token"], "first")
            self.assertEqual(Path(child_marker["exe"]).resolve(), Path(sys.executable).resolve())
            child_live = process_info(child_marker["pid"])
            self.assertIsNotNone(child_live)
            self.assertEqual(int(child_live["ProcessId"]), child_marker["pid"])
            self.assertEqual(int(child_live["ParentProcessId"]), first.pid)
            self.assertEqual(Path(child_live["ExecutablePath"]).resolve(), Path(sys.executable).resolve())
            self.assertIn(str(monitor_path).lower(), child_live["CommandLine"].lower())
            self.assertIn(nonce, child_live["CommandLine"])
            self.assertTrue(child_live["CreationDate"])
            self.assertTrue(wait_until(lambda: (root / "grandchild.json").is_file(), first))
            grandchild_marker = json.loads((root / "grandchild.json").read_text(encoding="utf-8"))
            self.assertEqual(grandchild_marker["ppid"], child_marker["pid"])
            self.assertEqual(Path(grandchild_marker["exe"]).resolve(), Path(sys.executable).resolve())
            self.assertEqual(grandchild_marker["nonce"], nonce)
            grandchild_live = process_info(grandchild_marker["pid"])
            self.assertIsNotNone(grandchild_live)
            self.assertEqual(int(grandchild_live["ProcessId"]), grandchild_marker["pid"])
            self.assertEqual(int(grandchild_live["ParentProcessId"]), child_marker["pid"])
            self.assertEqual(Path(grandchild_live["ExecutablePath"]).resolve(), Path(sys.executable).resolve())
            self.assertIn(str(root).lower(), grandchild_live["CommandLine"].lower())
            self.assertIn(nonce, grandchild_live["CommandLine"])
            self.assertTrue(grandchild_live["CreationDate"])
            state_path = root / "state" / "job-object-resume.json"
            before = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(before["day_runs"]["2026-10-26"]["status"], "completed")
            self.assertEqual(before["day_runs"]["2026-10-27"]["status"], "running")
            self.assertEqual(before["day_runs"]["2026-10-27"]["attempts"], 1)
            frozen_hash = before["campaign_pool_sha256"]

            # Popen owns the exact test-created runner handle; wait() reaps it.
            first.kill()
            first.wait(timeout=10)
            self.assertIsNotNone(first.poll())
            self.assertTrue(wait_until(lambda: process_info(child_marker["pid"]) is None, None, timeout=10),
                            "verified day-2 monitor survived the runner Job close")
            self.assertTrue(wait_until(lambda: process_info(grandchild_marker["pid"]) is None, None, timeout=10),
                            "verified grandchild survived the runner Job close")

            second = start_runner("second")
            self.assertTrue(wait_until(lambda: second.poll() is not None, second, timeout=30),
                            f"same-campaign restart did not finish; stderr={(root / 'runner-second.stderr').read_text(encoding='utf-8', errors='replace')}")
            self.assertEqual(second.wait(timeout=5), 0)
            after = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(after["status"], "completed")
            self.assertEqual(after["campaign_pool_sha256"], frozen_hash)
            starts = [json.loads(line) for line in (root / "starts.jsonl").read_text(encoding="utf-8").splitlines()]
            counts = {day: sum(row["day"] == day for row in starts) for day in days}
            self.assertEqual(counts, {days[0]: 1, days[1]: 2, days[2]: 1, days[3]: 1, days[4]: 1})
            self.assertEqual([row["day"] for row in starts if row["day"] == days[0]], [days[0]])
            self.assertEqual([row["token"] for row in starts if row["day"] == days[1]], ["first", "second"])
            self.assertEqual(after["day_runs"][days[1]]["attempts"], 1)
            self.assertEqual(after["day_runs"][days[1]]["status"], "completed")
            self.assertEqual(guard_log.read_text(encoding="utf-8").strip() if guard_log.exists() else "", "",
                             "child process attempted network or DNS")
        finally:
            # Scoped cooperative cleanup for any fake process left by an assertion failure.
            if first.poll() is None:
                first.kill()
                try: first.wait(timeout=10)
                except subprocess.TimeoutExpired: pass
            if second is not None and second.poll() is None:
                second.kill()
                try: second.wait(timeout=10)
                except subprocess.TimeoutExpired: pass
            (root / "release-child.flag").write_text("cleanup", encoding="utf-8")
            (root / "release-grandchild.flag").write_text("cleanup", encoding="utf-8")
            if child_marker:
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline and process_info(child_marker["pid"]) is not None:
                    time.sleep(.05)
            if grandchild_marker:
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline and process_info(grandchild_marker["pid"]) is not None:
                    time.sleep(.05)

    @unittest.skipUnless(os.name == "nt", "requires Windows Job Object process containment")
    def test_windows_create_and_resume_failures_fail_closed_and_reap(self):
        nonce = uuid.uuid4().hex
        log_path = self.tmp / "failure.log"
        missing_executable = self.tmp / f"missing executable_隔离_{nonce}.exe"
        with log_path.open("ab") as log_stream, patch.object(runner.subprocess, "Popen") as popen:
            with self.assertRaises(OSError):
                runner._spawn_windows_job_child([str(missing_executable), "argument with spaces"], log_stream)
            popen.assert_not_called()

        marker_path = self.tmp / f"must_not_run_{nonce}.txt"
        argv = [sys.executable, "-c", "from pathlib import Path; import sys; Path(sys.argv[1]).write_text('ran')", str(marker_path)]
        with log_path.open("ab") as log_stream, \
             patch.object(runner, "_windows_resume_thread", side_effect=OSError("injected ResumeThread failure")), \
             patch.object(runner.subprocess, "Popen") as popen:
            with self.assertRaisesRegex(OSError, "injected ResumeThread failure"):
                runner._spawn_windows_job_child(argv, log_stream)
            popen.assert_not_called()
        self.assertFalse(marker_path.exists(), "a CREATE_SUSPENDED child ran despite resume failure")

        executable = str(Path(sys.executable).resolve()).replace("'", "''")
        marker = str(marker_path.resolve()).replace("'", "''")
        query = (
            "@(Get-CimInstance Win32_Process | Where-Object { "
            f"$_.ProcessId -ne $PID -and $_.ExecutablePath -eq '{executable}' -and "
            f"$_.CommandLine -like '*{marker}*' -and $_.CommandLine -like '*{nonce}*' "
            "}).Count"
        )
        result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", query],
                                capture_output=True, text=True, timeout=10, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "0", "a suspended process remains after resume failure cleanup")

    @unittest.skipIf(os.name == "nt", "POSIX fail-closed behavior only")
    def test_posix_runner_refuses_uncontained_launch(self):
        with patch.object(runner.subprocess, "Popen") as popen:
            with self.assertRaisesRegex(runner.RunnerContainmentError, "Windows-only"):
                runner._spawn_and_wait([sys.executable, "fake_monitor.py"], self.tmp / "child.log", stop_check=lambda: False)
            popen.assert_not_called()

    def test_campaign_lock_rejects_second_instance_and_releases(self):
        lock_path = self.tmp / "state" / "campaign.lock"
        with runner._campaign_lock(lock_path):
            with self.assertRaisesRegex(runner.RunnerError, "已有 runner"):
                with runner._campaign_lock(lock_path):
                    self.fail("second runner must not enter critical section")
            child_probe = r'''import os, sys
path = sys.argv[1]
with open(path, "r+b") as handle:
    handle.seek(0)
    if os.name == "nt":
        import msvcrt
        try: msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError: raise SystemExit(2)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        try: fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError: raise SystemExit(2)
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
'''
            blocked = subprocess.run([sys.executable, "-c", child_probe, str(lock_path)], capture_output=True, text=True, timeout=10)
            self.assertEqual(blocked.returncode, 2)
        with runner._campaign_lock(lock_path):
            self.assertTrue(lock_path.exists())
        released = subprocess.run([sys.executable, "-c", child_probe, str(lock_path)], capture_output=True, text=True, timeout=10)
        self.assertEqual(released.returncode, 0)

    def _leave_campaign_running_after_child_crash(self, campaign_id="crash-audit"):
        pool = _pool_file(self.tmp / f"{campaign_id}-pool.json")
        monitor_script = self.tmp / f"{campaign_id}-monitor.py"
        monitor_script.write_text("# test\n", encoding="utf-8")
        days = [f"2026-10-{day}" for day in range(26, 31)]
        now = dt.datetime(2026, 10, 26, 9, 30, tzinfo=runner.TZ)
        args = dict(
            campaign_id=campaign_id, pool_file=pool, days=days,
            state_dir=self.tmp / "state", log_dir=self.tmp / "logs", monitor_script=monitor_script,
            now_fn=lambda: now, calendar_status_fn=lambda _day: "open",
            launcher=lambda *a, **k: (_ for _ in ()).throw(KeyboardInterrupt()),
        )
        with patch.object(runner, "ROOT", self.tmp):
            with self.assertRaises(KeyboardInterrupt):
                runner.run_campaign(**args)
        return args

    def test_corrupt_campaign_state_is_refused_without_overwrite(self):
        args = self._leave_campaign_running_after_child_crash("corrupt-state")
        state_path = self.tmp / "state" / "corrupt-state.json"
        original = state_path.read_text(encoding="utf-8")
        state_path.write_text("{broken", encoding="utf-8")
        with patch.object(runner, "ROOT", self.tmp):
            with self.assertRaisesRegex(runner.RunnerError, "state_corrupt"):
                runner.run_campaign(**args)
        self.assertEqual(state_path.read_text(encoding="utf-8"), "{broken")
        self.assertNotEqual(state_path.read_text(encoding="utf-8"), original)

    def test_pool_snapshot_drift_is_refused_without_overwrite(self):
        args = self._leave_campaign_running_after_child_crash("corrupt-pool")
        snapshot = self.tmp / "state" / "corrupt-pool" / "pool.json"
        original = snapshot.read_text(encoding="utf-8")
        changed = json.loads(original)
        changed["stocks"][0]["code"] = "600999"
        snapshot.write_text(json.dumps(changed, ensure_ascii=False), encoding="utf-8")
        corrupted = snapshot.read_text(encoding="utf-8")
        with patch.object(runner, "ROOT", self.tmp):
            with self.assertRaisesRegex(runner.RunnerError, "哈希不一致"):
                runner.run_campaign(**args)
        self.assertEqual(snapshot.read_text(encoding="utf-8"), corrupted)
        self.assertNotEqual(corrupted, original)

    def test_retryable_child_uses_bounded_backoff_and_nonretryable_code_does_not_loop(self):
        days = [f"2026-10-{day}" for day in range(26, 31)]

        def execute_case(campaign_id, first_code):
            pool = _pool_file(self.tmp / f"{campaign_id}-pool.json")
            campaign_hash = runner._load_pool_file(pool)[1]
            repository_hash = runner._load_pool_file(pool)[2]
            monitor_script = self.tmp / f"{campaign_id}-monitor.py"
            monitor_script.write_text("# test\n", encoding="utf-8")
            now = {"value": dt.datetime(2026, 10, 26, 9, 30, tzinfo=runner.TZ)}
            launches = []
            backoffs = []
            waiting_for_retry = {"value": False}

            def fake_launcher(argv, log_path, *, stop_check):
                day = argv[argv.index("--trade-date") + 1]
                launches.append(day)
                if day == days[0] and len([x for x in launches if x == days[0]]) == 1:
                    waiting_for_retry["value"] = first_code not in runner.NON_RETRYABLE_EXIT_CODES
                    return {"returncode": first_code, "stopped": False}
                results = self.tmp / "runtime" / "results"
                results.mkdir(parents=True, exist_ok=True)
                (results / f"intraday_monitor_{day.replace('-', '')}_manifest.json").write_text(json.dumps({
                    "status": "finished", "campaign_id": campaign_id,
                    "campaign_pool_sha256": campaign_hash, "pool_sha256": repository_hash, "monitor_date": day,
                }), encoding="utf-8")
                return {"returncode": 0, "stopped": False}

            def fake_sleep(_seconds):
                if waiting_for_retry["value"]:
                    waiting_for_retry["value"] = False
                else:
                    now["value"] += dt.timedelta(days=1)

            def fake_schedule_wait(seconds, *, sleep_fn, stop_check):
                if stop_check():
                    return False
                if seconds in runner.RETRY_BACKOFF_SECONDS and waiting_for_retry["value"]:
                    backoffs.append(seconds)
                sleep_fn(seconds)
                return True

            args = dict(
                campaign_id=campaign_id, pool_file=pool, days=days,
                state_dir=self.tmp / f"state-{campaign_id}", log_dir=self.tmp / "logs", monitor_script=monitor_script,
                now_fn=lambda: now["value"], sleep_fn=fake_sleep,
                calendar_status_fn=lambda _day: "open", launcher=fake_launcher,
            )
            with (
                patch.object(runner, "ROOT", self.tmp), patch.object(runner, "_sleep_interruptibly", fake_schedule_wait),
                patch.dict(os.environ, {"KRONOS_USER_DIR": str(self.tmp / "runtime"), "KRONOS_RESULTS_DIR": str(self.tmp / "runtime" / "results")}),
            ):
                result = runner.run_campaign(**args)
            state = json.loads((self.tmp / f"state-{campaign_id}" / f"{campaign_id}.json").read_text(encoding="utf-8"))
            return result, launches, backoffs, state

        retry_result, retry_launches, retry_backoffs, retry_state = execute_case("transient-audit", 13)
        self.assertEqual(retry_result, 0)
        self.assertEqual(retry_backoffs, [5])
        self.assertEqual(retry_launches.count(days[0]), 2)
        self.assertEqual(retry_state["day_runs"][days[0]]["attempts"], 2)

        config_result, config_launches, config_backoffs, config_state = execute_case("config-audit", 6)
        self.assertEqual(config_result, 1)
        self.assertEqual(config_backoffs, [])
        self.assertEqual(config_launches.count(days[0]), 1)
        self.assertEqual(config_state["day_runs"][days[0]]["attempts"], 1)
        self.assertEqual(config_state["day_runs"][days[0]]["status"], "failed")


if __name__ == "__main__":
    unittest.main()
