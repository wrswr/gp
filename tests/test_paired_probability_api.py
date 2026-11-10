import base64
import shutil
import uuid
from pathlib import Path

from research.knowledge_graph.run_lab_server import create_research_http_app


def test_paired_probability_api_is_authenticated_and_research_only():
    token = "p" * 48
    store_root = Path(__file__).resolve().parents[1] / "runtime" / "knowledge_graph" / f"paired-api-{uuid.uuid4().hex}"
    try:
        app = create_research_http_app(token=token, research_root=store_root, allowed_root=store_root.parent)
        client = app.test_client()
        endpoint = "/api/research/knowledge/evaluate/paired-probability"
        credential = base64.b64encode(f"research:{token}".encode()).decode()
        assert client.post(endpoint, json={}).status_code == 401
        malformed = client.post(endpoint, headers={"Authorization": "Basic " + credential}, json={})
        assert malformed.status_code == 400
        response = client.post(
            endpoint,
            headers={"Authorization": "Basic " + credential},
            json={
                "paired_experiment_id": "paired-api-1", "trial_version_id": "trial-m1",
                "target_version": "next_3_valid_stock_bars_v1", "rows": [],
                "sampling_seed": 17, "created_at": "2026-10-06T17:00:00+08:00",
                "paired_manifest_sha256": "a" * 64, "trial_spec_sha256": "b" * 64,
                "universe_roster_sha256": "c" * 64,
            },
        )
        assert response.status_code == 200
        payload = response.get_json()
        assert payload["status"] == "not_evaluable"
        assert payload["evaluation_record"]["metadata"]["paired_manifest_sha256"] == "a" * 64
        assert payload["evaluation_record"]["metadata"]["production_status"] == "research_only"
        assert not (store_root / "research.sqlite3").exists()
    finally:
        shutil.rmtree(store_root, ignore_errors=True)
