"""Read isolated retrospective 1-5 day replay artifacts for page display."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any


_CODE_RE = re.compile(r"^[0-9]{6}$")


def load_latest_short_term_replay(code: str, user_root: str | Path) -> dict[str, Any] | None:
    """Load up to three recent monthly replays from one verified source batch.

    Replay artifacts are display-only. They are never merged into live forecast
    snapshots, matured-forward sample ledgers, or recommendation admission.
    """
    code = str(code or "").strip()
    if not _CODE_RE.fullmatch(code):
        return None
    root = Path(user_root) / "research" / "retrospective_replays"
    candidates = sorted(root.glob(f"{code}_*.json"), reverse=True)
    selected: list[tuple[str, dict[str, Any], list[dict[str, Any]]]] = []
    selected_months: set[str] = set()
    source_identity: tuple[str, str, str, str] | None = None
    for path in candidates:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            continue
        if not isinstance(payload, dict):
            continue
        if payload.get("origin") != "retrospective_replay" or payload.get("code") != code:
            continue
        month = str(payload.get("month") or "")
        if not re.fullmatch(r"\d{4}-\d{2}", month) or month in selected_months:
            continue
        batch_id = str(payload.get("source_batch_id") or "").strip()
        source = str(payload.get("source") or "").strip()
        adjustment = str(payload.get("adjustment_mode") or "").strip()
        anchor = str(payload.get("adjustment_anchor") or "").strip()
        if (
            not batch_id
            or source not in {"pingan_terminal", "baostock"}
            or payload.get("source_contract_status") != "known"
            or adjustment != "qfq"
            or not anchor
        ):
            continue
        identity = (batch_id, source, adjustment, anchor)
        if source_identity is not None and identity != source_identity:
            continue
        rows = payload.get("rows")
        if not isinstance(rows, list) or not rows:
            continue
        month_rows = [
            row for row in rows
            if isinstance(row, dict) and str(row.get("as_of") or "").startswith(month + "-")
        ]
        if not month_rows:
            continue
        if source_identity is None:
            source_identity = identity
        selected.append((month, payload, month_rows))
        selected_months.add(month)
        if len(selected) == 3:
            break
    if not selected:
        return None

    ordered_months = sorted(selected_months)
    rows_by_date: dict[str, dict[str, Any]] = {}
    for _month, _payload, month_rows in selected:
        for row in month_rows:
            rows_by_date.setdefault(str(row["as_of"]), row)
    latest_payload = selected[0][1]
    month_label = (
        f"{ordered_months[0]}至{ordered_months[-1]}"
        if len(ordered_months) > 1
        else ordered_months[0]
    )
    return {
        "month": month_label,
        "months": ordered_months,
        "origin": "retrospective_replay",
        "display_note": str(latest_payload.get("display_note") or "研究性历史回放，与实盘冻结样本分开。"),
        "source": source_identity[1],
        "source_batch_id": source_identity[0],
        "adjustment_anchor": source_identity[3],
        "rows": [rows_by_date[day] for day in sorted(rows_by_date)],
    }
