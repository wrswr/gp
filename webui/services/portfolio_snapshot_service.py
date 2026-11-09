"""Injectable C1 portfolio snapshot facade; no storage or provider defaults."""
from __future__ import annotations

from copy import deepcopy
from typing import Any, Callable

from analysis.portfolio.contracts import (
    build_account_snapshot,
    build_candidate_snapshot,
    build_price_snapshot,
    canonical_hash,
)


class PortfolioSnapshotService:
    """Capture candidate/account/price evidence using injected readers only."""

    def __init__(
        self,
        *,
        candidate_reader: Callable[[str, str], dict[str, Any]] | None = None,
        account_reader: Callable[[], dict[str, Any] | None] | None = None,
        price_reader: Callable[[list[str], str], list[dict[str, Any]]] | None = None,
    ) -> None:
        self._candidate_reader = candidate_reader
        self._account_reader = account_reader
        self._price_reader = price_reader

    @staticmethod
    def _stage_error(stage: str, reason_code: str, exc: Exception | None = None) -> dict[str, str]:
        item = {"stage": stage, "reason_code": reason_code}
        if exc is not None:
            item["error_class"] = type(exc).__name__
            item["diagnostic"] = str(exc)
        return item

    @staticmethod
    def _empty_candidate(source_id: str, source_kind: str, as_of: str) -> dict[str, Any]:
        return build_candidate_snapshot(
            source_id=source_id,
            source_kind=source_kind,
            as_of=as_of,
            requested_codes=[],
            records=[],
            source_total=0,
            complete=False,
        )

    @staticmethod
    def _empty_prices(as_of: str, requested_codes: list[Any], max_age_seconds: int) -> dict[str, Any]:
        return build_price_snapshot(
            as_of=as_of,
            records=[],
            requested_codes=requested_codes,
            max_age_seconds=max_age_seconds,
        )

    def capture(
        self,
        *,
        source_id: str,
        source_kind: str,
        as_of: str,
        max_age_seconds: int = 86400,
    ) -> dict[str, Any]:
        """Read each configured reader at most once and return immutable evidence."""
        # Validate source identity, kind, timestamp, and quote-age window before
        # any injected callback can be touched. These contract calls are pure.
        empty_candidate = self._empty_candidate(source_id, source_kind, as_of)
        self._empty_prices(as_of, [], max_age_seconds)
        canonical_as_of = empty_candidate["as_of"]
        errors: list[dict[str, str]] = []

        candidate_snapshot: dict[str, Any]
        candidate_requested_raw: list[Any] = []
        if self._candidate_reader is None:
            errors.append(self._stage_error("candidate", "candidate_reader_not_provided"))
            candidate_snapshot = empty_candidate
        else:
            try:
                returned = deepcopy(self._candidate_reader(source_id, source_kind))
                if not isinstance(returned, dict):
                    raise ValueError("candidate_reader_must_return_object")
                if not isinstance(returned.get("requested_codes"), list):
                    raise ValueError("candidate_requested_codes_must_be_list")
                if not isinstance(returned.get("records"), list):
                    raise ValueError("candidate_records_must_be_list")
                candidate_requested_raw = deepcopy(returned["requested_codes"])
                candidate_snapshot = build_candidate_snapshot(
                    source_id=source_id,
                    source_kind=source_kind,
                    as_of=canonical_as_of,
                    requested_codes=returned["requested_codes"],
                    records=returned["records"],
                    source_total=returned.get("source_total"),
                    complete=returned.get("complete", True),
                )
            except Exception as exc:
                errors.append(self._stage_error("candidate", "candidate_snapshot_error", exc))
                # Preserve an already-read request cohort even when row/schema
                # validation fails. Mark it incomplete and never promote rows.
                try:
                    candidate_snapshot = build_candidate_snapshot(
                        source_id=source_id,
                        source_kind=source_kind,
                        as_of=canonical_as_of,
                        requested_codes=candidate_requested_raw,
                        records=[],
                        complete=False,
                    )
                except Exception:
                    candidate_snapshot = self._empty_candidate(
                        source_id, source_kind, canonical_as_of
                    )

        account_envelope: dict[str, Any] | None = None
        account_reader_failed = False
        if self._account_reader is None:
            errors.append(self._stage_error("account", "account_reader_not_provided"))
        else:
            try:
                returned = deepcopy(self._account_reader())
                if returned is not None and not isinstance(returned, dict):
                    raise ValueError("account_reader_must_return_object_or_none")
                if returned is not None:
                    if "source_id" not in returned:
                        raise ValueError("account_source_id_required")
                    if not isinstance(returned.get("positions"), list):
                        raise ValueError("account_positions_must_be_list")
                account_envelope = returned
            except Exception as exc:
                account_reader_failed = True
                errors.append(self._stage_error("account", "account_reader_error", exc))

        positions: list[Any] = []
        if isinstance(account_envelope, dict):
            positions = account_envelope["positions"]
        requested_union = deepcopy(candidate_requested_raw)
        requested_union.extend(
            deepcopy(position.get("code"))
            for position in positions
            if isinstance(position, dict)
        )
        # The contract owns code normalization and preserves invalid/duplicate
        # requests in its audit. This empty quote snapshot supplies normalized,
        # sorted keys to the single price-reader call.
        normalized_price_keys = self._empty_prices(
            canonical_as_of, requested_union, max_age_seconds
        ).get("prices", {})
        normalized_codes = sorted(normalized_price_keys)

        price_records: list[Any] = []
        if self._price_reader is None:
            errors.append(self._stage_error("price", "price_reader_not_provided"))
        else:
            try:
                returned = deepcopy(self._price_reader(list(normalized_codes), canonical_as_of))
                if not isinstance(returned, list):
                    raise ValueError("price_reader_must_return_list")
                price_records = returned
            except Exception as exc:
                errors.append(self._stage_error("price", "price_reader_error", exc))
                price_records = [
                    {
                        "code": code,
                        "price": None,
                        "price_at": None,
                        "received_at": None,
                        "source_id": "price_reader_error",
                        "basis": "quote",
                        "raw_error": {
                            "error_class": type(exc).__name__,
                            "message": str(exc),
                        },
                    }
                    for code in normalized_codes
                ]

        try:
            price_snapshot = build_price_snapshot(
                as_of=canonical_as_of,
                records=price_records,
                requested_codes=requested_union,
                max_age_seconds=max_age_seconds,
            )
        except Exception as exc:
            errors.append(self._stage_error("price", "price_snapshot_error", exc))
            price_snapshot = self._empty_prices(
                canonical_as_of, requested_union, max_age_seconds
            )

        account_source_id = "account_not_provided"
        account_record = None
        if account_reader_failed:
            account_source_id = "account_reader_error"
        elif isinstance(account_envelope, dict):
            account_source_id = account_envelope["source_id"]
            account_record = account_envelope.get("account")
        try:
            account_snapshot = build_account_snapshot(
                as_of=canonical_as_of,
                account=account_record,
                positions=positions,
                prices=price_snapshot,
                source_id=account_source_id,
            )
        except Exception as exc:
            errors.append(self._stage_error("account", "account_snapshot_error", exc))
            account_snapshot = build_account_snapshot(
                as_of=canonical_as_of,
                account=None,
                positions=[],
                prices=price_snapshot,
                source_id="account_snapshot_error",
            )

        stage_errors = sorted(errors, key=lambda item: (item["stage"], item["reason_code"]))
        children = {
            "candidate_snapshot": candidate_snapshot,
            "account_snapshot": account_snapshot,
            "price_snapshot": price_snapshot,
        }
        ready = (
            not stage_errors
            and all(snapshot.get("status") == "ready" for snapshot in children.values())
        )
        payload = {
            "schema_version": "portfolio-snapshot-c1-v1",
            "as_of": canonical_as_of,
            "source_id": source_id.strip(),
            "source_kind": source_kind,
            **children,
            "status": "ready" if ready else "data_incomplete",
            "reason_codes": [] if ready else ["snapshot_stage_incomplete"],
            "stage_errors": stage_errors,
            "effect_status": "not_confirmed",
        }
        input_hash = canonical_hash(payload)
        return deepcopy({
            **payload,
            "snapshot_id": f"portfolio:{input_hash}",
            "input_hash": input_hash,
        })
