"""Append-only, point-in-time filtered vector index for isolated RAG research.

Embeddings are supplied by a versioned provider; this module deliberately does
not download a model or assume a particular vector-database dependency. The
initial single-stock prototype uses an exact scan over immutable vector point
files. A production-scale backend can implement the same interface without
changing the evidence/PIT policy.
"""
from __future__ import annotations

from collections import Counter, OrderedDict
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
from typing import Any, Protocol, Sequence

from .contracts import ContractError, _parse_time, canonical_json, document_eligibility, sha256_json, validate_record
from .pdf_extraction import MAX_PDF_BYTES, PDF_PAGE_CITATION_FIELDS, locate_pdf_span, parse_pdf_document, verify_pdf_page_span
from .permissions import resolve_source_permission
from .store import ImmutableConflict, KnowledgeGraphStore, StorageBoundaryError


class EmbeddingProvider(Protocol):
    model_version: str
    model_sha256: str
    dimension: int

    def embed(self, texts: Sequence[str]) -> Sequence[Sequence[float]]: ...


class VectorIndexError(RuntimeError):
    pass


def _valid_raw_archive_reference(raw_ref: Any, content_sha256: Any) -> bool:
    """Accept the current flat archive reference and exact legacy layout."""
    def lower_hex(value: Any, length: int) -> bool:
        return (isinstance(value, str) and len(value) == length
                and all(char in "0123456789abcdef" for char in value))

    if not lower_hex(content_sha256, 64) or not isinstance(raw_ref, str):
        return False
    if "\\" in raw_ref or ":" in raw_ref or "\x00" in raw_ref:
        return False
    parts = raw_ref.split("/")
    if any(part in {"", ".", ".."} for part in parts) or not parts or parts[0] != "raw":
        return False
    relative = PurePosixPath(raw_ref)
    if relative.is_absolute():
        return False
    if len(parts) == 2:
        return parts[1] == content_sha256
    if len(parts) != 3 or not lower_hex(parts[1], 20):
        return False
    digest, separator, suffix = parts[2].partition(".")
    return (separator == "." and digest == content_sha256 and 0 < len(suffix) <= 16
            and all(char.isascii() and (char.isalnum() or char in "_-") for char in suffix))


class FastEmbedLocalProvider:
    """Pinned CPU embedding adapter for the locally prepared Chinese model.

    Construction is deliberately offline-only. The model identity and every
    artifact hash are pinned in source; the receipt is checked as provenance,
    not trusted as the source of expected hashes. The model is current-time
    research infrastructure and must never be represented as a historical PIT
    embedding model.
    """

    MODEL_NAME = "BAAI/bge-small-zh-v1.5"
    MODEL_REPOSITORY = "Qdrant/bge-small-zh-v1.5"
    MODEL_REVISION = "46fbe35fd4374a00fee7de77dfddaeb6dd6a2c59"
    MODEL_LICENSE = "MIT (upstream model page)"
    MODEL_DIMENSION = 512
    MODEL_RELATIVE_DIRECTORY = Path(
        "models/fastembed/"
        "BAAI-bge-small-zh-v1.5-46fbe35"
    )
    MODEL_FILES = {
        "config.json": (739, "9088751d39abbf86ec3d19ffca92ad62ad19075f7e59712e6c71217fa125d1d3"),
        "model_optimized.onnx": (94781076, "1294ea4b6331115a353d81f96b85e8c8d7fdcc284453d5b2fab5b016230aad38"),
        "special_tokens_map.json": (125, "b6d346be366a7d1d48332dbc9fdf3bf8960b5d879522b7799ddba59e76237ee3"),
        "tokenizer.json": (439125, "48cea5d44424912a6fd1ea647bf4fe50b55ab8b1e5879c3275f80e339e8fae26"),
        "tokenizer_config.json": (367, "e6f3b96db926a37d4039995fbf5ad17de158dfb8f6343d607e4dbaad18d75f5a"),
    }

    @staticmethod
    def _reject_symlink_components(path: Path) -> None:
        cursor = Path(path.anchor)
        for part in path.parts[1:]:
            cursor = cursor / part
            if cursor.is_symlink():
                raise VectorIndexError("embedding_model_symlink_component_rejected")

    @classmethod
    def _validate_prepared_model(cls, working_root: Path) -> tuple[Path, str]:
        root = working_root.resolve(strict=True)
        model_dir = root / cls.MODEL_RELATIVE_DIRECTORY
        cls._reject_symlink_components(model_dir)
        try:
            resolved_model_dir = model_dir.resolve(strict=True)
            resolved_model_dir.relative_to(root)
        except (OSError, ValueError) as exc:
            raise VectorIndexError("prepared_embedding_model_missing_or_outside_isolated_root") from exc
        if not resolved_model_dir.is_dir():
            raise VectorIndexError("prepared_embedding_model_directory_required")

        expected_names = set(cls.MODEL_FILES) | {"download_receipt.json"}
        try:
            actual_names = {item.name for item in resolved_model_dir.iterdir()}
        except OSError as exc:
            raise VectorIndexError("prepared_embedding_model_directory_unreadable") from exc
        if actual_names != expected_names:
            raise VectorIndexError("prepared_embedding_model_file_set_mismatch")

        receipt_path = resolved_model_dir / "download_receipt.json"
        cls._reject_symlink_components(receipt_path)
        try:
            receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise VectorIndexError("prepared_embedding_model_receipt_unreadable") from exc
        expected_identity = {
            "schema": "fastembed-model-receipt-v1",
            "model": cls.MODEL_NAME,
            "repository": cls.MODEL_REPOSITORY,
            "revision": cls.MODEL_REVISION,
            "license": cls.MODEL_LICENSE,
        }
        if not isinstance(receipt, dict) or any(receipt.get(key) != value for key, value in expected_identity.items()):
            raise VectorIndexError("prepared_embedding_model_receipt_identity_mismatch")
        receipt_files = receipt.get("files")
        if not isinstance(receipt_files, list):
            raise VectorIndexError("prepared_embedding_model_receipt_files_invalid")
        receipt_by_name: dict[str, dict[str, Any]] = {}
        for row in receipt_files:
            if not isinstance(row, dict) or not isinstance(row.get("file"), str) or row["file"] in receipt_by_name:
                raise VectorIndexError("prepared_embedding_model_receipt_file_row_invalid")
            receipt_by_name[row["file"]] = row
        if set(receipt_by_name) != set(cls.MODEL_FILES):
            raise VectorIndexError("prepared_embedding_model_receipt_file_set_mismatch")

        verified_files = []
        for name, (expected_size, expected_sha256) in sorted(cls.MODEL_FILES.items()):
            path = resolved_model_dir / name
            cls._reject_symlink_components(path)
            if not path.is_file():
                raise VectorIndexError("prepared_embedding_model_file_missing")
            row = receipt_by_name[name]
            if row.get("revision") != cls.MODEL_REVISION or row.get("bytes") != expected_size or row.get("sha256") != expected_sha256:
                raise VectorIndexError("prepared_embedding_model_receipt_file_pin_mismatch")
            try:
                actual_size = path.stat().st_size
                digest = hashlib.sha256(path.read_bytes()).hexdigest()
            except OSError as exc:
                raise VectorIndexError("prepared_embedding_model_file_unreadable") from exc
            if actual_size != expected_size or digest != expected_sha256:
                raise VectorIndexError("prepared_embedding_model_file_hash_mismatch")
            verified_files.append({"file": name, "bytes": actual_size, "sha256": digest})

        model_digest = sha256_json({
            **expected_identity,
            "dimension": cls.MODEL_DIMENSION,
            "files": verified_files,
        })
        return resolved_model_dir, model_digest

    def __init__(self, *, threads: int = 1):
        if isinstance(threads, bool) or not isinstance(threads, int) or threads < 1 or threads > 8:
            raise VectorIndexError("embedding_thread_count_out_of_range")
        self.working_root = Path(os.environ.get("LUMO_RESEARCH_ASSET_ROOT", str(Path(__file__).resolve().parents[2] / "runtime")))
        self.model_path, self.model_sha256 = self._validate_prepared_model(self.working_root)
        self.model_version = f"fastembed:{self.MODEL_NAME}@{self.MODEL_REVISION}"
        self.dimension = self.MODEL_DIMENSION
        try:
            from fastembed import TextEmbedding
        except ImportError as exc:
            raise VectorIndexError("fastembed_dependency_missing") from exc
        try:
            self._model = TextEmbedding(
                model_name=self.MODEL_NAME,
                specific_model_path=str(self.model_path),
                local_files_only=True,
                providers=["CPUExecutionProvider"],
                threads=threads,
                lazy_load=True,
            )
        except Exception as exc:
            raise VectorIndexError(f"offline_embedding_model_initialization_failed:{type(exc).__name__}") from exc

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        if not isinstance(texts, (list, tuple)) or any(not isinstance(text, str) or not text.strip() for text in texts):
            raise VectorIndexError("embedding_texts_must_be_nonempty_string_array")
        if not texts:
            return []
        try:
            result = []
            for raw in self._model.embed(list(texts)):
                row = raw.tolist() if callable(getattr(raw, "tolist", None)) else raw
                if not isinstance(row, (list, tuple)) or len(row) != self.dimension:
                    raise VectorIndexError("embedding_dimension_mismatch")
                vector = [float(value) for value in row]
                if not all(math.isfinite(value) for value in vector) or not any(vector):
                    raise VectorIndexError("embedding_vector_invalid")
                result.append(vector)
            if len(result) != len(texts):
                raise VectorIndexError("embedding_row_count_mismatch")
            return result
        except VectorIndexError:
            raise
        except Exception as exc:
            raise VectorIndexError(f"offline_embedding_inference_failed:{type(exc).__name__}") from exc


class PersistentVectorIndex:
    """Persistent RAG vector index with immutable points and exact cosine search.

    The index is namespaced under the isolated graph store and a model hash.
    Replacing a model therefore creates a different directory/version. Search
    always reapplies source permission and historical availability locally,
    even if a future accelerated backend offers server-side filters.
    """

    def __init__(
        self,
        store: KnowledgeGraphStore,
        *,
        namespace: str,
        embedder: EmbeddingProvider,
        chunk_chars: int = 1200,
        overlap_chars: int = 120,
    ):
        if not isinstance(store, KnowledgeGraphStore):
            raise StorageBoundaryError("isolated_knowledge_graph_store_required")
        if not isinstance(namespace, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", namespace):
            raise VectorIndexError("invalid_vector_namespace")
        if not callable(getattr(embedder, "embed", None)):
            raise VectorIndexError("embedding_provider_required")
        if not isinstance(getattr(embedder, "model_version", None), str) or not embedder.model_version:
            raise VectorIndexError("embedding_model_version_required")
        if not isinstance(getattr(embedder, "model_sha256", None), str) or not re.fullmatch(r"[0-9a-f]{64}", embedder.model_sha256):
            raise VectorIndexError("embedding_model_hash_required")
        if isinstance(getattr(embedder, "dimension", None), bool) or not isinstance(embedder.dimension, int) or embedder.dimension < 1:
            raise VectorIndexError("embedding_dimension_required")
        if isinstance(chunk_chars, bool) or not isinstance(chunk_chars, int) or chunk_chars < 100:
            raise VectorIndexError("invalid_chunk_size")
        if isinstance(overlap_chars, bool) or not isinstance(overlap_chars, int) or overlap_chars < 0 or overlap_chars >= chunk_chars:
            raise VectorIndexError("invalid_chunk_overlap")
        model_key = sha256_json({"version": embedder.model_version, "model_sha256": embedder.model_sha256, "dimension": embedder.dimension})
        self.store = store
        self.namespace = namespace
        self.embedder = embedder
        self.chunk_chars = chunk_chars
        self.overlap_chars = overlap_chars
        self.index_config = {
            "schema_version": 1,
            "chunker": "paragraph-aware-char-window-v1",
            "chunk_chars": chunk_chars,
            "overlap_chars": overlap_chars,
            "embedding_model_version": embedder.model_version,
            "embedding_model_sha256": embedder.model_sha256,
            "embedding_dimension": embedder.dimension,
        }
        self.index_config_sha256 = sha256_json(self.index_config)
        self._rebuild_in_progress = False
        self.version = "rag-vector-v1:" + model_key
        self._model_key = model_key
        self._index_identity = {
            "schema_version": 1,
            "namespace": namespace,
            "model_key": model_key,
            "model_version": embedder.model_version,
            "model_sha256": embedder.model_sha256,
            "dimension": embedder.dimension,
            "index_config": self.index_config,
            "index_config_sha256": self.index_config_sha256,
            "index_version": self.version,
        }
        self._index_identity_sha256 = sha256_json(self._index_identity)
        self._storage_key = self._short_storage_key(sha256_json({
            "namespace": namespace,
            "model_key": model_key,
        }))
        self.root = store.root / "vi1" / self._storage_key
        # Read the pre-shortening layout for existing indexes. New writes only
        # go to ``root`` so no long legacy path is recreated.
        self._legacy_root = store.root / "vector_indexes" / namespace / model_key
        self._assert_store_containment(self.root)
        self._assert_legacy_containment(self._legacy_root)

    @staticmethod
    def _short_storage_key(identity_sha256: str) -> str:
        if not re.fullmatch(r"[0-9a-f]{64}", identity_sha256):
            raise VectorIndexError("vector_index_identity_hash_invalid")
        # 96 bits keeps the path compact; the full identity manifest below is
        # authoritative and turns any prefix collision into a hard failure.
        return identity_sha256[:24]

    def _assert_store_containment(self, path: Path) -> None:
        self.store._reject_symlink_components(path)
        try:
            path.resolve(strict=False).relative_to(self.store.root.resolve(strict=False))
        except (OSError, ValueError) as exc:
            raise StorageBoundaryError("vector_index_path_outside_store_root") from exc

    def _assert_legacy_containment(self, path: Path) -> None:
        # Legacy paths can exceed the current OS path limit. Their components
        # are generated from a validated namespace and a hex model key, so a
        # lexical boundary check plus the same symlink rejection is sufficient.
        self.store._reject_symlink_components(path)
        try:
            path.relative_to(self.store.root)
        except ValueError as exc:
            raise StorageBoundaryError("vector_index_path_outside_store_root") from exc

    def _identity_manifest_path(self) -> Path:
        return self.root / "identity.json"

    def _ensure_index_identity(self, *, create: bool) -> bool:
        """Bind the shortened storage path to its complete immutable identity."""
        self._assert_store_containment(self.root)
        identity_path = self._identity_manifest_path()
        self.store._reject_symlink_components(identity_path)
        if not self.root.exists():
            if not create:
                return False
            self.root.mkdir(parents=True, exist_ok=True)
        if identity_path.exists():
            try:
                payload = json.loads(identity_path.read_text(encoding="utf-8"))
            except (OSError, UnicodeError, json.JSONDecodeError) as exc:
                raise VectorIndexError("vector_index_identity_manifest_unreadable") from exc
            if (not isinstance(payload, dict)
                    or payload.get("identity") != self._index_identity
                    or payload.get("identity_sha256") != self._index_identity_sha256
                    or sha256_json(payload.get("identity")) != payload.get("identity_sha256")):
                raise VectorIndexError("vector_index_identity_mismatch")
            return True

        try:
            children = list(self.root.iterdir())
        except OSError as exc:
            raise VectorIndexError("vector_index_identity_directory_unreadable") from exc
        if children:
            raise VectorIndexError("vector_index_identity_manifest_missing")
        if not create:
            raise VectorIndexError("vector_index_identity_manifest_missing")

        payload = {
            "identity": self._index_identity,
            "identity_sha256": self._index_identity_sha256,
        }
        try:
            with identity_path.open("x", encoding="utf-8", newline="\n") as handle:
                handle.write(canonical_json(payload))
                handle.flush()
                os.fsync(handle.fileno())
        except FileExistsError:
            return self._ensure_index_identity(create=False)
        except OSError as exc:
            raise VectorIndexError("vector_index_identity_persist_failed") from exc
        return True

    def _index_roots(self) -> tuple[Path, Path]:
        return self.root, self._legacy_root

    @staticmethod
    def _vector(raw: Any, dimension: int) -> list[float]:
        if not isinstance(raw, (list, tuple)) or len(raw) != dimension:
            raise VectorIndexError("embedding_dimension_mismatch")
        vector = []
        for item in raw:
            if isinstance(item, bool) or not isinstance(item, (int, float)) or not math.isfinite(float(item)):
                raise VectorIndexError("embedding_contains_nonfinite_value")
            vector.append(float(item))
        if not any(vector):
            raise VectorIndexError("zero_embedding_vector")
        return vector

    def _chunk(self, text: str) -> list[tuple[int, int, str]]:
        chunks = []
        source_offset = len(text) - len(text.lstrip())
        start = 0
        text = text.strip()
        while start < len(text):
            end = min(len(text), start + self.chunk_chars)
            if end < len(text):
                boundary = max(text.rfind("\n", start + self.chunk_chars // 2, end), text.rfind("。", start + self.chunk_chars // 2, end), text.rfind("；", start + self.chunk_chars // 2, end))
                if boundary > start:
                    end = boundary + 1
            piece = text[start:end].strip()
            if piece:
                # Offsets are later verified against the untrimmed archived
                # source, so preserve the leading-trim displacement here.
                chunks.append((source_offset + start, source_offset + end, piece))
            if end >= len(text):
                break
            start = max(start + 1, end - self.overlap_chars)
        return chunks

    def _point_path(self, point_id: str) -> Path:
        if not re.fullmatch(r"[0-9a-f]{64}", point_id):
            raise VectorIndexError("invalid_vector_point_id")
        target = self.root / "points" / f"{point_id}.json"
        self._assert_store_containment(target)
        return target

    def _write_point(self, payload: dict[str, Any]) -> dict[str, Any]:
        self._ensure_index_identity(create=True)
        point_id = payload["point_id"]
        target = self._point_path(point_id)
        self.store._reject_symlink_components(target)
        target.parent.mkdir(parents=True, exist_ok=True)
        body = {key: value for key, value in payload.items() if key != "point_sha256"}
        payload = {**body, "point_sha256": sha256_json(body)}
        serialized = canonical_json(payload)
        try:
            with target.open("x", encoding="utf-8", newline="\n") as handle:
                handle.write(serialized)
                handle.flush()
                os.fsync(handle.fileno())
        except FileExistsError:
            try:
                existing = json.loads(target.read_text(encoding="utf-8"))
            except (OSError, UnicodeError, json.JSONDecodeError) as exc:
                raise VectorIndexError("existing_vector_point_unreadable") from exc
            if existing != payload:
                raise ImmutableConflict("vector_point_id_conflict")
            return {"status": "already_present", "point_id": point_id, "point_sha256": payload["point_sha256"]}
        return {"status": "appended", "point_id": point_id, "point_sha256": payload["point_sha256"]}

    def _rebuild_marker_path(self, root: Path | None = None) -> Path:
        return (root or self.root) / "archive_rebuild_candidate.json"

    def _rebuild_manifest_path(self, root: Path | None = None) -> Path:
        return (root or self.root) / "archive_rebuild_manifest.json"

    def _find_rebuild_marker(self) -> tuple[Path | None, str | None]:
        found: list[Path] = []
        try:
            for root in self._index_roots():
                if root == self.root:
                    self._assert_store_containment(root)
                else:
                    self._assert_legacy_containment(root)
                marker_path = self._rebuild_marker_path(root)
                self.store._reject_symlink_components(marker_path)
                if marker_path.exists():
                    found.append(marker_path)
        except (OSError, ValueError, StorageBoundaryError):
            return None, "archive_rebuild_control_unavailable"
        if len(found) > 1:
            return None, "archive_rebuild_control_ambiguous"
        return (found[0] if found else None), None

    def _read_rebuild_control(self, root: Path | None = None) -> tuple[dict[str, Any] | None, dict[str, Any] | None, str | None]:
        """Read and authenticate immutable rebuild controls, if this is a candidate index."""
        if root is None:
            marker_path, marker_error = self._find_rebuild_marker()
            if marker_error:
                return None, None, marker_error
            if marker_path is None:
                return None, None, None
            root = marker_path.parent
        if root == self.root:
            self._assert_store_containment(root)
        else:
            self._assert_legacy_containment(root)
        if root == self.root:
            try:
                self._ensure_index_identity(create=False)
            except (OSError, StorageBoundaryError, VectorIndexError):
                return None, None, "archive_rebuild_marker_identity_mismatch"
        marker_path = self._rebuild_marker_path(root)
        manifest_path = self._rebuild_manifest_path(root)
        try:
            self.store._reject_symlink_components(marker_path)
            self.store._reject_symlink_components(manifest_path)
            if not marker_path.exists():
                return None, None, None
            marker = json.loads(marker_path.read_text(encoding="utf-8"))
            if not isinstance(marker, dict):
                return None, None, "archive_rebuild_marker_invalid"
            marker_digest = marker.pop("manifest_sha256")
            if sha256_json(marker) != marker_digest:
                return None, None, "archive_rebuild_marker_hash_mismatch"
            if (marker.get("schema_version") != 1
                    or marker.get("namespace") != self.namespace
                    or marker.get("index_config_sha256") != self.index_config_sha256
                    or marker.get("index_version") != self.version
                    or marker.get("candidate_only") is not True):
                return None, None, "archive_rebuild_marker_identity_mismatch"
            marker["manifest_sha256"] = marker_digest
            if not manifest_path.exists():
                return marker, None, "archive_rebuild_manifest_missing"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            if not isinstance(manifest, dict):
                return marker, None, "archive_rebuild_manifest_invalid"
            manifest_digest = manifest.pop("manifest_sha256")
            if sha256_json(manifest) != manifest_digest:
                return marker, None, "archive_rebuild_manifest_hash_mismatch"
            if (manifest.get("schema_version") != 1
                    or manifest.get("build_id") != marker.get("build_id")
                    or manifest.get("namespace") != self.namespace
                    or manifest.get("index_config_sha256") != self.index_config_sha256
                    or manifest.get("index_version") != self.version
                    or manifest.get("candidate_only") is not True):
                return marker, None, "archive_rebuild_manifest_identity_mismatch"
            manifest["manifest_sha256"] = manifest_digest
            return marker, manifest, None
        except (OSError, UnicodeError, json.JSONDecodeError, KeyError, AttributeError, TypeError, ValueError, StorageBoundaryError):
            return None, None, "archive_rebuild_control_unreadable"

    @staticmethod
    def _write_immutable_json(path: Path, body: dict[str, Any]) -> str:
        payload = {**body, "manifest_sha256": sha256_json(body)}
        serialized = canonical_json(payload)
        with path.open("x", encoding="utf-8", newline="\n") as handle:
            handle.write(serialized)
            handle.flush()
            os.fsync(handle.fileno())
        return payload["manifest_sha256"]

    def _read_archived_document(self, document: dict[str, Any]) -> tuple[bytes | None, str | None]:
        """Read one raw archive without permitting path escape or unverified content."""
        raw_ref = document.get("raw_ref") if isinstance(document, dict) else None
        if not _valid_raw_archive_reference(raw_ref, document.get("content_sha256")):
            if (not isinstance(raw_ref, str)
                    or any(char in raw_ref for char in ("\\", ":", "\x00"))):
                return None, "raw_archive_reference_invalid"
            return None, "raw_archive_path_invalid"
        relative = PurePosixPath(raw_ref)
        target = self.store.root.joinpath(*relative.parts)
        try:
            self.store._reject_symlink_components(target)
            resolved = target.resolve(strict=True)
            resolved.relative_to(self.store.root.resolve(strict=True))
            if not resolved.is_file():
                return None, "raw_archive_not_regular_file"
            content = resolved.read_bytes()
        except (OSError, ValueError, StorageBoundaryError):
            return None, "raw_archive_unavailable_or_outside_root"
        if hashlib.sha256(content).hexdigest() != document.get("content_sha256"):
            return None, "raw_archive_hash_mismatch"
        return content, None

    def rebuild_from_archives(self, *, candidate_namespace: str) -> dict[str, Any]:
        """Build a sealed candidate index from latest verified source-document archives.

        The new namespace is never activated or written over an existing index.
        Current source permissions are rechecked by ``index_document``. Rebuilt
        points receive their actual build-time index clock, so this operation
        cannot invent historical index availability for earlier PIT queries.
        """
        try:
            candidate = PersistentVectorIndex(
                self.store, namespace=candidate_namespace, embedder=self.embedder,
                chunk_chars=self.chunk_chars, overlap_chars=self.overlap_chars,
            )
        except (StorageBoundaryError, VectorIndexError, TypeError, ValueError) as exc:
            return {"status": "unavailable", "reason": f"candidate_index_invalid:{type(exc).__name__}", "counts": {}}
        if candidate.namespace == self.namespace:
            return {"status": "unavailable", "reason": "candidate_namespace_must_be_distinct", "counts": {}}
        if candidate._legacy_root.exists():
            return {"status": "unavailable", "reason": "candidate_legacy_namespace_already_exists", "counts": {}}
        try:
            candidate._assert_store_containment(candidate.root)
            candidate.root.mkdir(parents=True, exist_ok=False)
            candidate._ensure_index_identity(create=True)
            started_at = datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")
            build_id = sha256_json({
                "namespace": candidate.namespace,
                "started_at": started_at,
                "index_config_sha256": candidate.index_config_sha256,
            })
            marker_body = {
                "schema_version": 1,
                "build_id": build_id,
                "namespace": candidate.namespace,
                "index_version": candidate.version,
                "index_config_sha256": candidate.index_config_sha256,
                "started_at": started_at,
                "candidate_only": True,
            }
            marker_path = candidate._rebuild_marker_path()
            candidate.store._reject_symlink_components(marker_path)
            self._write_immutable_json(marker_path, marker_body)
            candidate._rebuild_in_progress = True
        except (OSError, ValueError, StorageBoundaryError, VectorIndexError) as exc:
            return {"status": "unavailable", "reason": f"candidate_namespace_not_fresh:{type(exc).__name__}", "counts": {}}

        counts: Counter[str] = Counter()
        errors: Counter[str] = Counter()
        failures: list[dict[str, Any]] = []
        slots: dict[str, dict[str, Any]] = {}
        ledger_fingerprints: list[dict[str, Any]] = []
        inventory: list[dict[str, Any]] = []
        try:
            for row in self.store.iter_records("source_document"):
                counts["source_ledger_rows_seen"] += 1
                record_id = row.get("record_id") if isinstance(row, dict) else None
                revision = row.get("revision") if isinstance(row, dict) else None
                ledger_ok, ledger_reason = self.store.record_ledger_integrity(row)
                ledger_fingerprints.append({
                    "record_id": record_id if isinstance(record_id, str) else None,
                    "revision": revision if isinstance(revision, int) and not isinstance(revision, bool) else None,
                    "created_at": row.get("created_at") if isinstance(row, dict) else None,
                    "payload_sha256": row.get("payload_sha256") if isinstance(row, dict) else None,
                    "integrity": "valid" if ledger_ok else ledger_reason,
                })
                if not ledger_ok:
                    counts["source_ledger_rows_invalid"] += 1
                    errors[ledger_reason] += 1
                if not isinstance(record_id, str) or not record_id:
                    counts["source_rows_without_stable_id"] += 1
                    errors["source_row_record_id_missing"] += 1
                    continue
                if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
                    counts["source_rows_without_valid_revision"] += 1
                    errors["source_row_revision_invalid"] += 1
                    current = slots.get(record_id)
                    if current is None:
                        slots[record_id] = {"revision": -1, "row": None, "valid": False, "ambiguous": True}
                    else:
                        current["ambiguous"] = True
                    continue
                current = slots.get(record_id)
                if current is None or revision > current["revision"]:
                    if current is not None:
                        counts["source_revisions_superseded"] += 1
                    slots[record_id] = {"revision": revision, "row": row, "valid": ledger_ok, "ambiguous": False}
                elif revision < current["revision"]:
                    counts["source_revisions_superseded"] += 1
                else:
                    current["ambiguous"] = True
                    current["valid"] = False
                    errors["source_document_revision_tie"] += 1
            counts["unique_source_document_ids"] = len(slots)
            counts["latest_document_slots"] = len(slots)
        except Exception as exc:
            errors[f"source_ledger_scan_failed:{type(exc).__name__}"] += 1

        candidate._rebuild_in_progress = True
        for doc_id in sorted(slots):
            slot = slots[doc_id]
            counts["latest_documents_considered"] += 1
            if slot.get("ambiguous") or not slot.get("valid") or not isinstance(slot.get("row"), dict):
                counts["documents_unavailable"] += 1
                reason = "latest_source_document_revision_unverifiable"
                errors[reason] += 1
                failures.append({"doc_id": doc_id, "revision": slot.get("revision"), "reason": reason})
                continue
            row = slot["row"]
            document = row.get("payload")
            try:
                document = validate_record("source_document", document)
            except (ContractError, TypeError) as exc:
                counts["documents_unavailable"] += 1
                reason = f"source_document_contract_invalid:{getattr(exc, 'code', type(exc).__name__)}"
                errors[reason] += 1
                failures.append({"doc_id": doc_id, "revision": slot.get("revision"), "reason": reason})
                continue
            input_identity = {
                "doc_id": document["doc_id"], "revision": document["revision"],
                "payload_sha256": row.get("payload_sha256"),
                "content_sha256": document.get("content_sha256"),
            }
            inventory.append(input_identity)
            content, archive_reason = self._read_archived_document(document)
            if content is None:
                counts["documents_unavailable"] += 1
                reason = archive_reason or "raw_archive_unavailable"
                errors[reason] += 1
                failures.append({"doc_id": doc_id, "revision": document["revision"], "reason": reason})
                continue
            metadata = document.get("metadata") if isinstance(document.get("metadata"), dict) else {}
            try:
                indexed = candidate.index_document(
                    document, content, encoding=metadata.get("encoding", "utf-8"),
                    entity_ids=metadata.get("resolved_entity_ids", ()),
                )
            except Exception as exc:
                counts["documents_processed"] += 1
                counts["documents_unavailable"] += 1
                reason = f"document_indexing_failed:{type(exc).__name__}"
                errors[reason] += 1
                failures.append({"doc_id": doc_id, "revision": document["revision"], "reason": reason})
                continue
            counts["documents_processed"] += 1
            counts["requested_chunks"] += int(indexed.get("requested_chunks", 0))
            counts["indexed_chunks"] += int(indexed.get("indexed", 0))
            counts["rejected_chunks"] += int(indexed.get("rejected", 0))
            if indexed.get("status") == "complete" and not indexed.get("rejected", 0):
                counts["documents_indexed_complete"] += 1
            elif indexed.get("status") == "partial":
                counts["documents_indexed_partial"] += 1
            else:
                counts["documents_unavailable"] += 1
            if indexed.get("status") != "complete" or indexed.get("rejected", 0):
                reason = indexed.get("reason") or "document_indexing_incomplete"
                errors[reason] += 1
                for error, count in (indexed.get("errors") or {}).items():
                    errors[f"chunk:{error}"] += int(count)
                failures.append({
                    "doc_id": doc_id, "revision": document["revision"],
                    "reason": reason, "requested_chunks": indexed.get("requested_chunks", 0),
                    "indexed_chunks": indexed.get("indexed", 0),
                    "rejected_chunks": indexed.get("rejected", 0),
                })

        candidate._rebuild_in_progress = False
        try:
            points, rejected_points = candidate._points()
        except Exception as exc:
            points, rejected_points = [], Counter()
            errors[f"candidate_point_scan_failed:{type(exc).__name__}"] += 1
        for reason, count in rejected_points.items():
            errors[f"candidate_point:{reason}"] += count
        if rejected_points:
            counts["candidate_points_rejected"] = sum(rejected_points.values())
        semantic_rows = []
        for point in points:
            document = point.get("source_document") if isinstance(point.get("source_document"), dict) else {}
            semantic_rows.append({
                "doc_id": document.get("doc_id"),
                "revision": document.get("revision"),
                "chunk_index": point.get("chunk_index"),
                "text_sha256": point.get("text_sha256"),
                "vector_sha256": sha256_json(point.get("vector")),
                "citation": {key: point[key] for key in PDF_PAGE_CITATION_FIELDS if key in point},
            })
        semantic_rows.sort(key=lambda item: (
            str(item.get("doc_id", "")), int(item.get("revision") or 0),
            int(item.get("chunk_index") or 0), str(item.get("text_sha256", "")),
        ))
        try:
            point_corpus_sha256 = candidate.corpus_sha256
        except Exception as exc:
            point_corpus_sha256 = None
            errors[f"candidate_corpus_hash_failed:{type(exc).__name__}"] += 1
        semantic_content_sha256 = sha256_json({
            "index_config_sha256": candidate.index_config_sha256,
            "rows": semantic_rows,
        })
        status = "complete"
        if counts["latest_document_slots"] == 0 and counts["source_ledger_rows_seen"] == 0:
            status = "empty"
        elif errors or counts["documents_unavailable"] or counts["documents_indexed_partial"]:
            status = "partial"
        manifest_body = {
            "schema_version": 1,
            "build_id": build_id,
            "namespace": candidate.namespace,
            "candidate_only": True,
            "status": status,
            "started_at": started_at,
            "finished_at": datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z"),
            "index_version": candidate.version,
            "index_config": candidate.index_config,
            "index_config_sha256": candidate.index_config_sha256,
            "source_ledger_sha256": sha256_json(sorted(
                ledger_fingerprints,
                key=lambda item: (
                    str(item.get("record_id") or ""),
                    int(item.get("revision") or 0),
                    str(item.get("created_at") or ""),
                    str(item.get("payload_sha256") or ""),
                ),
            )),
            "latest_source_inventory_sha256": sha256_json(inventory),
            "semantic_content_sha256": semantic_content_sha256,
            "point_corpus_sha256": point_corpus_sha256,
            "counts": dict(sorted(counts.items())),
            "errors": dict(sorted(errors.items())),
            "failures": failures,
            "indexed_point_count": len(points),
        }
        try:
            manifest_path = candidate._rebuild_manifest_path()
            candidate.store._reject_symlink_components(manifest_path)
            manifest_sha256 = self._write_immutable_json(manifest_path, manifest_body)
        except (OSError, ValueError, StorageBoundaryError) as exc:
            return {
                "status": "unavailable", "reason": f"rebuild_manifest_persist_failed:{type(exc).__name__}",
                "namespace": candidate.namespace, "counts": dict(sorted(counts.items())),
            }
        return {
            "status": status,
            "reason": None if status == "complete" else ("archive_corpus_empty" if status == "empty" else "archive_rebuild_incomplete"),
            "namespace": candidate.namespace,
            "index_version": candidate.version,
            "index_config_sha256": candidate.index_config_sha256,
            "source_ledger_sha256": manifest_body["source_ledger_sha256"],
            "latest_source_inventory_sha256": manifest_body["latest_source_inventory_sha256"],
            "semantic_content_sha256": semantic_content_sha256,
            "point_corpus_sha256": point_corpus_sha256,
            "manifest_sha256": manifest_sha256,
            "counts": manifest_body["counts"],
            "errors": manifest_body["errors"],
            "failures": failures,
            "candidate_only": True,
            "historical_pit_backfill": False,
        }

    def index_document(
        self,
        source_document: dict[str, Any],
        content: bytes,
        *,
        encoding: str = "utf-8",
        entity_ids: Sequence[str] = (),
    ) -> dict[str, Any]:
        """Chunk and embed one captured, licensed document without losing denominator."""
        marker_path, marker_error = self._find_rebuild_marker()
        if marker_error:
            return {
                "status": "unavailable", "reason": marker_error,
                "requested_chunks": 0, "indexed": 0,
            }
        if marker_path is not None and not self._rebuild_in_progress:
            return {
                "status": "unavailable", "reason": "archive_rebuild_candidate_is_sealed",
                "requested_chunks": 0, "indexed": 0,
            }
        try:
            document = validate_record("source_document", source_document)
        except (ContractError, TypeError) as exc:
            return {"status": "unavailable", "reason": "source_document_contract_invalid", "requested_chunks": 0, "indexed": 0}
        if not isinstance(content, bytes) or hashlib.sha256(content).hexdigest() != document.get("content_sha256"):
            return {"status": "unavailable", "reason": "source_content_hash_mismatch", "requested_chunks": 0, "indexed": 0}
        if not isinstance(entity_ids, (list, tuple)) or any(not isinstance(value, str) or not value for value in entity_ids):
            return {"status": "unavailable", "reason": "entity_ids_must_be_string_array", "requested_chunks": 0, "indexed": 0}
        if document.get("capture_status") != "captured" or document.get("license_scope") not in {"internal_research", "internal_display", "redistribution"}:
            return {"status": "unavailable", "reason": "source_scope_or_capture_not_eligible", "requested_chunks": 0, "indexed": 0}
        permission_as_of = datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")
        permission = resolve_source_permission(
            self.store, document["source_id"], dataset="company_documents",
            as_of=permission_as_of, doc_id=document["doc_id"],
        )
        if permission is None or permission.get("source_doc_payload_sha256") != sha256_json(document):
            return {"status": "unavailable", "reason": "source_permission_not_current_for_company_documents", "requested_chunks": 0, "indexed": 0}
        chunks: list[tuple[int, int, str, dict[str, Any]]] = []
        pdf_pages: dict[str, int] | None = None
        partial_pdf_reason = None
        if b"%PDF-" in content[:1024]:
            parsed = parse_pdf_document(content)
            pdf_pages = {
                "requested": parsed["requested_pages"],
                "text": parsed["text_pages"],
                "no_text": parsed["no_text_pages"],
                "failed": parsed["failed_pages"],
                "fully_indexed": 0,
            }
            pdf_pages["unassessed"] = (
                pdf_pages["requested"] - pdf_pages["text"] - pdf_pages["no_text"] - pdf_pages["failed"]
            )
            if parsed["status"] not in {"complete", "partial"}:
                return {
                    "status": "unavailable", "reason": parsed["reason"],
                    "requested_chunks": 0, "indexed": 0, "pdf_pages": pdf_pages,
                }
            partial_pdf_reason = parsed["reason"]
            for page in parsed["page_map"]:
                if page["status"] != "text":
                    continue
                page_start, page_end = page["char_start"], page["char_end"]
                for start, end, piece in self._chunk(parsed["text"][page_start:page_end]):
                    start, end = page_start + start, page_start + end
                    citation = locate_pdf_span(parsed, start, end)
                    if citation is None:
                        return {
                            "status": "unavailable", "reason": "pdf_chunk_citation_unavailable",
                            "requested_chunks": 0, "indexed": 0, "pdf_pages": pdf_pages,
                        }
                    chunks.append((start, end, piece, citation))
        else:
            if not isinstance(encoding, str) or encoding.lower() not in {"utf-8", "utf8", "utf-8-sig", "gb18030", "gbk"}:
                return {"status": "unavailable", "reason": "source_encoding_not_supported", "requested_chunks": 0, "indexed": 0}
            try:
                text = content.decode(encoding, errors="strict")
            except (UnicodeError, LookupError):
                return {"status": "unavailable", "reason": "source_decode_failed", "requested_chunks": 0, "indexed": 0}
            chunks = [(start, end, piece, {}) for start, end, piece in self._chunk(text)]
        page_diagnostics = {"pdf_pages": pdf_pages} if pdf_pages is not None else {}
        if not chunks:
            return {"status": "unavailable", "reason": "source_text_empty", "requested_chunks": 0, "indexed": 0, **page_diagnostics}
        try:
            self._ensure_index_identity(create=True)
        except (OSError, StorageBoundaryError, VectorIndexError):
            return {
                "status": "unavailable", "reason": "vector_index_identity_unavailable",
                "requested_chunks": len(chunks), "indexed": 0, "rejected": len(chunks), **page_diagnostics,
            }
        try:
            vectors = self.embedder.embed([piece for _, _, piece, _ in chunks])
            if len(vectors) != len(chunks):
                raise VectorIndexError("embedding_row_count_mismatch")
            normalized_vectors = [self._vector(row, self.embedder.dimension) for row in vectors]
        except Exception as exc:
            return {
                "status": "unavailable", "reason": f"embedding_failed:{type(exc).__name__}",
                "requested_chunks": len(chunks), "indexed": 0, "rejected": len(chunks), **page_diagnostics,
            }
        indexed, errors = 0, Counter()
        failed_pdf_pages: set[int] = set()
        receipts = []
        indexed_at = datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")
        for index, ((start, end, piece, citation), vector) in enumerate(zip(chunks, normalized_vectors)):
            text_sha = hashlib.sha256(piece.encode("utf-8")).hexdigest()
            point_basis = {
                "doc_id": document["doc_id"],
                "revision": document["revision"],
                "chunk_index": index,
                "text_sha256": text_sha,
                "model_version": self.embedder.model_version,
                "model_sha256": self.embedder.model_sha256,
                "namespace": self.namespace,
            }
            point_basis_id = sha256_json(point_basis)
            # Index creation time is part of the immutable identity. Reindexing
            # the same document creates a new point version; an earlier anchor
            # can only see versions that already existed at that time.
            point_id = sha256_json({"point_basis_id": point_basis_id, "indexed_at": indexed_at})
            point = {
                "schema_version": 1,
                "point_id": point_id,
                "point_basis_id": point_basis_id,
                "indexed_at": indexed_at,
                "chunk_index": index,
                "namespace": self.namespace,
                "embedding_model_version": self.embedder.model_version,
                "embedding_model_sha256": self.embedder.model_sha256,
                "embedding_dimension": self.embedder.dimension,
                "vector": vector,
                "source_document": document,
                "source_payload_sha256": sha256_json(document),
                "text": piece,
                "text_sha256": text_sha,
                "char_start": start,
                "char_end": end,
                "entity_ids": sorted({value for value in entity_ids if isinstance(value, str) and value}),
                **citation,
            }
            try:
                receipt = self._write_point(point)
                indexed += 1
                receipts.append(receipt)
            except (OSError, ValueError, StorageBoundaryError, ImmutableConflict):
                errors["vector_point_persist_failed"] += 1
                if citation:
                    failed_pdf_pages.add(citation["pdf_page_number"])
        if pdf_pages is not None:
            pdf_pages["fully_indexed"] = pdf_pages["text"] - len(failed_pdf_pages)
        return {
            "status": "partial" if errors or partial_pdf_reason else "complete",
            **({"reason": partial_pdf_reason} if partial_pdf_reason else {}),
            **page_diagnostics,
            "namespace": self.namespace,
            "index_version": self.version,
            "index_config_sha256": self.index_config_sha256,
            "document_id": document["doc_id"],
            "requested_chunks": len(chunks),
            "indexed": indexed,
            "rejected": len(chunks) - indexed,
            "errors": dict(sorted(errors.items())),
            "point_receipts": receipts,
        }

    def _points(self, *, anchor_at: str | None = None) -> tuple[list[dict[str, Any]], Counter[str]]:
        points: list[dict[str, Any]] = []
        rejected: Counter[str] = Counter()
        try:
            anchor = _parse_time(anchor_at, "vector_points_anchor") if anchor_at is not None else None
        except (ContractError, TypeError, ValueError):
            raise VectorIndexError("vector_points_anchor_invalid")
        for root, is_legacy in ((self.root, False), (self._legacy_root, True)):
            directory = root / "points"
            try:
                if is_legacy:
                    self._assert_legacy_containment(directory)
                else:
                    self._assert_store_containment(directory)
            except StorageBoundaryError:
                rejected["point_path_outside_store_root"] += 1
                continue
            if not is_legacy:
                try:
                    self._ensure_index_identity(create=False)
                except (OSError, StorageBoundaryError, VectorIndexError):
                    rejected["index_identity_invalid"] += 1
                    continue
            else:
                # Legacy points predate per-point config identity. Read them
                # only when the old sealed-index controls authenticate the
                # exact complete config currently requested; otherwise their
                # config identity is unknown and they cannot enter this corpus.
                if not directory.exists():
                    continue
                try:
                    marker, manifest, control_error = self._read_rebuild_control(root=root)
                except (OSError, StorageBoundaryError, VectorIndexError):
                    marker, manifest, control_error = None, None, "archive_rebuild_control_unreadable"
                if (control_error or marker is None or manifest is None
                        or manifest.get("status") != "complete"
                        or manifest.get("candidate_only") is not True):
                    rejected["legacy_point_config_unknown_or_mismatch"] += 1
                    continue
            if not directory.exists():
                continue
            for path in sorted(directory.glob("*.json")):
                row_clock_confirmed = anchor is None
                try:
                    self.store._reject_symlink_components(path)
                    payload = json.loads(path.read_text(encoding="utf-8"))
                    # A historical query must not have its denominator changed by
                    # a later append, including a later append with corrupt fields.
                    if anchor is not None:
                        if not isinstance(payload, dict):
                            continue
                        try:
                            row_clock = _parse_time(payload.get("indexed_at"), "vector_point_indexed_at")
                        except (ContractError, TypeError, ValueError):
                            # Without an index clock this row cannot be asserted as-of.
                            continue
                        if row_clock > anchor:
                            continue
                        row_clock_confirmed = True
                    digest = payload.pop("point_sha256")
                    if sha256_json(payload) != digest or payload.get("point_id") != path.stem:
                        rejected["point_hash_or_identity_mismatch"] += 1
                        continue
                    if (payload.get("namespace") != self.namespace
                            or payload.get("embedding_model_version") != self.embedder.model_version
                            or payload.get("embedding_model_sha256") != self.embedder.model_sha256
                            or payload.get("embedding_dimension") != self.embedder.dimension):
                        rejected["point_namespace_or_model_mismatch"] += 1
                        continue
                    if hashlib.sha256(str(payload.get("text", "")).encode("utf-8")).hexdigest() != payload.get("text_sha256"):
                        rejected["point_text_hash_mismatch"] += 1
                        continue
                    document = payload.get("source_document")
                    chunk_index = payload.get("chunk_index")
                    indexed_at = payload.get("indexed_at")
                    basis = {
                        "doc_id": document.get("doc_id") if isinstance(document, dict) else None,
                        "revision": document.get("revision") if isinstance(document, dict) else None,
                        "chunk_index": chunk_index,
                        "text_sha256": payload.get("text_sha256"),
                        "model_version": payload.get("embedding_model_version"),
                        "model_sha256": payload.get("embedding_model_sha256"),
                        "namespace": payload.get("namespace"),
                    }
                    try:
                        _parse_time(indexed_at, "vector_point_indexed_at")
                    except (ContractError, TypeError, ValueError):
                        if anchor is None:
                            rejected["point_index_time_missing_or_invalid"] += 1
                        continue
                    if (isinstance(chunk_index, bool) or not isinstance(chunk_index, int) or chunk_index < 0
                            or payload.get("point_basis_id") != sha256_json(basis)
                            or payload.get("point_id") != sha256_json({"point_basis_id": payload.get("point_basis_id"), "indexed_at": indexed_at})):
                        rejected["point_basis_or_version_identity_mismatch"] += 1
                        continue
                    payload["point_sha256"] = digest
                    points.append(payload)
                except (OSError, UnicodeError, json.JSONDecodeError, KeyError, TypeError, ValueError):
                    if row_clock_confirmed:
                        rejected["point_unreadable_or_invalid"] += 1
        return points, rejected

    @property
    def corpus_sha256(self) -> str:
        points, _ = self._points()
        return sha256_json(sorted((item["point_id"], item["point_sha256"]) for item in points))

    def _read_pdf_archive(self, document: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
        raw_ref = document.get("raw_ref")
        if not _valid_raw_archive_reference(raw_ref, document.get("content_sha256")):
            return None, "pdf_archive_reference_invalid"
        parts = PurePosixPath(raw_ref).parts
        target = self.store.root.joinpath(*parts)
        try:
            self.store._reject_symlink_components(target)
            resolved = target.resolve(strict=True)
            resolved.relative_to(self.store.root)
            if not resolved.is_file():
                return None, "pdf_archive_not_regular_file"
            with resolved.open("rb") as handle:
                raw = handle.read(MAX_PDF_BYTES + 1)
        except (OSError, ValueError, StorageBoundaryError):
            return None, "pdf_archive_unavailable"
        if len(raw) > MAX_PDF_BYTES:
            return None, "pdf_size_limit_exceeded"
        if hashlib.sha256(raw).hexdigest() != document.get("content_sha256"):
            return None, "pdf_archive_hash_mismatch"
        parsed = parse_pdf_document(raw)
        if parsed["status"] not in {"complete", "partial"}:
            return None, parsed["reason"]
        return parsed, None

    def search(
        self,
        query: str,
        *,
        anchor_at: str,
        limit: int = 10,
        entity_ids: Sequence[str] = (),
        purpose: str = "research",
    ) -> dict[str, Any]:
        if not isinstance(query, str) or not query.strip():
            return {"status": "unavailable", "reason": "semantic_query_empty", "requested": 0, "available": 0, "hits": []}
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1 or limit > 100:
            return {"status": "unavailable", "reason": "semantic_limit_out_of_range", "requested": 0, "available": 0, "hits": []}
        if not isinstance(entity_ids, (list, tuple, set)) or any(not isinstance(value, str) or not value for value in entity_ids):
            return {"status": "unavailable", "reason": "semantic_entity_ids_invalid", "requested": 0, "available": 0, "hits": []}
        try:
            anchor = _parse_time(anchor_at, "anchor_at")
        except (ContractError, TypeError, ValueError):
            return {"status": "unavailable", "reason": "semantic_anchor_invalid", "requested": 0, "available": 0, "hits": []}
        marker_path, marker_error = self._find_rebuild_marker()
        if marker_error:
            return {"status": "unavailable", "reason": marker_error, "requested": 0, "available": 0, "hits": []}
        is_rebuild_candidate = marker_path is not None
        if is_rebuild_candidate:
            marker, manifest, control_error = self._read_rebuild_control(root=marker_path.parent)
            if control_error or marker is None or manifest is None:
                return {
                    "status": "unavailable", "reason": control_error or "archive_rebuild_control_invalid",
                    "requested": 0, "available": 0, "hits": [],
                }
            if manifest.get("status") != "complete" or manifest.get("candidate_only") is not True:
                return {
                    "status": "unavailable", "reason": "archive_rebuild_candidate_not_complete",
                    "requested": 0, "available": 0, "hits": [],
                }
            sealed_points, sealed_rejected = self._points()
            if sealed_rejected or sha256_json(sorted(
                (item["point_id"], item["point_sha256"]) for item in sealed_points
            )) != manifest.get("point_corpus_sha256"):
                return {
                    "status": "unavailable", "reason": "archive_rebuild_candidate_corpus_changed",
                    "requested": 0, "available": 0, "hits": [],
                }
        try:
            raw_query_vector = self.embedder.embed([query])
            if len(raw_query_vector) != 1:
                raise VectorIndexError("query_embedding_row_count_mismatch")
            query_vector = self._vector(raw_query_vector[0], self.embedder.dimension)
        except Exception as exc:
            return {"status": "unavailable", "reason": f"query_embedding_failed:{type(exc).__name__}", "requested": 0, "available": 0, "hits": []}
        query_norm = math.sqrt(sum(value * value for value in query_vector))
        points, corrupt = self._points(anchor_at=anchor_at)
        rejected: Counter[str] = Counter(corrupt)
        eligible: list[dict[str, Any]] = []
        expected_entities = {value for value in entity_ids if isinstance(value, str) and value}
        permission_cache: dict[str, dict[str, Any] | None] = {}
        pdf_archive_cache: OrderedDict[str, tuple[dict[str, Any] | None, str | None]] = OrderedDict()
        latest_source_revision: dict[str, dict[str, Any]] = {}
        for row in self.store.iter_records("source_document"):
            try:
                written_at = _parse_time(row.get("created_at"), "source_record_created_at")
            except (ContractError, TypeError, ValueError):
                # An unplaceable ledger row cannot be included in a PIT
                # denominator, and counting it would let later rows alter an
                # earlier historical query's diagnostics.
                continue
            if written_at > anchor:
                continue
            current = latest_source_revision.get(row["record_id"])
            if current is None or int(current["revision"]) < int(row["revision"]):
                latest_source_revision[row["record_id"]] = row
        points_asof: dict[str, dict[str, Any]] = {}
        for point in points:
            try:
                indexed_clock = _parse_time(point.get("indexed_at"), "vector_point_indexed_at")
            except (ContractError, TypeError, ValueError):
                rejected["vector_point_index_time_missing_or_invalid"] += 1
                continue
            if indexed_clock > anchor:
                # Do not expose post-anchor index counts or contents through
                # the historical retrieval denominator.
                continue
            basis_id = point.get("point_basis_id")
            if not isinstance(basis_id, str) or not re.fullmatch(r"[0-9a-f]{64}", basis_id):
                rejected["vector_point_basis_identity_invalid"] += 1
                continue
            prior = points_asof.get(basis_id)
            if prior is None:
                points_asof[basis_id] = point
                continue
            try:
                prior_clock = _parse_time(prior.get("indexed_at"), "vector_point_indexed_at")
            except (ContractError, TypeError, ValueError):
                rejected["vector_point_index_time_missing_or_invalid"] += 1
                continue
            if (indexed_clock, point.get("point_id", "")) > (prior_clock, prior.get("point_id", "")):
                points_asof[basis_id] = point

        for point in points_asof.values():
            document = point.get("source_document")
            if not isinstance(document, dict) or point.get("source_payload_sha256") != sha256_json(document):
                rejected["source_metadata_hash_mismatch"] += 1
                continue
            latest_source = latest_source_revision.get(document.get("doc_id"))
            if latest_source is None or latest_source.get("payload_sha256") != point.get("source_payload_sha256"):
                rejected["source_revision_not_current_at_anchor"] += 1
                continue
            doc_key = str(document.get("doc_id", ""))
            if doc_key not in permission_cache:
                permission_cache[doc_key] = resolve_source_permission(
                    self.store, document.get("source_id", ""),
                    dataset="company_documents", as_of=anchor_at, doc_id=doc_key,
                )
            permission = permission_cache[doc_key]
            if permission is None or permission.get("source_doc_payload_sha256") != point.get("source_payload_sha256"):
                rejected["source_permission_not_approved_asof_anchor"] += 1
                continue
            usable, reason = document_eligibility(document, anchor_at, purpose)
            if not usable:
                rejected[reason] += 1
                continue
            if expected_entities and not (expected_entities & set(point.get("entity_ids", []))):
                rejected["entity_filter_no_match"] += 1
                continue
            citation = {field: point[field] for field in PDF_PAGE_CITATION_FIELDS if field in point}
            if citation:
                if doc_key not in pdf_archive_cache:
                    pdf_archive_cache[doc_key] = self._read_pdf_archive(document)
                    if len(pdf_archive_cache) > 8:
                        pdf_archive_cache.popitem(last=False)
                else:
                    pdf_archive_cache.move_to_end(doc_key)
                parsed, archive_failure = pdf_archive_cache[doc_key]
                if parsed is None:
                    rejected[archive_failure or "pdf_archive_unavailable"] += 1
                    continue
                start, end = point.get("char_start"), point.get("char_end")
                valid, citation_reason = verify_pdf_page_span(parsed, {
                    **citation, "start_char": start, "end_char": end,
                })
                if not valid:
                    rejected[citation_reason] += 1
                    continue
                if parsed["text"][start:end].strip() != point["text"]:
                    rejected["pdf_chunk_text_mismatch"] += 1
                    continue
            try:
                vector = self._vector(point.get("vector"), self.embedder.dimension)
            except VectorIndexError:
                rejected["stored_embedding_invalid"] += 1
                continue
            vector_norm = math.sqrt(sum(value * value for value in vector))
            score = sum(left * right for left, right in zip(query_vector, vector)) / (query_norm * vector_norm)
            can_display = document_eligibility(document, anchor_at, "display")[0]
            eligible.append({
                "point_id": point["point_id"],
                "doc_id": document["doc_id"],
                "source_id": document["source_id"],
                "source_uri": document.get("source_uri") if can_display else None,
                "title": document.get("title") if can_display else None,
                "published_at": document.get("published_at"),
                "first_seen_at": document.get("first_seen_at"),
                "content_sha256": document.get("content_sha256"),
                "source_payload_sha256": point["source_payload_sha256"],
                "point_sha256": point["point_sha256"],
                "point_basis_id": point["point_basis_id"],
                "chunk_index": point["chunk_index"],
                "namespace": point["namespace"],
                "license_scope": document.get("license_scope"),
                "display_allowed": can_display,
                "indexed_at": point["indexed_at"],
                "text": point["text"] if can_display else None,
                "text_sha256": point["text_sha256"],
                "char_start": point["char_start"],
                "char_end": point["char_end"],
                "entity_ids": point["entity_ids"],
                "score": score,
                "embedding_model_version": point["embedding_model_version"],
                "embedding_model_sha256": point["embedding_model_sha256"],
                "index_version": self.version,
                "index_config_sha256": self.index_config_sha256,
                **citation,
            })
        eligible.sort(key=lambda item: (-item["score"], item["point_id"]))
        # Empty is a valid completed query result. Provider/contract failures
        # return earlier as unavailable; conflating a zero-hit corpus with an
        # unavailable index hid the evaluated denominator from callers.
        return {
            "status": "partial" if rejected else "complete",
            "reason": None if eligible else "no_pit_and_license_eligible_vector_hits",
            "denominator_scope": "index_rows_with_valid_asof_index_clock_and_identity",
            "anchor_at": anchor_at,
            "query_sha256": hashlib.sha256(query.encode("utf-8")).hexdigest(),
            "index_version": self.version,
            "index_config_sha256": self.index_config_sha256,
            "corpus_sha256": sha256_json(sorted(
                (item["point_id"], item["point_sha256"])
                for item in points_asof.values()
            )),
            "requested": len(points_asof),
            "available": len(eligible),
            "displayed": min(limit, len(eligible)),
            "excluded": dict(sorted(rejected.items())),
            "hits": eligible[:limit],
        }
