"""Serial daily diagnostics for the exact requested batch, using local input only.

The frozen roster and append-only attempts live in the existing daily forecast
repository. Neither recommendation eligibility nor score controls membership.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import logging
import re
from typing import Any, Callable
import uuid
from zoneinfo import ZoneInfo

from data_store.daily_forecast_repo import DailyForecastRepository, sha256_json

logger = logging.getLogger(__name__)
TARGET_VERSION = "next_3_valid_stock_bars_v1"
TERMINAL_STATUSES = (
    "produced", "abstained", "no_output", "blocked_data", "protocol_broken", "run_failed",
)


class DailyReviewBatchService:
    def __init__(self, repository: DailyForecastRepository, runner: Callable[..., dict],
                 clock: Callable[[], datetime] | None = None,
                 candidate_model_snapshot_id: str | None = None):
        self.repository = repository
        self.runner = runner
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.candidate_model_snapshot_id = (
            candidate_model_snapshot_id.strip()
            if isinstance(candidate_model_snapshot_id, str) and candidate_model_snapshot_id.strip()
            else None
        )

    def _now(self) -> str:
        value = self.clock()
        if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("batch_review_clock_requires_timezone")
        return value.isoformat()

    def _terminal(self, result: dict[str, Any], request_id: str) -> tuple[str, str]:
        diagnostics = result.get("candidate_diagnostics")
        if not isinstance(diagnostics, dict) or not diagnostics:
            return "run_failed", "candidate_diagnostics_contract_invalid"
        score = diagnostics.get("factor_model_score") or {}
        if diagnostics.get("status") == "unavailable":
            return "blocked_data", str(diagnostics.get("reason") or "candidate_input_unavailable")
        if isinstance(score, dict) and score.get("status") == "candidate_score_only":
            archive = result.get("candidate_persistence")
            if (not isinstance(archive, dict) or archive.get("status") != "saved"
                    or not archive.get("forecast_id") or not archive.get("event_id")
                    or not archive.get("event_sha256")):
                return "run_failed", "candidate_evidence_not_archived"
            events = self.repository.list_events(archive["forecast_id"])
            if not any(
                event.get("event_type") == "candidate_diagnostics"
                and event.get("event_id") == archive["event_id"]
                and event.get("event_sha256") == archive["event_sha256"]
                and event.get("request_id") == request_id
                and event.get("diagnostics") == diagnostics
                for event in events
            ):
                return "run_failed", "candidate_archive_binding_mismatch"
            if score.get("direction") in {"up", "down"}:
                return "produced", "frozen_candidate_direction_produced"
            if score.get("direction") == "abstain":
                return "abstained", "frozen_candidate_direction_abstained"
        if not isinstance(score, dict):
            return "run_failed", "candidate_model_contract_invalid"
        return "no_output", str(score.get("reason") or "candidate_model_not_supplied")

    @staticmethod
    def _valid_market_input_ref(code: str, value: Any) -> bool:
        if not isinstance(value, dict):
            return False
        expected_fields = {
            "code", "source", "trade_date", "adjustment_mode", "basis_reference_status",
            "basis_reference", "data_as_of", "input_sha256",
            "observation_cutoff_at", "observation_batch_refs",
        }
        if set(value) != expected_fields or value.get("code") != code:
            return False
        if (not isinstance(value.get("source"), str) or not value["source"].strip()
                or value.get("adjustment_mode") != "qfq"
                or value.get("basis_reference_status") != "known"):
            return False
        as_of = value.get("data_as_of")
        trade_date = value.get("trade_date")
        basis = value.get("basis_reference")
        if (not isinstance(as_of, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", as_of)
                or trade_date != as_of or basis != f"front_adjusted_as_of_{as_of}"):
            return False
        if not isinstance(value.get("input_sha256"), str) or not re.fullmatch(
                r"[0-9a-f]{64}", value["input_sha256"]):
            return False
        try:
            cutoff = datetime.fromisoformat(
                str(value.get("observation_cutoff_at") or "").replace("Z", "+00:00")
            )
            if cutoff.tzinfo is None or cutoff.utcoffset() is None:
                return False
        except (ValueError, TypeError):
            return False
        if as_of > cutoff.astimezone(ZoneInfo("Asia/Shanghai")).date().isoformat():
            return False
        refs = value.get("observation_batch_refs")
        if not isinstance(refs, list) or not refs:
            return False
        for ref in refs:
            if not isinstance(ref, dict):
                return False
            if ref.get("code") != code or ref.get("source") != value.get("source"):
                return False
            received_at = ref.get("received_at")
            try:
                received = datetime.fromisoformat(str(received_at or "").replace("Z", "+00:00"))
                if received.tzinfo is None or received.utcoffset() is None or received > cutoff:
                    return False
            except (ValueError, TypeError):
                return False
            if (not isinstance(ref.get("batch_id"), str) or not ref["batch_id"].strip()
                    or not isinstance(ref.get("payload_sha256"), str)
                    or not re.fullmatch(r"[0-9a-f]{64}", ref["payload_sha256"])):
                return False
        return True

    def run(self, *, cohort_id: str, codes: list[str], executable_codes: list[str],
            submitted_codes: list[str], blocked_reason: str | None = None,
            market_input_refs: dict[str, dict[str, Any]] | None = None,
            enforce_market_input_freeze: bool = False,
            progress_callback: Callable[[dict[str, Any]], None] | None = None) -> dict[str, Any]:
        # No silent deduplication here: the caller freezes unique execution units
        # and retains every submitted token separately for denominator auditing.
        if len(set(executable_codes)) != len(executable_codes) or not set(executable_codes).issubset(codes):
            raise ValueError("batch_review_execution_roster_invalid")
        market_input_refs = market_input_refs if isinstance(market_input_refs, dict) else {}
        cohort_freeze_issue = None
        cohort_cutoff = None
        cohort_trade_date = None
        if enforce_market_input_freeze:
            valid_refs = [
                market_input_refs.get(code) for code in executable_codes
                if self._valid_market_input_ref(code, market_input_refs.get(code))
            ]
            cutoffs, trade_dates = set(), set()
            for ref in valid_refs:
                try:
                    cutoffs.add(datetime.fromisoformat(
                        str(ref["observation_cutoff_at"]).replace("Z", "+00:00")
                    ).astimezone(timezone.utc).isoformat())
                    trade_dates.add(ref["trade_date"])
                except (ValueError, TypeError):
                    cohort_freeze_issue = "cohort_market_input_ref_invalid"
                    break
            if len(cutoffs) > 1:
                cohort_freeze_issue = "cohort_market_input_cutoff_mixed"
            elif len(trade_dates) > 1:
                cohort_freeze_issue = "cohort_market_input_trade_date_mixed"
            cohort_cutoff = next(iter(cutoffs), None)
            cohort_trade_date = next(iter(trade_dates), None)
            if executable_codes and not valid_refs and cohort_freeze_issue is None:
                cohort_freeze_issue = "cohort_market_input_ref_unavailable"
        from research.knowledge_graph.pipeline_manifest import pipeline_code_manifest

        manifest = self.repository.create_review_cohort({
            "schema_version": "daily-review-cohort-v1", "cohort_id": cohort_id,
            "created_at": self._now(), "codes": codes, "submitted_codes": submitted_codes,
            "executable_codes": executable_codes, "target_version": TARGET_VERSION,
            "roster_sha256": sha256_json(codes),
            "mode": "not_run" if blocked_reason else "current",
            "unit_role": "request_slot_not_evaluation_unit",
            "input_policy": "scheduled_local_snapshot_only",
            "implementation_manifest": pipeline_code_manifest(),
            "candidate_model_snapshot_id": self.candidate_model_snapshot_id,
            "candidate_model_binding": (
                "explicit_snapshot" if self.candidate_model_snapshot_id is not None else "not_configured"
            ),
            "market_input_policy": (
                "same_scoring_cutoff_qfq_observation_ref" if enforce_market_input_freeze
                else "legacy_local_snapshot_policy"
            ),
            "market_input_freeze": ({
                "observation_cutoff_at": cohort_cutoff,
                "trade_date": cohort_trade_date,
                "cohort_issue": cohort_freeze_issue,
            } if enforce_market_input_freeze else None),
            "blocked_reason": blocked_reason,
            "effect_status": "not_confirmed",
        })
        if progress_callback is not None:
            try:
                progress_callback({
                    "phase": "formal_prediction", "processed_stock_count": 0,
                    "total_stock_count": len(codes),
                })
            except Exception:
                logger.exception("Batch daily diagnostics initial progress callback failed")
        results = {}
        statuses = Counter()
        executable = set(executable_codes)
        total_units = len(codes)
        for code in codes:
            attempt_id = uuid.uuid4().hex
            market_input_ref = market_input_refs.get(code)
            market_input_valid = self._valid_market_input_ref(code, market_input_ref)
            unit_binding = {
                "cohort_id": cohort_id, "code": code, "target_version": TARGET_VERSION,
                "candidate_model_snapshot_id": self.candidate_model_snapshot_id,
            }
            if market_input_valid:
                unit_binding["market_input_sha256"] = market_input_ref["input_sha256"]
            unit_id = sha256_json(unit_binding)
            request_id = "batch-" + sha256_json({"unit_id": unit_id, "attempt_id": attempt_id})
            identity = {"code": code, "attempt_id": attempt_id, "unit_id": unit_id, "request_id": request_id}
            self.repository.append_review_cohort_event(cohort_id, {
                **identity, "event_id": attempt_id + "-started", "status": "running",
                "recorded_at": self._now(),
            })
            if blocked_reason or code not in executable:
                reason = blocked_reason or "analysis_cap_not_scheduled"
                status = "blocked_data" if blocked_reason else "no_output"
                result = {"candidate_diagnostics": {"status": "unavailable", "reason": reason,
                          "effect_status": "not_confirmed", "formal_chain_touched": False}}
            elif enforce_market_input_freeze and (cohort_freeze_issue or not market_input_valid):
                status, reason = "blocked_data", (
                    cohort_freeze_issue or "batch_market_input_ref_unavailable_or_invalid"
                )
                result = {"candidate_diagnostics": {"status": "unavailable", "reason": reason,
                          "effect_status": "not_confirmed", "formal_chain_touched": False}}
            else:
                # Formal B0/B1 forecasts do not depend on a configured KG trial model.
                # Always run the frozen local-snapshot runner for executable codes so
                # formal 3-day forecasts are produced and archived independently while
                # candidate_diagnostics honestly records candidate_model_not_supplied.
                try:
                    result = self.runner({
                        "code": code, "mode": "current", "request_id": request_id,
                        "batch_context": {
                            "cohort_id": cohort_id,
                            "slot_id": unit_id,
                            "attempt_id": attempt_id,
                            "target_version": TARGET_VERSION,
                            "candidate_model_snapshot_id": self.candidate_model_snapshot_id,
                            **({"market_input_freeze": {
                                "observation_cutoff_at": market_input_ref["observation_cutoff_at"],
                                "trade_date": market_input_ref["trade_date"],
                                "market_input_ref": market_input_ref,
                            }} if market_input_valid and enforce_market_input_freeze else {}),
                        },
                    })
                    if not isinstance(result, dict):
                        raise ValueError("batch_review_runner_contract_invalid")
                    # Validate before appending so a non-JSON provider value becomes
                    # a persisted failed attempt rather than losing the denominator.
                    sha256_json(result)
                    status, reason = self._terminal(result, request_id)
                except Exception:
                    logger.exception("Batch daily diagnostics failed for %s request %s", code, request_id)
                    status, reason = "run_failed", "batch_daily_review_failed"
                    result = {"candidate_diagnostics": {"status": "unavailable", "reason": reason,
                              "effect_status": "not_confirmed", "formal_chain_touched": False}}
            event = self.repository.append_review_cohort_event(cohort_id, {
                **identity, "event_id": attempt_id + "-terminal", "status": status,
                "reason": reason, "recorded_at": self._now(), "result": result,
            })
            results[code] = {**result, "batch_candidate_attempt": {
                **identity, "cohort_id": cohort_id, "status": status, "reason": reason,
                "event_sha256": event["event_sha256"],
            }}
            statuses[status] += 1
            if progress_callback is not None:
                try:
                    progress_callback({
                        "phase": "formal_prediction",
                        "processed_stock_count": len(results),
                        "total_stock_count": total_units,
                        "last_code": code,
                        "last_status": status,
                        "last_reason": reason,
                    })
                except Exception:
                    logger.exception("Batch daily diagnostics progress callback failed for %s", code)
        counts = {
            "requested_units": len(codes),
            "submitted_tokens": len(submitted_codes),
            "terminal_units": sum(statuses.values()),
            **{status: int(statuses.get(status, 0)) for status in TERMINAL_STATUSES},
        }
        # Preserve any future status emitted by a newer terminal classifier so
        # callers can detect an unknown outcome instead of silently losing it.
        counts.update({status: int(count) for status, count in statuses.items()
                       if status not in TERMINAL_STATUSES})
        return {"manifest": manifest, "by_code": results, "counts": counts,
                "effect_status": "not_confirmed"}
