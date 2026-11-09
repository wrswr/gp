"""Unrun T3 archive-backed index rebuild assertions for unified acceptance."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from research.knowledge_graph.service import KnowledgeGraphResearchService
from research.knowledge_graph.store import KnowledgeGraphStore
from research.knowledge_graph.vector_index import PersistentVectorIndex


class _DeterministicEmbedder:
    model_version = "t3-rebuild-fixture-v1"
    model_sha256 = "c" * 64
    dimension = 2

    def embed(self, texts):
        result = []
        for text in texts:
            value = float((sum(text.encode("utf-8")) % 997) + 1)
            result.append([value, 1.0])
        return result


@pytest.fixture
def rebuild_store():
    root = Path(__file__).resolve().parents[1] / "lab_tmp" / "knowledge_graph"
    root.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=root, prefix="t3-rebuild-") as run_root:
        yield KnowledgeGraphStore(run_root)


def _append_document(store, *, doc_id: str, content: bytes, archive: bool = True, approve: bool = True):
    service = KnowledgeGraphResearchService(store)
    now = datetime.now(timezone.utc)
    source = {
        "schema_version": 1,
        "revision": 1,
        "doc_id": doc_id,
        "source_id": f"source-{doc_id}",
        "content_sha256": hashlib.sha256(content).hexdigest(),
        "published_at": (now - timedelta(days=2)).isoformat(),
        "first_seen_at": (now - timedelta(days=1)).isoformat(),
        "time_precision": "instant",
        "capture_status": "captured",
        "license_scope": "internal_research",
        "metadata": {"encoding": "utf-8", "resolved_entity_ids": ["company-1"]},
    }
    if archive:
        source["raw_ref"] = service._persist_raw(source["source_id"], content, "bin")
    store.append("source_document", source, pit_anchor_at=now.isoformat())
    if approve:
        review = service.review_source_permission(
            doc_id, dataset="company_documents", approved_for_research=True,
            reviewer_ref="synthetic-review", reason="isolated fixture",
            evidence_sha256=source["content_sha256"],
        )
        assert review["status"] == "appended"


def test_archive_rebuild_is_separate_complete_and_content_deterministic(rebuild_store):
    content = "公司公告：产品进入新应用领域，项目预计分阶段落地。".encode("utf-8")
    _append_document(rebuild_store, doc_id="doc-rebuild-1", content=content)
    embedder = _DeterministicEmbedder()
    active = PersistentVectorIndex(rebuild_store, namespace="existing", embedder=embedder)
    original_corpus = active.corpus_sha256
    service = KnowledgeGraphResearchService(rebuild_store, evidence_index=active)

    first = service.rebuild_semantic_index_from_archives(candidate_namespace="candidate-a")
    second = service.rebuild_semantic_index_from_archives(candidate_namespace="candidate-b")

    assert first["status"] == second["status"] == "complete"
    assert first["candidate_only"] is second["candidate_only"] is True
    assert first["counts"]["source_ledger_rows_seen"] == 2
    assert first["counts"]["source_revisions_superseded"] == 1
    assert first["counts"]["latest_document_slots"] == 1
    assert first["counts"]["documents_indexed_complete"] == 1
    assert first["semantic_content_sha256"] == second["semantic_content_sha256"]
    assert active.corpus_sha256 == original_corpus

    candidate = PersistentVectorIndex(rebuild_store, namespace="candidate-a", embedder=embedder)
    anchor = (datetime.now(timezone.utc) + timedelta(seconds=5)).isoformat()
    search = candidate.search("产品落地", anchor_at=anchor)
    assert search["status"] == "complete"
    assert search["index_config_sha256"] == first["index_config_sha256"]


def test_archive_rebuild_keeps_missing_archive_in_denominator_and_blocks_search(rebuild_store):
    _append_document(
        rebuild_store, doc_id="doc-without-archive", content=b"archived bytes absent", archive=False,
    )
    active = PersistentVectorIndex(rebuild_store, namespace="existing", embedder=_DeterministicEmbedder())
    service = KnowledgeGraphResearchService(rebuild_store, evidence_index=active)

    result = service.rebuild_semantic_index_from_archives(candidate_namespace="candidate-missing")

    assert result["status"] == "partial"
    assert result["counts"]["latest_document_slots"] == 1
    assert result["counts"]["documents_unavailable"] == 1
    assert result["errors"]["raw_archive_reference_invalid"] == 1
    candidate = PersistentVectorIndex(rebuild_store, namespace="candidate-missing", embedder=_DeterministicEmbedder())
    search = candidate.search("任意查询", anchor_at=datetime.now(timezone.utc).isoformat())
    assert search["status"] == "unavailable"
    assert search["reason"] == "archive_rebuild_candidate_not_complete"


def test_archive_rebuild_fails_closed_without_current_source_permission(rebuild_store):
    _append_document(
        rebuild_store, doc_id="doc-unreviewed", content=b"source permission missing", approve=False,
    )
    active = PersistentVectorIndex(rebuild_store, namespace="existing", embedder=_DeterministicEmbedder())
    service = KnowledgeGraphResearchService(rebuild_store, evidence_index=active)

    result = service.rebuild_semantic_index_from_archives(candidate_namespace="candidate-unreviewed")

    assert result["status"] == "partial"
    assert result["counts"]["documents_processed"] == 1
    assert result["counts"]["documents_unavailable"] == 1
    assert any("source_permission_not_current_for_company_documents" in key for key in result["errors"])


def test_archive_rebuild_rejects_path_escape_and_content_hash_mismatch(rebuild_store):
    tampered_content = b"original archived bytes"
    _append_document(rebuild_store, doc_id="doc-tampered", content=tampered_content)
    tampered_row = rebuild_store.get_record("source_document", "doc-tampered")
    raw_path = rebuild_store.root / tampered_row["payload"]["raw_ref"]
    raw_path.write_bytes(b"changed after archival")

    traversal_content = b"path traversal source"
    _append_document(
        rebuild_store, doc_id="doc-traversal", content=traversal_content, approve=False,
    )
    source = rebuild_store.get_record("source_document", "doc-traversal")
    traversal_revision = dict(source["payload"])
    traversal_revision["revision"] = source["revision"] + 1
    traversal_revision["raw_ref"] = "raw/../escaped.bin"
    rebuild_store.append(
        "source_document", traversal_revision,
        pit_anchor_at=datetime.now(timezone.utc).isoformat(),
    )
    review = KnowledgeGraphResearchService(rebuild_store).review_source_permission(
        "doc-traversal", dataset="company_documents", approved_for_research=True,
        reviewer_ref="synthetic-review", reason="isolated fixture",
        evidence_sha256=hashlib.sha256(traversal_content).hexdigest(),
    )
    assert review["status"] == "appended"

    active = PersistentVectorIndex(rebuild_store, namespace="existing", embedder=_DeterministicEmbedder())
    service = KnowledgeGraphResearchService(rebuild_store, evidence_index=active)
    result = service.rebuild_semantic_index_from_archives(candidate_namespace="candidate-untrusted-archives")

    assert result["status"] == "partial"
    assert result["counts"]["latest_document_slots"] == 2
    assert result["counts"]["documents_unavailable"] == 2
    assert result["errors"]["raw_archive_hash_mismatch"] == 1
    assert result["errors"]["raw_archive_path_invalid"] == 1


def test_archive_rebuild_does_not_overwrite_existing_candidate_namespace(rebuild_store):
    _append_document(rebuild_store, doc_id="doc-once", content=b"one immutable build")
    active = PersistentVectorIndex(rebuild_store, namespace="existing", embedder=_DeterministicEmbedder())
    service = KnowledgeGraphResearchService(rebuild_store, evidence_index=active)
    first = service.rebuild_semantic_index_from_archives(candidate_namespace="candidate-once")

    repeated = service.rebuild_semantic_index_from_archives(candidate_namespace="candidate-once")

    assert first["status"] == "complete"
    assert repeated["status"] == "unavailable"
    assert repeated["reason"].startswith("candidate_namespace_not_fresh:")


def test_archive_rebuild_reports_missing_index_without_mutation(rebuild_store):
    service = KnowledgeGraphResearchService(rebuild_store)

    result = service.rebuild_semantic_index_from_archives(candidate_namespace="candidate-no-index")

    assert result["status"] == "unavailable"
    assert result["reason"] == "semantic_index_rebuild_not_configured"


def test_archive_rebuild_candidate_rejects_manifest_tamper_and_config_drift(rebuild_store):
    _append_document(rebuild_store, doc_id="doc-sealed", content=b"sealed index input")
    embedder = _DeterministicEmbedder()
    active = PersistentVectorIndex(rebuild_store, namespace="existing", embedder=embedder)
    service = KnowledgeGraphResearchService(rebuild_store, evidence_index=active)
    result = service.rebuild_semantic_index_from_archives(candidate_namespace="candidate-sealed")
    assert result["status"] == "complete"

    drifted = PersistentVectorIndex(
        rebuild_store, namespace="candidate-sealed", embedder=embedder, chunk_chars=1400,
    )
    drift_result = drifted.search("sealed", anchor_at=(datetime.now(timezone.utc) + timedelta(seconds=5)).isoformat())
    assert drift_result["status"] == "unavailable"
    assert drift_result["reason"] == "archive_rebuild_marker_identity_mismatch"

    candidate = PersistentVectorIndex(rebuild_store, namespace="candidate-sealed", embedder=embedder)
    manifest_path = candidate.root / "archive_rebuild_manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["status"] = "partial"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    tampered = candidate.search(
        "sealed", anchor_at=(datetime.now(timezone.utc) + timedelta(seconds=5)).isoformat(),
    )
    assert tampered["status"] == "unavailable"
    assert tampered["reason"] == "archive_rebuild_manifest_hash_mismatch"
