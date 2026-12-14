"""Resolve an explicitly configured research model inside the host process."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any


_SNAPSHOT_ID = re.compile(r"^[0-9a-f]{64}$")


def load_candidate_model_snapshot(
    *, user_root: str | Path, token: str, snapshot_id: str, anchor_at: str,
) -> tuple[dict[str, Any] | None, str | None]:
    """Return a ledger/PIT-validated model; never select a model implicitly."""
    if not isinstance(snapshot_id, str) or not _SNAPSHOT_ID.fullmatch(snapshot_id):
        return None, "candidate_model_snapshot_id_invalid"
    if not isinstance(anchor_at, str) or not anchor_at.strip():
        return None, "candidate_model_anchor_invalid"
    if not isinstance(token, str) or len(token) < 32:
        return None, "candidate_model_research_token_unavailable"
    try:
        from webui.services.knowledge_graph_application_service import dispatch

        status, _headers, body = dispatch(
            root=user_root, token=token, semantic=False, method="GET",
            path=f"/api/research/knowledge/candidate-model-snapshots/{snapshot_id}",
            query=[("anchor_at", anchor_at)],
            headers={"Authorization": f"Bearer {token}"}, body=b"",
        )
        payload = json.loads(body.decode("utf-8"))
        if (status != 200 or not isinstance(payload, dict)
                or payload.get("status") != "available"
                or payload.get("model_snapshot_id") != snapshot_id
                or not isinstance(payload.get("model"), dict)):
            reason = payload.get("reason") if isinstance(payload, dict) else None
            return None, reason if isinstance(reason, str) else "candidate_model_snapshot_load_failed"
        model = payload["model"]
        if model.get("weight_snapshot_id") != snapshot_id:
            return None, "candidate_model_snapshot_identity_mismatch"
        return model, None
    except Exception:
        return None, "candidate_model_snapshot_load_failed"


__all__ = ["load_candidate_model_snapshot"]
