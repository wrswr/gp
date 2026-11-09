"""Isolated research-only adapter for injected portfolio optimizer backends.

Weights emitted here are unvalidated research references. This module does not
integrate a third-party optimizer and is deliberately disconnected from C2.
"""
from __future__ import annotations

import copy
import datetime as dt
import hashlib
import json
import math
import re
import time
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Mapping, Protocol

SCHEMA = "portfolio-c3-optimizer-reference-v1"
REQUEST_SCHEMA = "portfolio-c3-optimizer-request-v1"
CODE_RE = re.compile(r"^(?:(?:SH|SZ|BJ))?(\d{6})(?:\.(?:SH|SZ|BJ))?$", re.IGNORECASE)
TOLERANCE = 1e-8
_ALLOWED_STATUSES = {"completed_reference", "backend_unavailable", "invalid_input",
                     "solver_infeasible", "search_exhausted", "timeout", "cancelled",
                     "backend_error", "nonfinite_output", "postcheck_failed", "invalid_result"}


def _json_value(value: Any) -> Any:
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("nonfinite_input")
        return value
    if isinstance(value, list):
        return [_json_value(item) for item in value]
    if isinstance(value, tuple):
        return [_json_value(item) for item in value]
    if isinstance(value, Mapping):
        if not all(isinstance(key, str) for key in value):
            raise ValueError("invalid_mapping_key")
        return {key: _json_value(item) for key, item in sorted(value.items())}
    raise ValueError("non_json_input")


def _canonical_hash(value: Any) -> str:
    raw = json.dumps(_json_value(value), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _freeze(value: Any) -> Any:
    if isinstance(value, Mapping):
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(_freeze(item) for item in value)
    return value


def _canonical_code(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    match = CODE_RE.fullmatch(value.strip())
    return match.group(1) if match else None


def _timestamp(value: Any) -> dt.datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        result = dt.datetime.fromisoformat(text)
    except (TypeError, ValueError, OverflowError):
        return None
    return result.astimezone(dt.timezone.utc) if result.tzinfo and result.utcoffset() is not None else None


@dataclass(frozen=True)
class OptimizerRequest:
    schema_version: str
    request_id: str
    as_of: str
    candidate_codes: tuple[str, ...]
    input_refs: Mapping[str, str]
    method: str
    constraints: Mapping[str, Any]
    max_evaluations: int
    deadline_budget_seconds: float
    cancellation_token: Any = field(compare=False, repr=False)
    input_hash: str = ""

    @classmethod
    def create(cls, *, request_id: str, as_of: str, candidate_codes: Any,
               input_refs: Mapping[str, str], method: str, constraints: Mapping[str, Any],
               max_evaluations: int, deadline_budget_seconds: float,
               cancellation_token: Any = None) -> "OptimizerRequest":
        if not isinstance(candidate_codes, (list, tuple)):
            raise ValueError("candidate_codes_invalid")
        normalized = [_canonical_code(code) for code in candidate_codes]
        if any(code is None for code in normalized):
            raise ValueError("candidate_code_invalid")
        if len(set(normalized)) != len(normalized):
            raise ValueError("candidate_code_duplicate")
        canonical_codes = tuple(sorted(normalized))
        if not isinstance(request_id, str) or not request_id.strip():
            raise ValueError("request_id_invalid")
        if _timestamp(as_of) is None:
            raise ValueError("as_of_invalid")
        if not isinstance(method, str) or not method.strip():
            raise ValueError("method_invalid")
        if isinstance(max_evaluations, bool) or not isinstance(max_evaluations, int) or max_evaluations < 1:
            raise ValueError("max_evaluations_invalid")
        if isinstance(deadline_budget_seconds, bool) or not isinstance(deadline_budget_seconds, (int, float)) or not math.isfinite(float(deadline_budget_seconds)) or deadline_budget_seconds <= 0:
            raise ValueError("deadline_budget_invalid")
        if not isinstance(input_refs, Mapping) or not isinstance(constraints, Mapping):
            raise ValueError("request_mapping_invalid")
        refs = _json_value(input_refs)
        if not refs or any(not isinstance(item, str) or not item for item in refs.values()):
            raise ValueError("input_refs_invalid")
        safe_constraints = _json_value(constraints)
        business = {"schema_version": REQUEST_SCHEMA, "request_id": request_id.strip(), "as_of": as_of,
                    "candidate_codes": canonical_codes, "input_refs": refs, "method": method.strip(),
                    "constraints": safe_constraints, "max_evaluations": max_evaluations,
                    "deadline_budget_seconds": float(deadline_budget_seconds)}
        return cls(REQUEST_SCHEMA, request_id.strip(), as_of, canonical_codes, _freeze(refs), method.strip(),
                   _freeze(safe_constraints), max_evaluations, float(deadline_budget_seconds), cancellation_token,
                   _canonical_hash(business))


@dataclass(frozen=True)
class OptimizerResult:
    status: str
    schema_version: str
    request_id: str
    input_hash: str
    weights: tuple[tuple[str, float], ...] = ()
    backend: str = "none"
    backend_version: str = "unknown"
    source: str = "injected_backend"
    requested_evaluations: int = 0
    called_evaluations: int = 0
    completed_evaluations: int = 0
    elapsed_seconds: float = 0.0
    reason_codes: tuple[str, ...] = ()
    effect_status: str = "not_confirmed"
    external_gate: str = "pending"

    def to_dict(self) -> dict:
        return {"status": self.status, "schema_version": self.schema_version,
                "request_id": self.request_id, "input_hash": self.input_hash,
                "weights": [{"code": code, "weight": weight} for code, weight in self.weights],
                "backend": self.backend, "backend_version": self.backend_version,
                "source": self.source,
                "counts": {"requested": self.requested_evaluations, "called": self.called_evaluations,
                           "completed": self.completed_evaluations},
                "elapsed_seconds": self.elapsed_seconds, "reason_codes": list(self.reason_codes),
                "effect_status": self.effect_status, "external_gate": self.external_gate,
                "weight_semantics": "unvalidated_research_reference_only"}


class OptimizerBackend(Protocol):
    identity: str
    version: str
    supported_methods: tuple[str, ...]
    supports_cancellation: bool

    def optimize(self, request: OptimizerRequest, control: "EvaluationControl") -> Mapping[str, Any]: ...


class EvaluationControl:
    """Cooperative evaluation counter and cancellation/deadline checkpoints."""
    def __init__(self, request: OptimizerRequest, clock: Any):
        self.request = request
        self._clock = clock
        self.called = 0
        self.completed = 0
        self.exhausted = False

    def checkpoint(self) -> str | None:
        if _cancelled(self.request.cancellation_token):
            return "cancelled"
        if self._clock() - self.started_at >= self.request.deadline_budget_seconds:
            return "timeout"
        return None

    def begin_evaluation(self) -> bool:
        reason = self.checkpoint()
        if reason:
            return False
        if self.called >= self.request.max_evaluations:
            self.exhausted = True
            return False
        self.called += 1
        return True

    def complete_evaluation(self) -> None:
        if self.completed < self.called:
            self.completed += 1

    def set_start(self, value: float) -> None:
        self.started_at = value


def _cancelled(token: Any) -> bool:
    if token is None:
        return False
    try:
        if callable(token):
            return bool(token())
        checker = getattr(token, "is_set", None)
        if callable(checker):
            return bool(checker())
        return bool(token)
    except Exception:
        return True


def _count(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _valid_request(request: Any) -> bool:
    if not isinstance(request, OptimizerRequest) or request.schema_version != REQUEST_SCHEMA:
        return False
    if not isinstance(request.request_id, str) or not request.request_id.strip():
        return False
    if _timestamp(request.as_of) is None or not isinstance(request.method, str) or not request.method.strip():
        return False
    if not isinstance(request.candidate_codes, tuple) or not request.candidate_codes:
        return False
    normalized = [_canonical_code(code) for code in request.candidate_codes]
    if any(code is None for code in normalized) or tuple(sorted(normalized)) != request.candidate_codes or len(set(normalized)) != len(normalized):
        return False
    if not isinstance(request.input_refs, Mapping) or not request.input_refs or not isinstance(request.constraints, Mapping):
        return False
    try:
        refs = _json_value(request.input_refs)
        constraints = _json_value(request.constraints)
        if any(not isinstance(value, str) or not value for value in refs.values()):
            return False
        max_evaluations = request.max_evaluations
        deadline = request.deadline_budget_seconds
        if not _count(max_evaluations) or max_evaluations == 0:
            return False
        if isinstance(deadline, bool) or not isinstance(deadline, (int, float)) or not math.isfinite(float(deadline)) or deadline <= 0:
            return False
        business = {"schema_version": REQUEST_SCHEMA, "request_id": request.request_id.strip(), "as_of": request.as_of,
                    "candidate_codes": request.candidate_codes, "input_refs": refs, "method": request.method.strip(),
                    "constraints": constraints, "max_evaluations": max_evaluations,
                    "deadline_budget_seconds": float(deadline)}
        return isinstance(request.input_hash, str) and bool(request.input_hash) and request.input_hash == _canonical_hash(business)
    except (TypeError, ValueError, OverflowError):
        return False


class FakeOptimizerBackend:
    """Deterministic local fake. No optimizer library or solver is involved."""
    identity = "fake"
    version = "1"
    supported_methods = ("hrp_reference",)
    supports_cancellation = True

    def optimize(self, request: OptimizerRequest, control: EvaluationControl) -> Mapping[str, Any]:
        if not control.begin_evaluation():
            return {"status": "search_exhausted", "weights": {}}
        control.complete_evaluation()
        n = len(request.candidate_codes)
        return {"status": "completed", "weights": {code: 1.0 / n for code in request.candidate_codes},
                "evaluations_called": 1, "evaluations_completed": 1}


class PortfolioOptimizerAdapter:
    def __init__(self, backend: OptimizerBackend | None, *, monotonic_clock=time.monotonic):
        self._backend = backend
        self._clock = monotonic_clock

    def optimize(self, request: OptimizerRequest) -> OptimizerResult:
        started = self._clock()
        if not _valid_request(request):
            return self._result("invalid_input", None, started, ["request_invalid"])
        backend = self._backend
        if backend is None:
            return self._result("backend_unavailable", request, started, ["backend_not_injected"])
        if getattr(backend, "identity", None) == "unavailable":
            return self._result("backend_unavailable", request, started, ["backend_declared_unavailable"], backend)
        if request.method not in getattr(backend, "supported_methods", ()):
            return self._result("invalid_input", request, started, ["method_not_supported"], backend)
        control = EvaluationControl(request, self._clock)
        control.set_start(started)
        pre = control.checkpoint()
        if pre:
            return self._result(pre, request, started, [pre], backend, control)
        try:
            output = backend.optimize(request, control)
        except Exception as exc:
            return self._result("backend_error", request, started, ["backend_exception", type(exc).__name__], backend, control)
        elapsed = max(0.0, self._clock() - started)
        late_reason = control.checkpoint()
        if late_reason:
            return self._result(late_reason, request, started, [late_reason, "late_backend_completion_rejected"], backend, control)
        if not isinstance(output, Mapping):
            return self._result("backend_error", request, started, ["backend_response_malformed"], backend, control)
        if output.get("status") == "unavailable":
            return self._result("backend_unavailable", request, started, ["backend_declared_unavailable"], backend, control)
        if output.get("status") == "solver_infeasible":
            return self._result("solver_infeasible", request, started, ["backend_explicit_infeasible"], backend, control)
        if control.exhausted or output.get("status") == "search_exhausted":
            return self._result("search_exhausted", request, started, ["evaluation_budget_exhausted"], backend, control)
        if output.get("status") != "completed":
            return self._result("backend_error", request, started, ["backend_status_invalid"], backend, control)
        called_reported = output.get("evaluations_called")
        completed_reported = output.get("evaluations_completed")
        if (not _count(called_reported) or not _count(completed_reported)
                or control.called > request.max_evaluations or control.completed > control.called
                or called_reported != control.called or completed_reported != control.completed
                or control.called == 0):
            return self._result("postcheck_failed", request, started, ["evaluation_counts_unreconciled"], backend, control)
        raw_weights = output.get("weights")
        if not isinstance(raw_weights, Mapping):
            return self._result("postcheck_failed", request, started, ["weights_missing_or_malformed"], backend, control)
        canonical_weights: dict[str, float] = {}
        nonfinite = False
        for raw_code, raw_weight in raw_weights.items():
            code = _canonical_code(raw_code)
            if code is None or isinstance(raw_weight, bool) or not isinstance(raw_weight, (int, float)):
                return self._result("postcheck_failed", request, started, ["weight_code_or_value_invalid"], backend, control)
            if code in canonical_weights:
                return self._result("postcheck_failed", request, started, ["duplicate_normalized_output_code"], backend, control)
            weight = float(raw_weight)
            if not math.isfinite(weight):
                nonfinite = True
                continue
            canonical_weights[code] = weight
        if nonfinite:
            return self._result("nonfinite_output", request, started, ["weight_nonfinite"], backend, control)
        if set(canonical_weights) != set(request.candidate_codes):
            return self._result("postcheck_failed", request, started, ["weight_code_set_mismatch"], backend, control)
        values = list(canonical_weights.values())
        if any(value < 0 for value in values):
            return self._result("postcheck_failed", request, started, ["negative_weight"], backend, control)
        total = math.fsum(values)
        if not math.isfinite(total):
            return self._result("nonfinite_output", request, started, ["weight_total_nonfinite"], backend, control)
        if total <= 0 or abs(total - 1.0) > TOLERANCE:
            return self._result("postcheck_failed", request, started, ["weight_sum_not_one"], backend, control)
        return self._result("completed_reference", request, started, [], backend, control,
                            tuple(sorted(canonical_weights.items())))

    def _result(self, status: str, request: OptimizerRequest | None, started: float, reasons: list[str],
                backend: Any = None, control: EvaluationControl | None = None,
                weights: tuple[tuple[str, float], ...] = ()) -> OptimizerResult:
        if status not in _ALLOWED_STATUSES:
            status, reasons, weights = "backend_error", ["internal_status_invalid"], ()
        elapsed = max(0.0, self._clock() - started)
        return OptimizerResult(status, SCHEMA, request.request_id if request else "", request.input_hash if request else "",
                               weights if status == "completed_reference" else (),
                               str(getattr(backend, "identity", "none")), str(getattr(backend, "version", "unknown")),
                               "injected_backend", request.max_evaluations if request else 0,
                               control.called if control else 0, control.completed if control else 0,
                               elapsed, tuple(sorted(set(reasons))))
