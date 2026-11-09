import base64
import shutil
import uuid
from pathlib import Path

import pytest

from research.knowledge_graph.run_lab_server import create_research_http_app


def test_opt_in_research_http_entry_requires_auth_and_uses_isolated_store():
    token = "a" * 48
    store_root = (
        Path(__file__).resolve().parents[1]
        / "runtime"
        / "knowledge_graph"
        / f"http-entry-test-{uuid.uuid4().hex}"
    )
    try:
        with pytest.raises(ValueError, match="research_token_must_be_at_least_32_characters"):
            create_research_http_app(token="short", research_root=store_root, allowed_root=store_root.parent)

        app = create_research_http_app(token=token, research_root=store_root, allowed_root=store_root.parent)
        client = app.test_client()
        endpoint = "/api/research/knowledge/status"

        denied = client.get(endpoint)
        assert denied.status_code == 401
        assert denied.headers["WWW-Authenticate"].startswith("Basic ")

        wrong = base64.b64encode(b"research:wrong-token").decode("ascii")
        assert client.get(endpoint, headers={"Authorization": f"Basic {wrong}"}).status_code == 401

        basic = base64.b64encode(f"research:{token}".encode("utf-8")).decode("ascii")
        accepted = client.get(endpoint, headers={"Authorization": f"Basic {basic}"})
        assert accepted.status_code == 200
        assert accepted.get_json()["status"] == "research_isolated"
        assert accepted.get_json()["formal_chain_touched"] is False

        bearer = client.get(endpoint, headers={"Authorization": f"Bearer {token}"})
        assert bearer.status_code == 200
    finally:
        shutil.rmtree(store_root, ignore_errors=True)
