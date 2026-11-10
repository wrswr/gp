"""Research-only Flask app mounted by the primary application.

The host injects authentication, while the research store remains under its
own configured data root and never becomes the formal prediction/trading
result database. The same app can also be served by the standalone research
runner for local operations.
"""
from __future__ import annotations

from pathlib import Path
from typing import Callable

from .api import create_blueprint
from .service import KnowledgeGraphResearchService
from .store import KnowledgeGraphStore
from .vector_index import FastEmbedLocalProvider, PersistentVectorIndex


def create_isolated_lab_app(
    *, authorize_request: Callable[[], bool], enable_local_semantic_index: bool = False,
    research_root: str | Path | None = None, allowed_root: str | Path | None = None,
):
    """Build an opt-in app; semantic indexing is explicit and always offline.

    Leaving ``enable_local_semantic_index`` false keeps the service usable when
    the optional embedding dependency/model is absent and reports semantic
    retrieval as unavailable. Enabling it accepts only the pinned model under
    this isolated working copy; no fallback model or network download exists.
    """
    if not callable(authorize_request):
        raise ValueError("host_authenticator_required")
    try:
        from flask import Flask
    except ImportError as exc:
        raise RuntimeError("Flask_required_to_mount_isolated_research_app") from exc

    store_root = research_root or (Path(__file__).resolve().parents[2] / "lab_tmp" / "knowledge_graph")
    store = (KnowledgeGraphStore(store_root) if allowed_root is None
             else KnowledgeGraphStore(store_root, allowed_root=allowed_root))
    evidence_index = None
    if enable_local_semantic_index:
        provider = FastEmbedLocalProvider()
        evidence_index = PersistentVectorIndex(
            store,
            namespace="bge-small-zh-v1-5-r0",
            embedder=provider,
        )
    service = KnowledgeGraphResearchService(store, evidence_index=evidence_index)
    app = Flask("lumo_knowledge_research")
    app.config["LUMO_RESEARCH_ONLY"] = True
    app.config["LUMO_FORMAL_CHAIN_TOUCHED"] = False
    app.register_blueprint(create_blueprint(service, authorize_request=authorize_request))
    app.extensions["lumo_knowledge_graph_service"] = service
    return app
