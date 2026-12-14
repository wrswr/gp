from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from webui.services.model_runtime import (
    _artifact_tree_sha256,
    load_c6_pinned_model_payload,
    run_kronos_daily_bars,
)


def _context(tmp_path: Path, model_dir: Path, tokenizer_dir: Path, calls: list):
    model_hash = _artifact_tree_sha256(model_dir)
    tokenizer_hash = _artifact_tree_sha256(tokenizer_dir)
    model = SimpleNamespace(config=None)
    tokenizer = SimpleNamespace(config=None)

    class Loader:
        def __init__(self, value):
            self.value = value

        def from_pretrained(self, path, *, local_files_only=False):
            calls.append((Path(path), local_files_only))
            return self.value

    class Predictor:
        def __init__(self, loaded_model, loaded_tokenizer, *, device, max_context):
            self.model = loaded_model
            self.tokenizer = loaded_tokenizer
            self.device = device
            self.max_context = max_context

    stored = {}
    context = SimpleNamespace(
        model_available=lambda: True,
        available_models={"kronos-mini": {
            "name": "Kronos-mini", "context_length": 2048,
            "local_artifacts": {
                "model_id": "test/model", "tokenizer_id": "test/tokenizer",
                "model_revision": "1" * 40, "tokenizer_revision": "2" * 40,
                "model_path_env": "TEST_C6_MODEL_PATH",
                "tokenizer_path_env": "TEST_C6_TOKENIZER_PATH",
                "model_tree_sha256": model_hash,
                "tokenizer_tree_sha256": tokenizer_hash,
            },
        }},
        user_root=tmp_path,
        kronos_cls=Loader(model),
        tokenizer_cls=Loader(tokenizer),
        predictor_cls=Predictor,
        set_loaded_model=lambda tok, mdl, pred: stored.update(
            tokenizer=tok, model=mdl, predictor=pred
        ),
        set_loaded_model_descriptor=lambda descriptor: stored.update(descriptor=descriptor),
        stored=stored,
    )
    return context


def _artifact(path: Path, marker: str):
    path.mkdir(parents=True)
    (path / "config.json").write_text('{"fixture":true}', encoding="utf-8")
    (path / "weights.bin").write_bytes(marker.encode("ascii"))


def test_c6_model_load_uses_only_verified_local_artifacts(tmp_path, monkeypatch):
    model_dir = tmp_path / "model"
    tokenizer_dir = tmp_path / "tokenizer"
    _artifact(model_dir, "model-fixture")
    _artifact(tokenizer_dir, "tokenizer-fixture")
    monkeypatch.setenv("TEST_C6_MODEL_PATH", str(model_dir))
    monkeypatch.setenv("TEST_C6_TOKENIZER_PATH", str(tokenizer_dir))
    calls = []
    context = _context(tmp_path, model_dir, tokenizer_dir, calls)

    payload, status = load_c6_pinned_model_payload(
        {"model_key": "kronos-mini", "device": "cpu"}, context
    )

    assert status == 200
    assert payload["daily_archive_ready"] is True
    assert payload["effect_status"] == "not_confirmed"
    assert payload["model_info"]["artifact_source"] == "local_hash_pinned"
    assert len(calls) == 2
    assert all(local_only is True for _, local_only in calls)
    assert context.stored["descriptor"]["weights_sha256"] == _artifact_tree_sha256(model_dir)
    assert context.stored["descriptor"]["tokenizer_sha256"] == _artifact_tree_sha256(tokenizer_dir)
    assert context.stored["predictor"].device == "cpu"


def test_c6_model_load_does_not_fall_back_when_artifacts_are_missing(tmp_path, monkeypatch):
    monkeypatch.setenv("TEST_C6_MODEL_PATH", str(tmp_path / "missing-model"))
    monkeypatch.setenv("TEST_C6_TOKENIZER_PATH", str(tmp_path / "missing-tokenizer"))
    calls = []
    context = SimpleNamespace(
        model_available=lambda: True,
        available_models={"kronos-mini": {"local_artifacts": {
            "model_revision": "1" * 40,
            "tokenizer_revision": "2" * 40,
            "model_path_env": "TEST_C6_MODEL_PATH",
            "tokenizer_path_env": "TEST_C6_TOKENIZER_PATH",
            "model_tree_sha256": "a" * 64,
            "tokenizer_tree_sha256": "b" * 64,
        }}},
        user_root=tmp_path,
        kronos_cls=SimpleNamespace(from_pretrained=lambda *_a, **_k: calls.append("model")),
        tokenizer_cls=SimpleNamespace(from_pretrained=lambda *_a, **_k: calls.append("tokenizer")),
        predictor_cls=object,
        set_loaded_model=lambda *_args: calls.append("set-model"),
        set_loaded_model_descriptor=lambda *_args: calls.append("set-descriptor"),
    )

    payload, status = load_c6_pinned_model_payload(
        {"model_key": "kronos-mini", "device": "cpu"}, context
    )

    assert status == 503
    assert payload["error"] == "c6_kronos_local_artifact_not_configured"
    assert calls == []


def test_c6_model_load_rejects_hash_mismatch_before_deserialization(tmp_path, monkeypatch):
    model_dir = tmp_path / "model"
    tokenizer_dir = tmp_path / "tokenizer"
    _artifact(model_dir, "model-fixture")
    _artifact(tokenizer_dir, "tokenizer-fixture")
    monkeypatch.setenv("TEST_C6_MODEL_PATH", str(model_dir))
    monkeypatch.setenv("TEST_C6_TOKENIZER_PATH", str(tokenizer_dir))
    calls = []
    context = _context(tmp_path, model_dir, tokenizer_dir, calls)
    context.available_models["kronos-mini"]["local_artifacts"]["model_tree_sha256"] = "0" * 64

    payload, status = load_c6_pinned_model_payload(
        {"model_key": "kronos-mini", "device": "cpu"}, context
    )

    assert status == 503
    assert payload["error"] == "c6_model_artifact_hash_mismatch"
    assert calls == []


def test_c6_model_load_rejects_unpinned_revision_before_deserialization(tmp_path, monkeypatch):
    model_dir = tmp_path / "model"
    tokenizer_dir = tmp_path / "tokenizer"
    _artifact(model_dir, "model-fixture")
    _artifact(tokenizer_dir, "tokenizer-fixture")
    monkeypatch.setenv("TEST_C6_MODEL_PATH", str(model_dir))
    monkeypatch.setenv("TEST_C6_TOKENIZER_PATH", str(tokenizer_dir))
    calls = []
    context = _context(tmp_path, model_dir, tokenizer_dir, calls)
    context.available_models["kronos-mini"]["local_artifacts"]["model_revision"] = "mutable"

    payload, status = load_c6_pinned_model_payload(
        {"model_key": "kronos-mini", "device": "cpu"}, context
    )

    assert status == 503
    assert payload["error"] == "c6_model_revision_unpinned"
    assert calls == []


def test_c6_formal_kronos_runner_returns_exactly_three_daily_closes():
    import pandas as pd

    records = []
    for day in range(1, 22):
        close = 10.0 + day / 10
        records.append({"date": f"2026-10-{day:02d}", "open": close,
                        "high": close * 1.02, "low": close * .98,
                        "close": close, "volume": 1000})

    class Predictor:
        def predict(self, **kwargs):
            assert kwargs["pred_len"] == 3
            assert len(kwargs["y_timestamp"]) == 3
            return pd.DataFrame({"close": [12.5, 12.2, 12.8]})

    model_ref = {"weights_sha256": "a" * 64, "tokenizer_sha256": "b" * 64,
                 "context_length": 512}
    bars, descriptor = run_kronos_daily_bars(
        records, ["2026-11-02", "2026-11-03", "2026-11-04"],
        predictor=Predictor(), pandas=pd, model_ref=model_ref,
    )

    assert bars == [{"close": 12.5}, {"close": 12.2}, {"close": 12.8}]
    assert descriptor["prediction_parameters"]["sample_count"] == 10
    assert descriptor["input_feature_audit"]["used"] == ["open", "high", "low", "close", "volume"]
    assert descriptor["input_feature_audit"]["available_in_input"] == [
        "open", "high", "low", "close", "volume",
    ]
    assert descriptor["input_feature_audit"]["not_in_model_input"] == [
        "index", "sector", "news", "money_flow",
    ]
