"""Supervise a fixed, audited capacity-research pool over explicit trade days.

This runner is intentionally opt-in. It does not register a system service,
schedule a task, select/reselect stocks, or backfill missed real-time forecasts.
"""
from __future__ import annotations

import argparse
import datetime as dt
import contextlib
import hashlib
import json
import logging
import os
import re
import signal
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Iterable
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from data_store import calendar_repo
from data_store.capture_task_repo import CaptureTaskRepository
from data_store.connection import get_conn

TZ = ZoneInfo("Asia/Shanghai")
LOG = logging.getLogger("intraday_forecast_runner")
SESSION_OPEN = dt.time(9, 30)
SESSION_CLOSE = dt.time(15, 3)
RETRY_BACKOFF_SECONDS = (5, 15, 30)
NON_RETRYABLE_EXIT_CODES = {2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12}
CAMPAIGN_CONTRACT_VERSION = "w2-runner-contract-v1"
_HELD_LOCKS: set[str] = set()
_HELD_LOCKS_GUARD = threading.Lock()
_UNREAPED_WINDOWS_HANDLES: list[tuple[int, Any, str]] = []


class RunnerError(RuntimeError):
    pass


class RunnerContainmentError(RunnerError):
    """The child tree could not be proven stopped/reaped; campaign must not retry."""


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _load_pool_file(path: str | Path) -> tuple[dict[str, Any], str, str]:
    """Return normalized pool payload, campaign hash, and repo membership hash."""
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RunnerError(f"冻结池文件不可读或格式错误: {exc}") from exc
    if not isinstance(raw, dict) or raw.get("selection_purpose") != "capacity_research":
        raise RunnerError("冻结池 selection_purpose 必须明确为 capacity_research")
    version = str(raw.get("selection_version") or "").strip()
    if not version or len(version) > 80 or any(ch not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-" for ch in version):
        raise RunnerError("selection_version 缺失或格式非法")
    source_stocks = raw.get("stocks")
    if not isinstance(source_stocks, list) or not 1 <= len(source_stocks) <= 200:
        raise RunnerError("冻结池必须包含 1 到 200 只股票")
    stocks: list[dict[str, str]] = []
    seen: set[str] = set()
    for row in source_stocks:
        if not isinstance(row, dict):
            raise RunnerError("冻结池股票条目必须为对象")
        code = str(row.get("code") or "").strip()
        name = str(row.get("name") or "").strip()
        if not re.fullmatch(r"(?:600|601|603|605|000|001|002|003)\d{3}", code):
            raise RunnerError(f"冻结池包含非法沪深主板代码: {code!r}")
        if code in seen:
            raise RunnerError(f"冻结池股票代码重复: {code}")
        if not name:
            raise RunnerError(f"冻结池股票名称为空: {code}")
        seen.add(code)
        stocks.append({"code": code, "name": name})
    payload = {"selection_purpose": "capacity_research", "selection_version": version, "stocks": stocks}
    campaign_hash = hashlib.sha256(_canonical_json(payload).encode("utf-8")).hexdigest()
    _repo_payload, repo_hash = CaptureTaskRepository._pool_payload(stocks)
    return payload, campaign_hash, repo_hash


def _parse_days(value: str | Iterable[str]) -> list[str]:
    days = [str(item).strip() for item in (value.split(",") if isinstance(value, str) else value) if str(item).strip()]
    if len(days) != 5:
        raise RunnerError("一个 capacity_research campaign 必须显式提供 5 个交易日")
    parsed: list[dt.date] = []
    for day in days:
        try:
            item = dt.date.fromisoformat(day)
        except ValueError as exc:
            raise RunnerError(f"交易日必须使用 YYYY-MM-DD: {day}") from exc
        if item.isoformat() != day:
            raise RunnerError(f"交易日必须使用 YYYY-MM-DD: {day}")
        parsed.append(item)
    if len(set(days)) != len(days) or parsed != sorted(parsed):
        raise RunnerError("5 个交易日必须唯一且按时间递增")
    return days


def _assert_inside_root(path: Path, label: str) -> Path:
    resolved = path.resolve()
    try:
        resolved.relative_to(ROOT.resolve())
    except ValueError as exc:
        raise RunnerError(f"隔离保护：{label} 必须位于实验项目目录内: {resolved}") from exc
    return resolved


@contextlib.contextmanager
def _campaign_lock(path: Path):
    """Non-blocking cross-process lock, using only the platform standard library."""
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_key = str(path.resolve()).casefold()
    with _HELD_LOCKS_GUARD:
        if lock_key in _HELD_LOCKS:
            raise RunnerError("campaign 已有 runner 在运行")
        _HELD_LOCKS.add(lock_key)
    handle = None
    try:
        handle = open(path, "a+b")
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b"\0")
            handle.flush()
            os.fsync(handle.fileno())
        handle.seek(0)
        if os.name == "nt":
            import msvcrt
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise RunnerError("campaign 已有 runner 在运行") from exc
        else:
            import fcntl
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise RunnerError("campaign 已有 runner 在运行") from exc
        try:
            yield
        finally:
            handle.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    finally:
        if handle is not None:
            handle.close()
        with _HELD_LOCKS_GUARD:
            _HELD_LOCKS.discard(lock_key)


def _write_exclusive(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        _fsync_dir(path.parent)
    except Exception:
        # A partial exclusive file is deliberately retained as a corrupt-state
        # sentinel. Recovery must refuse to overwrite it silently.
        raise


def _fsync_dir(path: Path) -> None:
    if os.name == "nt":
        return
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _atomic_json(path: Path, value: dict[str, Any]) -> None:
    temp = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
    data = (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    _write_exclusive(temp, data)
    os.replace(temp, path)
    _fsync_dir(path.parent)


def _read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RunnerError(f"campaign state_corrupt，拒绝覆盖: {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise RunnerError(f"campaign state_corrupt，根对象必须为 JSON object: {path}")
    return value


def _calendar_status(day: str) -> str:
    """Return open/closed/unknown from an exact persisted exchange-calendar row."""
    if not calendar_repo.has_data():
        return "unknown"
    key = day.replace("-", "")
    row = get_conn().execute("SELECT is_open FROM trade_calendar WHERE cal_date=?", (key,)).fetchone()
    if row is None:
        return "unknown"
    return "open" if int(row[0]) == 1 else "closed"


def _monitor_command(day: str, campaign_id: str, pool_path: Path, monitor_path: Path, count: int) -> list[str]:
    return [
        sys.executable, str(monitor_path), "--count", str(count), "--pool-file", str(pool_path),
        "--campaign-id", campaign_id, "--trade-date", day,
    ]


def _stop_requested(stop_file: Path | None, event: Any) -> bool:
    return bool(event.is_set()) or bool(stop_file and stop_file.exists())


def _sleep_interruptibly(seconds: float, *, sleep_fn: Callable[[float], None], stop_check: Callable[[], bool]) -> bool:
    end = time.monotonic() + max(0.0, seconds)
    while True:
        if stop_check():
            return False
        left = end - time.monotonic()
        if left <= 0:
            return True
        sleep_fn(min(1.0, left))


class _WindowsJobProcess:
    """Own the process, primary-thread, and sole Job handles for one child tree."""

    WAIT_OBJECT_0 = 0
    WAIT_TIMEOUT = 258
    WAIT_FAILED = 0xFFFFFFFF
    INFINITE = 0xFFFFFFFF

    def __init__(self, kernel32: Any, process_handle: Any, thread_handle: Any, job_handle: Any, pid: int):
        self.kernel32 = kernel32
        self.process_handle = process_handle
        self.thread_handle = thread_handle
        self.job_handle = job_handle
        self.pid = pid
        self.returncode: int | None = None
        self.reaped = False

    @staticmethod
    def _win_error(operation: str, error_code: int | None = None) -> OSError:
        import ctypes
        code = ctypes.get_last_error() if error_code is None else error_code
        return OSError(code, f"{operation}: {ctypes.FormatError(code).strip()}")

    def poll(self) -> int | None:
        if self.returncode is not None:
            return self.returncode
        import ctypes
        from ctypes import wintypes
        result = self.kernel32.WaitForSingleObject(self.process_handle, 0)
        if result == self.WAIT_TIMEOUT:
            return None
        if result == self.WAIT_FAILED:
            error_code = ctypes.get_last_error()
            raise self._win_error("WaitForSingleObject(child)", error_code)
        if result != self.WAIT_OBJECT_0:
            raise RunnerError(f"unexpected WaitForSingleObject result for child pid={self.pid}: {result}")
        exit_code = wintypes.DWORD()
        if not self.kernel32.GetExitCodeProcess(self.process_handle, ctypes.byref(exit_code)):
            error_code = ctypes.get_last_error()
            raise self._win_error("GetExitCodeProcess", error_code)
        self.returncode = int(exit_code.value)
        self.reaped = True
        return self.returncode

    def wait(self, timeout: float | None = None) -> int:
        import ctypes
        from ctypes import wintypes
        milliseconds = self.INFINITE if timeout is None else max(0, min(self.INFINITE - 1, int(timeout * 1000)))
        result = self.kernel32.WaitForSingleObject(self.process_handle, milliseconds)
        if result == self.WAIT_TIMEOUT:
            raise subprocess.TimeoutExpired(f"runner child pid={self.pid}", timeout)
        if result == self.WAIT_FAILED:
            error_code = ctypes.get_last_error()
            raise self._win_error("WaitForSingleObject(child)", error_code)
        if result != self.WAIT_OBJECT_0:
            raise RunnerError(f"unexpected WaitForSingleObject result for child pid={self.pid}: {result}")
        exit_code = wintypes.DWORD()
        if not self.kernel32.GetExitCodeProcess(self.process_handle, ctypes.byref(exit_code)):
            error_code = ctypes.get_last_error()
            raise self._win_error("GetExitCodeProcess", error_code)
        self.returncode = int(exit_code.value)
        self.reaped = True
        return self.returncode

    def send_signal(self, sig: int) -> None:
        import ctypes
        from ctypes import wintypes
        if not self.kernel32.GenerateConsoleCtrlEvent(wintypes.DWORD(sig), wintypes.DWORD(self.pid)):
            error_code = ctypes.get_last_error()
            raise self._win_error("GenerateConsoleCtrlEvent", error_code)

    def terminate(self) -> None:
        self._terminate_job(1)

    def kill(self) -> None:
        self._terminate_job(1)

    def _terminate_job(self, exit_code: int) -> None:
        import ctypes
        from ctypes import wintypes
        if not self.job_handle:
            raise RunnerError(f"Job handle is already closed for child pid={self.pid}")
        if not self.kernel32.TerminateJobObject(self.job_handle, wintypes.UINT(exit_code)):
            error_code = ctypes.get_last_error()
            raise self._win_error("TerminateJobObject", error_code)

    def _active_processes(self) -> int:
        import ctypes
        from ctypes import wintypes

        class BASIC_ACCOUNTING(ctypes.Structure):
            _fields_ = [
                ("TotalUserTime", ctypes.c_longlong), ("TotalKernelTime", ctypes.c_longlong),
                ("ThisPeriodTotalUserTime", ctypes.c_longlong), ("ThisPeriodTotalKernelTime", ctypes.c_longlong),
                ("TotalPageFaults", wintypes.DWORD), ("TotalProcesses", wintypes.DWORD),
                ("ActiveProcesses", wintypes.DWORD), ("TotalTerminatedProcesses", wintypes.DWORD),
            ]

        info = BASIC_ACCOUNTING()
        returned = wintypes.DWORD()
        if not self.kernel32.QueryInformationJobObject(
                self.job_handle, 1, ctypes.byref(info), ctypes.sizeof(info), ctypes.byref(returned)):
            error_code = ctypes.get_last_error()
            raise self._win_error("QueryInformationJobObject(BasicAccounting)", error_code)
        return int(info.ActiveProcesses)

    def _wait_job_empty(self, timeout: float) -> bool:
        end = time.monotonic() + timeout
        while True:
            if self._active_processes() == 0:
                return True
            if time.monotonic() >= end:
                return False
            time.sleep(0.05)

    def _close_job_handle(self) -> None:
        import ctypes
        if self.job_handle:
            if not self.kernel32.CloseHandle(self.job_handle):
                error_code = ctypes.get_last_error()
                _UNREAPED_WINDOWS_HANDLES.append((self.pid, self.job_handle, "job"))
                self.job_handle = None
                raise self._win_error("CloseHandle(Job)", error_code)
            self.job_handle = None

    def _close_process_handles(self) -> None:
        import ctypes
        errors = []
        for attribute, label in (("thread_handle", "primary thread"), ("process_handle", "process")):
            handle = getattr(self, attribute)
            if handle:
                if attribute == "process_handle" and not self.reaped:
                    _UNREAPED_WINDOWS_HANDLES.append((self.pid, handle, "process"))
                    self.process_handle = None
                    continue
                if not self.kernel32.CloseHandle(handle):
                    error_code = ctypes.get_last_error()
                    errors.append(self._win_error(f"CloseHandle({label})", error_code))
                else:
                    setattr(self, attribute, None)
        if errors:
            raise errors[0]

    def finish(self, timeout: float = 10.0) -> None:
        """Terminate residual descendants and confirm the root process was waited."""
        failure: BaseException | None = None
        try:
            if self.poll() is None:
                self.terminate()
                self.wait(timeout=timeout)
            if self._active_processes():
                self.terminate()
                if not self._wait_job_empty(timeout):
                    raise RunnerError(f"Job descendants did not exit before timeout; root pid={self.pid}")
            if self.poll() is None:
                self.wait(timeout=timeout)
        except BaseException as exc:
            failure = exc
            # Last-handle close is the final kernel-enforced cleanup path. Keep
            # hProcess open and wait again; a timeout is reported, never hidden.
            try:
                self._close_job_handle()
            except BaseException as close_exc:
                failure = RunnerContainmentError(f"child cleanup incomplete for pid={self.pid}; Job close failed: {close_exc}")
            try:
                if self.process_handle:
                    self.wait(timeout=timeout)
            except BaseException as wait_exc:
                failure = RunnerContainmentError(f"child cleanup incomplete for pid={self.pid}; wait/reap failed: {wait_exc}")
        else:
            try:
                self._close_job_handle()
            except BaseException as close_exc:
                failure = RunnerContainmentError(f"child cleanup incomplete for pid={self.pid}; Job close failed: {close_exc}")
                try:
                    if self.process_handle:
                        self.wait(timeout=timeout)
                except BaseException as wait_exc:
                    failure = RunnerContainmentError(f"child cleanup incomplete for pid={self.pid}; wait/reap failed: {wait_exc}")
        finally:
            try:
                self._close_process_handles()
            except BaseException as handle_exc:
                failure = failure or RunnerContainmentError(f"child handle cleanup incomplete for pid={self.pid}: {handle_exc}")
        if failure:
            if isinstance(failure, RunnerError):
                raise failure
            raise RunnerContainmentError(f"child cleanup incomplete for pid={self.pid}: {failure}") from failure


def _windows_resume_thread(thread_handle: Any) -> int:
    """Narrow seam around documented ResumeThread for deterministic failure tests."""
    import ctypes
    from ctypes import wintypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.ResumeThread.argtypes = [wintypes.HANDLE]
    kernel32.ResumeThread.restype = wintypes.DWORD
    previous_count = int(kernel32.ResumeThread(thread_handle))
    if previous_count == 0xFFFFFFFF:
        error_code = ctypes.get_last_error()
        raise _WindowsJobProcess._win_error("ResumeThread", error_code)
    return previous_count


def _spawn_windows_job_child(argv: list[str], log_stream: Any) -> _WindowsJobProcess:
    """Create a suspended child already assigned to a kill-on-close Job Object."""
    if os.name != "nt":
        raise RunnerContainmentError("intraday forecast runner hard-crash containment is Windows-only; refusing uncontained launch")
    import ctypes
    import msvcrt
    from ctypes import wintypes

    if not argv:
        raise ValueError("argv must contain an explicit executable")

    class IO_COUNTERS(ctypes.Structure):
        _fields_ = [(name, ctypes.c_ulonglong) for name in (
            "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
            "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

    class BASIC_LIMIT(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_longlong), ("PerJobUserTimeLimit", ctypes.c_longlong),
            ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD),
        ]

    class EXTENDED_LIMIT(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", BASIC_LIMIT), ("IoInfo", IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    class SECURITY_ATTRIBUTES(ctypes.Structure):
        _fields_ = [("nLength", wintypes.DWORD), ("lpSecurityDescriptor", wintypes.LPVOID), ("bInheritHandle", wintypes.BOOL)]

    class STARTUPINFOW(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR), ("lpDesktop", wintypes.LPWSTR),
            ("lpTitle", wintypes.LPWSTR), ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD),
            ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD), ("dwXCountChars", wintypes.DWORD),
            ("dwYCountChars", wintypes.DWORD), ("dwFillAttribute", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
            ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD),
            ("lpReserved2", ctypes.POINTER(ctypes.c_byte)), ("hStdInput", wintypes.HANDLE),
            ("hStdOutput", wintypes.HANDLE), ("hStdError", wintypes.HANDLE),
        ]

    class STARTUPINFOEXW(ctypes.Structure):
        _fields_ = [("StartupInfo", STARTUPINFOW), ("lpAttributeList", wintypes.LPVOID)]

    class PROCESS_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE),
            ("dwProcessId", wintypes.DWORD), ("dwThreadId", wintypes.DWORD),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateJobObjectW.argtypes = [ctypes.POINTER(SECURITY_ATTRIBUTES), wintypes.LPCWSTR]
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
    kernel32.SetInformationJobObject.restype = wintypes.BOOL
    kernel32.InitializeProcThreadAttributeList.argtypes = [wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.c_size_t)]
    kernel32.InitializeProcThreadAttributeList.restype = wintypes.BOOL
    kernel32.UpdateProcThreadAttribute.argtypes = [wintypes.LPVOID, wintypes.DWORD, ctypes.c_size_t, wintypes.LPVOID, ctypes.c_size_t, wintypes.LPVOID, ctypes.POINTER(ctypes.c_size_t)]
    kernel32.UpdateProcThreadAttribute.restype = wintypes.BOOL
    kernel32.DeleteProcThreadAttributeList.argtypes = [wintypes.LPVOID]
    kernel32.DeleteProcThreadAttributeList.restype = None
    kernel32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(SECURITY_ATTRIBUTES), wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.DuplicateHandle.argtypes = [wintypes.HANDLE, wintypes.HANDLE, wintypes.HANDLE, ctypes.POINTER(wintypes.HANDLE), wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.DuplicateHandle.restype = wintypes.BOOL
    kernel32.GetCurrentProcess.argtypes = []
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.CreateProcessW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.LPVOID, wintypes.LPVOID, wintypes.BOOL, wintypes.DWORD, wintypes.LPVOID, wintypes.LPCWSTR, wintypes.LPVOID, ctypes.POINTER(PROCESS_INFORMATION)]
    kernel32.CreateProcessW.restype = wintypes.BOOL
    kernel32.IsProcessInJob.argtypes = [wintypes.HANDLE, wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL)]
    kernel32.IsProcessInJob.restype = wintypes.BOOL
    kernel32.ResumeThread.argtypes = [wintypes.HANDLE]
    kernel32.ResumeThread.restype = wintypes.DWORD
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    kernel32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel32.TerminateJobObject.restype = wintypes.BOOL
    kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel32.TerminateProcess.restype = wintypes.BOOL
    kernel32.QueryInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    kernel32.QueryInformationJobObject.restype = wintypes.BOOL
    kernel32.GenerateConsoleCtrlEvent.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel32.GenerateConsoleCtrlEvent.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    job_handle = None
    null_handle = None
    log_handle = None
    attribute_list = None
    attribute_initialized = False
    process_info = PROCESS_INFORMATION()
    child: _WindowsJobProcess | None = None
    child_is_in_job = False

    def close_handle(handle: Any, operation: str) -> None:
        if handle:
            if not kernel32.CloseHandle(handle):
                error_code = ctypes.get_last_error()
                raise _WindowsJobProcess._win_error(operation, error_code)

    try:
        job_handle = kernel32.CreateJobObjectW(None, None)
        if not job_handle:
            error_code = ctypes.get_last_error()
            raise _WindowsJobProcess._win_error("CreateJobObjectW", error_code)
        limits = EXTENDED_LIMIT()
        limits.BasicLimitInformation.LimitFlags = 0x00002000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not kernel32.SetInformationJobObject(job_handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            error_code = ctypes.get_last_error()
            raise _WindowsJobProcess._win_error("SetInformationJobObject(ExtendedLimitInformation)", error_code)

        inherit_sa = SECURITY_ATTRIBUTES(ctypes.sizeof(SECURITY_ATTRIBUTES), None, True)
        null_handle = kernel32.CreateFileW("NUL", 0x80000000, 0x00000003, ctypes.byref(inherit_sa), 3, 0x00000080, None)
        if not null_handle or int(null_handle) == ctypes.c_void_p(-1).value:
            error_code = ctypes.get_last_error()
            raise _WindowsJobProcess._win_error("CreateFileW(NUL)", error_code)
        current_process = kernel32.GetCurrentProcess()
        source_log_handle = wintypes.HANDLE(msvcrt.get_osfhandle(log_stream.fileno()))
        duplicated_log = wintypes.HANDLE()
        if not kernel32.DuplicateHandle(current_process, source_log_handle, current_process, ctypes.byref(duplicated_log), 0, True, 0x00000002):
            error_code = ctypes.get_last_error()
            raise _WindowsJobProcess._win_error("DuplicateHandle(log)", error_code)
        log_handle = duplicated_log

        requested_size = ctypes.c_size_t()
        # The first call is documented as a size query and is expected to fail.
        ctypes.set_last_error(0)
        size_query_succeeded = kernel32.InitializeProcThreadAttributeList(
            None, 2, 0, ctypes.byref(requested_size)
        )
        size_query_error = ctypes.get_last_error()
        if size_query_succeeded or size_query_error != 122 or requested_size.value == 0:
            raise _WindowsJobProcess._win_error(
                "InitializeProcThreadAttributeList(size query)", size_query_error
            )
        attribute_list = ctypes.create_string_buffer(requested_size.value)
        attribute_ptr = ctypes.cast(attribute_list, wintypes.LPVOID)
        if not kernel32.InitializeProcThreadAttributeList(attribute_ptr, 2, 0, ctypes.byref(requested_size)):
            error_code = ctypes.get_last_error()
            raise _WindowsJobProcess._win_error("InitializeProcThreadAttributeList", error_code)
        attribute_initialized = True
        job_handles = (wintypes.HANDLE * 1)(job_handle)
        handle_list = (wintypes.HANDLE * 2)(null_handle, log_handle)
        proc_thread_attribute_job_list = 0x0002000D
        proc_thread_attribute_handle_list = 0x00020002
        if not kernel32.UpdateProcThreadAttribute(attribute_ptr, 0, proc_thread_attribute_job_list,
                                                  ctypes.cast(job_handles, wintypes.LPVOID), ctypes.sizeof(job_handles), None, None):
            error_code = ctypes.get_last_error()
            raise _WindowsJobProcess._win_error("UpdateProcThreadAttribute(JOB_LIST)", error_code)
        if not kernel32.UpdateProcThreadAttribute(attribute_ptr, 0, proc_thread_attribute_handle_list,
                                                  ctypes.cast(handle_list, wintypes.LPVOID), ctypes.sizeof(handle_list), None, None):
            error_code = ctypes.get_last_error()
            raise _WindowsJobProcess._win_error("UpdateProcThreadAttribute(HANDLE_LIST)", error_code)

        startup = STARTUPINFOEXW()
        startup.StartupInfo.cb = ctypes.sizeof(STARTUPINFOEXW)
        startup.StartupInfo.dwFlags = 0x00000100  # STARTF_USESTDHANDLES
        startup.StartupInfo.hStdInput = null_handle
        startup.StartupInfo.hStdOutput = log_handle
        startup.StartupInfo.hStdError = log_handle
        startup.lpAttributeList = attribute_ptr
        startup_info = PROCESS_INFORMATION()
        application_name = str(argv[0])
        command_line = ctypes.create_unicode_buffer(subprocess.list2cmdline([str(part) for part in argv]))
        creation_flags = 0x00080000 | 0x00000004 | 0x00000200  # EXTENDED_STARTUPINFO_PRESENT | CREATE_SUSPENDED | CREATE_NEW_PROCESS_GROUP
        created = kernel32.CreateProcessW(application_name, command_line, None, None, True, creation_flags,
                                          None, str(ROOT), ctypes.cast(ctypes.byref(startup), wintypes.LPVOID), ctypes.byref(startup_info))
        if not created:
            error_code = ctypes.get_last_error()
            raise _WindowsJobProcess._win_error("CreateProcessW", error_code)
        process_info = startup_info
        # Attribute value storage must remain alive through CreateProcessW; the
        # list can now be deleted, and child-side copies own inherited std handles.
        kernel32.DeleteProcThreadAttributeList(attribute_ptr)
        attribute_list = None
        attribute_initialized = False
        close_handle(null_handle, "CloseHandle(NUL)")
        null_handle = None
        close_handle(log_handle, "CloseHandle(log duplicate)")
        log_handle = None

        child = _WindowsJobProcess(kernel32, process_info.hProcess, process_info.hThread, job_handle, int(process_info.dwProcessId))
        job_handle = None  # ownership transferred to child wrapper
        in_job = wintypes.BOOL()
        if not kernel32.IsProcessInJob(child.process_handle, child.job_handle, ctypes.byref(in_job)):
            error_code = ctypes.get_last_error()
            raise _WindowsJobProcess._win_error("IsProcessInJob", error_code)
        if not in_job.value:
                raise RunnerContainmentError(f"CreateProcessW child pid={child.pid} is not in the requested Job")
        child_is_in_job = True
        previous_suspend_count = _windows_resume_thread(child.thread_handle)
        if previous_suspend_count != 1:
            raise RunnerError(f"ResumeThread returned unexpected suspend count {previous_suspend_count} for pid={child.pid}")
        return child
    except BaseException as exc:
        if child is not None:
            if not child_is_in_job:
                # If the membership query fails or says false, the Job may not
                # own this process. Terminate and wait the exact returned handle.
                terminated = kernel32.TerminateProcess(child.process_handle, 1)
                terminate_error = None if terminated else ctypes.get_last_error()
                result = kernel32.WaitForSingleObject(child.process_handle, 10_000)
                if result == 0:
                    child.reaped = True
                else:
                    if result == 0xFFFFFFFF:
                        wait_error = _WindowsJobProcess._win_error(
                            "WaitForSingleObject(uncontained child)", ctypes.get_last_error()
                        )
                    elif result == 258:
                        wait_error = TimeoutError("exact process handle was not signaled after termination")
                    else:
                        wait_error = RunnerError(f"unexpected exact-process wait status {result}")
                    terminate_detail = (
                        _WindowsJobProcess._win_error("TerminateProcess", terminate_error)
                        if terminate_error is not None else None
                    )
                    # Still close the Job and perform its last-handle cleanup;
                    # finish() retains an unreaped exact process handle globally.
                    try:
                        child.finish()
                    except BaseException as cleanup_exc:
                        raise RunnerContainmentError(
                            f"uncontained child pid={child.pid} cleanup incomplete; "
                            f"TerminateProcess={terminate_detail or 'succeeded'}, wait={wait_error}; "
                            f"Job close/reap={cleanup_exc}"
                        ) from exc
                    raise RunnerContainmentError(
                        f"uncontained child pid={child.pid} exact termination was not confirmed; "
                        f"TerminateProcess={terminate_detail or 'succeeded'}, wait={wait_error}"
                    ) from exc
            try:
                child.finish()
            except BaseException as cleanup_exc:
                raise RunnerContainmentError(f"Windows child creation failed and exact child cleanup was incomplete: {cleanup_exc}") from exc
        elif process_info.hProcess or process_info.hThread:
            # Defensive cleanup in case an unusual CreateProcess wrapper reports
            # a partial PROCESS_INFORMATION after failure.
            cleanup_job = job_handle
            if cleanup_job:
                kernel32.TerminateJobObject(cleanup_job, 1)
            if process_info.hProcess:
                result = kernel32.WaitForSingleObject(process_info.hProcess, 10_000)
                if result == 258 and cleanup_job:
                    close_handle(cleanup_job, "CloseHandle(Job after partial CreateProcess)")
                    job_handle = None
                    result = kernel32.WaitForSingleObject(process_info.hProcess, 10_000)
                if result == 0xFFFFFFFF:
                    error_code = ctypes.get_last_error()
                    raise RunnerContainmentError(f"CreateProcess failure cleanup wait failed: {_WindowsJobProcess._win_error('WaitForSingleObject', error_code)}") from exc
                if result == 258:
                    raise RunnerContainmentError("CreateProcess failure cleanup timed out; process was not confirmed reaped") from exc
            close_handle(process_info.hThread, "CloseHandle(partial primary thread)")
            close_handle(process_info.hProcess, "CloseHandle(partial process)")
        raise
    finally:
        if attribute_list is not None and attribute_initialized:
            try:
                kernel32.DeleteProcThreadAttributeList(ctypes.cast(attribute_list, wintypes.LPVOID))
            except Exception:
                pass
        for handle, label in ((null_handle, "CloseHandle(NUL)"), (log_handle, "CloseHandle(log duplicate)"), (job_handle, "CloseHandle(Job)")):
            if handle:
                close_handle(handle, label)


def _spawn_and_wait(argv: list[str], log_path: Path, *, stop_check: Callable[[], bool], grace_seconds: float = 8.0) -> dict[str, Any]:
    """Launch one contained child tree; POSIX fails closed without hard-crash containment."""
    if os.name != "nt":
        raise RunnerError("intraday forecast runner hard-crash containment is Windows-only; refusing uncontained launch")
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("ab") as log_stream:
        child = _spawn_windows_job_child(argv, log_stream)
        stopped = False
        try:
            while child.poll() is None:
                if stop_check():
                    stopped = True
                    try:
                        child.send_signal(signal.CTRL_BREAK_EVENT if os.name == "nt" else signal.SIGINT)
                    except (OSError, ValueError):
                        pass
                    try:
                        child.wait(timeout=grace_seconds)
                    except subprocess.TimeoutExpired:
                        child.terminate()
                        try:
                            child.wait(timeout=10.0)
                        except subprocess.TimeoutExpired:
                            child.kill()
                            child.wait(timeout=10.0)
                    break
                time.sleep(0.25)
            return {"returncode": child.wait(timeout=10.0), "stopped": stopped}
        finally:
            child.finish(timeout=10.0)


def _retryable_child_exit(returncode: int | None) -> bool:
    """Only retry unclassified/transient process failures, never known config/data errors."""
    return returncode is None or returncode not in NON_RETRYABLE_EXIT_CODES


def _manifest_matches(day: str, campaign_id: str, campaign_hash: str, repository_hash: str) -> bool:
    user_dir = Path(os.environ.get("KRONOS_USER_DIR") or ROOT / "runtime")
    results_dir = Path(os.environ.get("KRONOS_RESULTS_DIR") or user_dir / "results")
    path = results_dir / f"intraday_monitor_{day.replace('-', '')}_manifest.json"
    if not path.exists():
        return False
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    return (
        value.get("status") == "finished"
        and value.get("campaign_id") == campaign_id
        and value.get("campaign_pool_sha256") == campaign_hash
        and value.get("pool_sha256") == repository_hash
        and value.get("monitor_date") == day
    )


def run_campaign(
    *, campaign_id: str, pool_file: str | Path, days: list[str], state_dir: Path, log_dir: Path,
    monitor_script: Path, stop_file: Path | None = None, now_fn: Callable[[], dt.datetime] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    calendar_status_fn: Callable[[str], str] = _calendar_status,
    launcher: Callable[..., dict[str, Any]] = _spawn_and_wait,
    stop_event: Any | None = None,
) -> int:
    """Run or resume one explicit five-day fixed-pool capacity campaign."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", campaign_id):
        raise RunnerError("campaign_id 格式非法")
    days = _parse_days(days)
    state_dir = _assert_inside_root(state_dir, "state-dir")
    log_dir = _assert_inside_root(log_dir, "log-dir")
    monitor_script = monitor_script.resolve()
    if not monitor_script.is_file():
        raise RunnerError(f"monitor 脚本不存在: {monitor_script}")
    if stop_event is None:
        import threading
        stop_event = threading.Event()
    stop_check = lambda: _stop_requested(stop_file, stop_event)
    now_fn = now_fn or (lambda: dt.datetime.now(TZ))

    # Verify calendar evidence before persisting or launching anything.
    statuses = {day: calendar_status_fn(day) for day in days}
    unknown = [day for day, status in statuses.items() if status == "unknown"]
    closed = [day for day, status in statuses.items() if status == "closed"]
    if unknown:
        raise RunnerError(f"交易日历未覆盖这些日期，fail-closed: {', '.join(unknown)}")
    if closed:
        raise RunnerError(f"计划日期中有休市日，不启动采集: {', '.join(closed)}")
    if any(status != "open" for status in statuses.values()):
        raise RunnerError("交易日历返回未知状态，拒绝启动")

    supplied_payload, supplied_campaign_hash, supplied_repo_hash = _load_pool_file(pool_file)
    state_dir.mkdir(parents=True, exist_ok=True)
    campaign_path = state_dir / f"{campaign_id}.json"
    lock_path = state_dir / f"{campaign_id}.lock"
    campaign_dir = state_dir / campaign_id
    pool_snapshot_path = campaign_dir / "pool.json"

    with _campaign_lock(lock_path):
        if campaign_path.exists():
            state = _read_json(campaign_path)
            if (state.get("contract_version") != CAMPAIGN_CONTRACT_VERSION
                    or state.get("campaign_id") != campaign_id or state.get("campaign_pool_sha256") != supplied_campaign_hash
                    or state.get("days") != days or state.get("selection_purpose") != "capacity_research"):
                raise RunnerError("campaign_id 已存在但冻结池/交易日/用途不匹配，拒绝覆盖或重抽样")
            if not pool_snapshot_path.is_file():
                raise RunnerError("campaign state_corrupt：冻结池快照缺失，拒绝覆盖")
            stored, stored_campaign_hash, stored_repo_hash = _load_pool_file(pool_snapshot_path)
            if stored_campaign_hash != state.get("campaign_pool_sha256") or stored_repo_hash != state.get("repository_pool_sha256"):
                raise RunnerError("campaign state_corrupt：快照哈希不一致，拒绝继续")
            if stored_campaign_hash != supplied_campaign_hash or stored_repo_hash != supplied_repo_hash:
                raise RunnerError("本次 pool-file 与 campaign 原冻结池不一致，拒绝继续")
            pool_payload = stored
        else:
            if campaign_dir.exists():
                raise RunnerError("campaign state_corrupt：目录存在但无有效状态文件，拒绝覆盖")
            campaign_dir.mkdir(parents=True, exist_ok=False)
            _write_exclusive(pool_snapshot_path, (_canonical_json(supplied_payload) + "\n").encode("utf-8"))
            state = {
                "schema_version": 1, "contract_version": CAMPAIGN_CONTRACT_VERSION,
                "campaign_id": campaign_id, "selection_purpose": "capacity_research",
                "selection_version": supplied_payload["selection_version"],
                "campaign_pool_sha256": supplied_campaign_hash, "repository_pool_sha256": supplied_repo_hash,
                "pool_count": len(supplied_payload["stocks"]), "pool_snapshot": str(pool_snapshot_path),
                "days": days, "created_at": now_fn().astimezone(TZ).isoformat(timespec="seconds"),
                "status": "running", "day_runs": {day: {"status": "pending", "attempts": 0} for day in days},
            }
            _write_exclusive(campaign_path, (json.dumps(state, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
            pool_payload = supplied_payload
        if state.get("status") in {"completed", "incomplete", "failed", "stopped"}:
            LOG.info("campaign 已终态=%s，不重跑；campaign_id=%s", state["status"], campaign_id)
            return 0 if state["status"] == "completed" else 1

        def save() -> None:
            _atomic_json(campaign_path, state)

        pool_path = pool_snapshot_path.resolve()
        monitor_script = monitor_script.resolve()
        any_incomplete = False
        for day in days:
            item = state["day_runs"].setdefault(day, {"status": "pending", "attempts": 0})
            if item.get("status") == "completed":
                continue
            if item.get("status") in {"missed", "failed", "incomplete"}:
                any_incomplete = True
                continue
            today = now_fn().astimezone(TZ).date().isoformat()
            if day < today:
                item.update({"status": "missed", "reason": "process_down_past_realtime_window", "ended_at": now_fn().astimezone(TZ).isoformat(timespec="seconds")})
                any_incomplete = True
                save()
                continue
            if day > today:
                while now_fn().astimezone(TZ).date().isoformat() < day and not stop_check():
                    if not _sleep_interruptibly(30.0, sleep_fn=sleep_fn, stop_check=stop_check):
                        break
            if stop_check():
                item.update({"status": "interrupted", "reason": "stop_requested", "ended_at": now_fn().astimezone(TZ).isoformat(timespec="seconds")})
                state.update({"status": "stopped", "updated_at": now_fn().astimezone(TZ).isoformat(timespec="seconds")})
                save()
                return 1
            current = now_fn().astimezone(TZ)
            if current.date().isoformat() != day or current.time() >= SESSION_CLOSE:
                item.update({"status": "missed", "reason": "realtime_window_closed_before_start", "ended_at": current.isoformat(timespec="seconds")})
                any_incomplete = True
                save()
                continue
            if current.time() < SESSION_OPEN:
                while now_fn().astimezone(TZ).time() < SESSION_OPEN and not stop_check():
                    if not _sleep_interruptibly(15.0, sleep_fn=sleep_fn, stop_check=stop_check):
                        break
            if stop_check():
                item.update({"status": "interrupted", "reason": "stop_requested_before_session", "ended_at": now_fn().astimezone(TZ).isoformat(timespec="seconds")})
                state.update({"status": "stopped", "updated_at": now_fn().astimezone(TZ).isoformat(timespec="seconds")})
                save()
                return 1
            current = now_fn().astimezone(TZ)
            if current.date().isoformat() != day or current.time() >= SESSION_CLOSE:
                item.update({"status": "missed", "reason": "realtime_window_closed_before_start", "ended_at": current.isoformat(timespec="seconds")})
                any_incomplete = True
                save()
                continue
            late_start = current.time() > SESSION_OPEN
            item.update({"status": "running", "late_start": late_start, "started_at": item.get("started_at") or current.isoformat(timespec="seconds")})
            save()
            command = _monitor_command(day, campaign_id, pool_path, monitor_script, len(pool_payload["stocks"]))
            last_code: int | None = None
            result: dict[str, Any] = {}
            for attempt in range(len(RETRY_BACKOFF_SECONDS) + 1):
                if stop_check():
                    result = {"returncode": None, "stopped": True}
                    break
                item["attempts"] = attempt + 1
                item["last_command"] = [Path(command[0]).name, *command[1:]]
                save()
                log_path = log_dir / f"{campaign_id}_{day.replace('-', '')}.log"
                try:
                    result = launcher(command, log_path, stop_check=stop_check)
                except RunnerContainmentError as exc:
                    ended = now_fn().astimezone(TZ)
                    item.update({"status": "incomplete", "reason": f"runner_child_containment_incomplete:{exc}",
                                 "ended_at": ended.isoformat(timespec="seconds"), "returncode": None})
                    state.update({"status": "incomplete", "updated_at": ended.isoformat(timespec="seconds")})
                    save()
                    return 1
                except OSError as exc:
                    result = {"returncode": None, "stopped": False, "error_type": type(exc).__name__, "error": str(exc)}
                if result.get("stopped") or stop_check():
                    break
                last_code = result.get("returncode")
                if last_code == 0:
                    break
                if not _retryable_child_exit(last_code) or attempt >= len(RETRY_BACKOFF_SECONDS):
                    break
                if now_fn().astimezone(TZ).time() >= SESSION_CLOSE:
                    break
                item["retry_wait_seconds"] = RETRY_BACKOFF_SECONDS[attempt]
                save()
                if not _sleep_interruptibly(RETRY_BACKOFF_SECONDS[attempt], sleep_fn=sleep_fn, stop_check=stop_check):
                    result = {"returncode": last_code, "stopped": True}
                    break
            ended = now_fn().astimezone(TZ)
            if result.get("stopped") or stop_check():
                item.update({"status": "interrupted", "reason": "stop_requested", "ended_at": ended.isoformat(timespec="seconds")})
                state.update({"status": "stopped", "updated_at": ended.isoformat(timespec="seconds")})
                save()
                return 1
            manifest_ok = last_code == 0 and _manifest_matches(day, campaign_id, supplied_campaign_hash, supplied_repo_hash)
            if manifest_ok and not late_start:
                item.update({"status": "completed", "ended_at": ended.isoformat(timespec="seconds"), "returncode": 0})
            elif manifest_ok:
                item.update({"status": "incomplete", "reason": "runner_started_after_realtime_session_open", "ended_at": ended.isoformat(timespec="seconds"), "returncode": 0})
                any_incomplete = True
            else:
                item.update({"status": "failed" if not _retryable_child_exit(last_code) else "incomplete",
                             "reason": result.get("error") or f"child_exit_or_manifest_mismatch:{last_code}",
                             "returncode": last_code, "ended_at": ended.isoformat(timespec="seconds")})
                any_incomplete = True
            save()
        state["status"] = "incomplete" if any_incomplete or any(
            state["day_runs"].get(day, {}).get("status") != "completed" for day in days
        ) else "completed"
        state["updated_at"] = now_fn().astimezone(TZ).isoformat(timespec="seconds")
        save()
        return 0 if state["status"] == "completed" else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--campaign-id", required=True)
    parser.add_argument("--pool-file", required=True)
    parser.add_argument("--days", required=True, help="5 个已审计交易日，逗号分隔 YYYY-MM-DD")
    parser.add_argument("--state-dir", default=str(ROOT / "runtime" / "intraday_campaigns"))
    parser.add_argument("--log-dir", default=str(ROOT / "logs" / "intraday_campaigns"))
    parser.add_argument("--monitor-script", default=str(ROOT / "scripts" / "intraday_forecast_monitor.py"))
    parser.add_argument("--stop-file", default=None, help="创建该文件可请求 runner 停止")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    import threading
    stop_event = threading.Event()
    previous_handlers: dict[int, Any] = {}

    def request_stop(_signum: int, _frame: Any) -> None:
        stop_event.set()

    for signum in (signal.SIGINT, signal.SIGTERM):
        try:
            previous_handlers[signum] = signal.signal(signum, request_stop)
        except (OSError, ValueError):
            pass
    try:
        _assert_inside_root(Path(args.state_dir), "state-dir")
        _assert_inside_root(Path(args.log_dir), "log-dir")
        _assert_lab_runtime_paths()
        result = run_campaign(
            campaign_id=args.campaign_id, pool_file=args.pool_file, days=_parse_days(args.days),
            state_dir=Path(args.state_dir), log_dir=Path(args.log_dir), monitor_script=Path(args.monitor_script),
            stop_file=Path(args.stop_file) if args.stop_file else None, stop_event=stop_event,
        )
        return result
    except RunnerError as exc:
        LOG.error("%s", exc)
        return 2
    finally:
        for signum, handler in previous_handlers.items():
            try:
                signal.signal(signum, handler)
            except (OSError, ValueError):
                pass


def _assert_lab_runtime_paths() -> None:
    """Keep the child monitor's existing lab-only runtime guard in force."""
    from scripts.intraday_forecast_monitor import _assert_lab_runtime_paths as check
    check()


if __name__ == "__main__":
    raise SystemExit(main())
