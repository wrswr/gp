"""Pending regression coverage for shortened paths and legacy config identity."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from research.knowledge_graph.contracts import canonical_json, sha256_json
from research.knowledge_graph.store import ImmutableConflict, KnowledgeGraphStore, StorageBoundaryError
from research.knowledge_graph.vector_index import PersistentVectorIndex, VectorIndexError


class _PathEmbedder:
    model_version = "vector-path-test-v1"
    model_sha256 = "d" * 64
    dimension = 2

    def embed(self, texts):
        return [[1.0, 0.0] for _ in texts]


@pytest.fixture
def path_store():
    isolated_root = Path(__file__).resolve().parents[1] / "lab_tmp" / "knowledge_graph"
    isolated_root.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=isolated_root, prefix="vector-path-test-") as run_root:
        yield KnowledgeGraphStore(run_root)


def _point(index: PersistentVectorIndex, *, text: str = "legacy vector point") -> dict:
    indexed_at = datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")
    document = {"doc_id": "doc-path-test", "revision": 1}
    text_sha256 = hashlib.sha256(text.encode("utf-8")).hexdigest()
    basis = {
        "doc_id": document["doc_id"],
        "revision": document["revision"],
        "chunk_index": 0,
        "text_sha256": text_sha256,
        "model_version": index.embedder.model_version,
        "model_sha256": index.embedder.model_sha256,
        "namespace": index.namespace,
    }
    point_basis_id = sha256_json(basis)
    payload = {
        "schema_version": 1,
        "point_id": sha256_json({"point_basis_id": point_basis_id, "indexed_at": indexed_at}),
        "point_basis_id": point_basis_id,
        "indexed_at": indexed_at,
        "chunk_index": 0,
        "namespace": index.namespace,
        "embedding_model_version": index.embedder.model_version,
        "embedding_model_sha256": index.embedder.model_sha256,
        "embedding_dimension": index.embedder.dimension,
        "vector": [1.0, 0.0],
        "source_document": document,
        "source_payload_sha256": sha256_json(document),
        "text": text,
        "text_sha256": text_sha256,
        "char_start": 0,
        "char_end": len(text),
        "entity_ids": [],
    }
    return {**payload, "point_sha256": sha256_json(payload)}


def _write_legacy_controls(index: PersistentVectorIndex, legacy_root: Path, points: list[dict]) -> None:
    build_id = sha256_json({"namespace": index.namespace, "legacy_test": True})
    marker_body = {
        "schema_version": 1,
        "build_id": build_id,
        "namespace": index.namespace,
        "index_version": index.version,
        "index_config_sha256": index.index_config_sha256,
        "candidate_only": True,
    }
    manifest_body = {
        "schema_version": 1,
        "build_id": build_id,
        "namespace": index.namespace,
        "index_version": index.version,
        "index_config_sha256": index.index_config_sha256,
        "candidate_only": True,
        "status": "complete",
        "point_corpus_sha256": sha256_json(sorted(
            (point["point_id"], point["point_sha256"]) for point in points
        )),
    }
    (legacy_root / "archive_rebuild_candidate.json").write_text(
        canonical_json({**marker_body, "manifest_sha256": sha256_json(marker_body)}), encoding="utf-8",
    )
    (legacy_root / "archive_rebuild_manifest.json").write_text(
        canonical_json({**manifest_body, "manifest_sha256": sha256_json(manifest_body)}), encoding="utf-8",
    )


def test_new_point_path_is_shorter_than_legacy_layout(path_store):
    index = PersistentVectorIndex(path_store, namespace="n" * 64, embedder=_PathEmbedder())
    point_id = "a" * 64

    short_path = index._point_path(point_id)
    legacy_path = index._legacy_root / "points" / f"{point_id}.json"

    assert str(short_path).startswith(str(path_store.root))
    assert len(str(short_path)) < len(str(legacy_path))


def test_legacy_points_read_when_manifest_matches_complete_config(path_store):
    index = PersistentVectorIndex(path_store, namespace="legacy-read", embedder=_PathEmbedder())
    # Keep this fixture itself below Windows' legacy path ceiling while
    # exercising the same read-only second-root path used by real old indexes.
    index._legacy_root = path_store.root / "legacy"
    payload = _point(index)
    legacy_points = index._legacy_root / "points"
    legacy_points.mkdir(parents=True)
    (legacy_points / f"{payload['point_id']}.json").write_text(canonical_json(payload), encoding="utf-8")
    _write_legacy_controls(index, index._legacy_root, [payload])

    points, rejected = index._points()

    assert [row["point_id"] for row in points] == [payload["point_id"]]
    assert not rejected


def test_legacy_points_reject_manifest_with_different_config(path_store):
    writer = PersistentVectorIndex(
        path_store, namespace="legacy-config-mismatch", embedder=_PathEmbedder(), chunk_chars=1200,
    )
    writer._legacy_root = path_store.root / "legacy-config-mismatch"
    payload = _point(writer)
    legacy_points = writer._legacy_root / "points"
    legacy_points.mkdir(parents=True)
    (legacy_points / f"{payload['point_id']}.json").write_text(canonical_json(payload), encoding="utf-8")
    _write_legacy_controls(writer, writer._legacy_root, [payload])

    reader = PersistentVectorIndex(
        path_store, namespace="legacy-config-mismatch", embedder=_PathEmbedder(), chunk_chars=1400,
    )
    reader._legacy_root = writer._legacy_root
    points, rejected = reader._points()

    assert not points
    assert rejected["legacy_point_config_unknown_or_mismatch"] == 1


def test_legacy_points_reject_missing_config_identity(path_store):
    index = PersistentVectorIndex(path_store, namespace="legacy-config-unknown", embedder=_PathEmbedder())
    index._legacy_root = path_store.root / "legacy-config-unknown"
    payload = _point(index)
    legacy_points = index._legacy_root / "points"
    legacy_points.mkdir(parents=True)
    (legacy_points / f"{payload['point_id']}.json").write_text(canonical_json(payload), encoding="utf-8")

    points, rejected = index._points()

    assert not points
    assert rejected["legacy_point_config_unknown_or_mismatch"] == 1


def test_short_key_collision_fails_closed_on_full_identity(path_store, monkeypatch):
    monkeypatch.setattr(PersistentVectorIndex, "_short_storage_key", staticmethod(lambda _: "f" * 24))
    first = PersistentVectorIndex(path_store, namespace="collision-a", embedder=_PathEmbedder())
    second = PersistentVectorIndex(path_store, namespace="collision-b", embedder=_PathEmbedder())
    first._ensure_index_identity(create=True)

    with pytest.raises(VectorIndexError, match="vector_index_identity_mismatch"):
        second._ensure_index_identity(create=True)


def test_identity_manifest_tampering_is_rejected(path_store):
    index = PersistentVectorIndex(path_store, namespace="identity-tamper", embedder=_PathEmbedder())
    index._ensure_index_identity(create=True)
    manifest_path = index._identity_manifest_path()
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    payload["identity"]["namespace"] = "changed"
    manifest_path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(VectorIndexError, match="vector_index_identity_mismatch"):
        index._ensure_index_identity(create=False)


def test_point_hash_tampering_is_rejected(path_store):
    index = PersistentVectorIndex(path_store, namespace="point-tamper", embedder=_PathEmbedder())
    index._ensure_index_identity(create=True)
    payload = _point(index)
    point_path = index._point_path(payload["point_id"])
    point_path.parent.mkdir(parents=True)
    point_path.write_text(canonical_json(payload), encoding="utf-8")
    payload["text"] = "modified after write"
    point_path.write_text(json.dumps(payload), encoding="utf-8")

    points, rejected = index._points()

    assert not points
    assert rejected["point_hash_or_identity_mismatch"] == 1


def test_point_writes_remain_immutable(path_store):
    index = PersistentVectorIndex(path_store, namespace="immutable-write", embedder=_PathEmbedder())
    index._legacy_root = path_store.root / "legacy-write"
    payload = _point(index)

    first = index._write_point(payload)
    repeated = index._write_point(payload)
    changed = {**payload, "text": "different bytes with same point id"}

    assert first["status"] == "appended"
    assert repeated["status"] == "already_present"
    assert index._point_path(payload["point_id"]).is_file()
    assert not (index._legacy_root / "points").exists()
    with pytest.raises(ImmutableConflict, match="vector_point_id_conflict"):
        index._write_point(changed)


def test_legacy_rebuild_controls_remain_discoverable(path_store):
    index = PersistentVectorIndex(path_store, namespace="legacy-control", embedder=_PathEmbedder())
    legacy_root = path_store.root / "legacy-control"
    index._legacy_root = legacy_root
    legacy_root.mkdir()
    _write_legacy_controls(index, legacy_root, [])

    found, find_error = index._find_rebuild_marker()
    marker, manifest, read_error = index._read_rebuild_control(root=legacy_root)

    assert find_error is None
    assert found == legacy_root / "archive_rebuild_candidate.json"
    assert read_error is None
    assert marker["build_id"] == manifest["build_id"]


def test_index_identity_rejects_store_root_escape(path_store):
    index = PersistentVectorIndex(path_store, namespace="escape-test", embedder=_PathEmbedder())
    index.root = path_store.root.parent / "outside-vector-index"

    with pytest.raises(StorageBoundaryError, match="vector_index_path_outside_store_root"):
        index._ensure_index_identity(create=True)
