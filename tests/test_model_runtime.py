from pathlib import Path
from types import SimpleNamespace
import pytest

from webui.services import model_runtime
from webui.services.model_runtime import (
    ModelRuntimeContext, load_model_payload, run_kronos_daily_bars, run_prediction_payload,
)


def _context(**overrides):
    defaults = {
        "model_available": lambda: False,
        "get_predictor": lambda: None,
        "set_loaded_model": lambda tokenizer, model, predictor: None,
        "available_models": {
            "kronos-small": {
                "name": "Kronos-small",
                "params": "24.7M",
                "context_length": 512,
                "description": "Small model",
            }
        },
        "user_root": Path("/tmp/kronos-test"),
        "kronos_cls": None,
        "tokenizer_cls": None,
        "predictor_cls": None,
        "pandas": None,
        "load_data_file": lambda _path: (None, "not called"),
        "create_prediction_chart": lambda *_args, **_kwargs: "{}",
        "save_prediction_results": lambda *_args, **_kwargs: None,
    }
    defaults.update(overrides)
    return ModelRuntimeContext(**defaults)


def test_load_model_short_circuits_when_model_library_disabled():
    result, status = load_model_payload({}, _context(model_available=lambda: False))

    assert status == 400
    assert result == {"error": "Kronos model library not available"}


def test_prediction_validates_file_path_before_loading_data():
    calls = []

    result, status = run_prediction_payload(
        {},
        _context(load_data_file=lambda path: calls.append(path)),
    )

    assert status == 400
    assert result == {"error": "File path cannot be empty"}
    assert calls == []


def test_prediction_short_circuits_when_predictor_not_loaded():
    class FakeFrame:
        columns = ["timestamps", "open", "high", "low", "close"]

        def __len__(self):
            return 10

    result, status = run_prediction_payload(
        {"file_path": "sample.csv", "lookback": 5},
        _context(
            model_available=lambda: True,
            get_predictor=lambda: None,
            load_data_file=lambda _path: (FakeFrame(), None),
        ),
    )

    assert status == 400
    assert result == {"error": "Kronos model not loaded, please load model first"}


def test_load_model_rejects_unsupported_model_before_importing_modelscope():
    result, status = load_model_payload(
        {"model_key": "unknown"},
        _context(
            model_available=lambda: True,
            kronos_cls=SimpleNamespace(),
            tokenizer_cls=SimpleNamespace(),
            predictor_cls=SimpleNamespace(),
        ),
    )

    assert status == 400
    assert result == {"error": "Unsupported model: unknown"}


def test_resolve_device_auto_uses_supported_device_name():
    assert model_runtime._resolve_device("auto") in {"cpu", "mps", "cuda:0"}


def test_model_cache_name_uses_repository_leaf():
    assert model_runtime._model_cache_name("northwind9898/Kronos-Tokenizer-2k") == "Kronos-Tokenizer-2k"


def test_loaded_model_info_uses_predictor_device_without_model_parameters():
    predictor = SimpleNamespace(model=SimpleNamespace(), device="cpu")

    assert model_runtime.loaded_model_info(predictor) == {"name": "SimpleNamespace", "device": "cpu"}


def test_kronos_daily_runner_uses_admitted_daily_rows_and_fixed_three_step_parameters():
    import pandas as pd

    records = [{"date": f"2026-10-{day:02d}", "open": 10.0, "high": 11.0,
                "low": 9.0, "close": 10.0 + day / 10}
               for day in range(1, 22)]
    calls = []

    class Predictor:
        def predict(self, **kwargs):
            calls.append(kwargs)
            return pd.DataFrame({"close": [12.1, 12.2, 12.3]})

    descriptor = {"model_id": "Kronos-small", "version": "pinned", "weights_sha256": "a" * 64,
                  "tokenizer_sha256": "b" * 64, "context_length": 512}
    bars, returned_descriptor = run_kronos_daily_bars(
        records, ["2026-11-02", "2026-11-03", "2026-11-04"], predictor=Predictor(),
        pandas=pd, model_ref=descriptor,
    )

    assert bars == [{"close": 12.1}, {"close": 12.2}, {"close": 12.3}]
    assert returned_descriptor["prediction_parameters"] == {
        "pred_len": 3, "temperature": 0.6, "top_p": 0.9, "sample_count": 10,
    }
    assert calls[0]["pred_len"] == 3
    assert calls[0]["T"] == 0.6
    assert calls[0]["top_p"] == 0.9
    assert calls[0]["sample_count"] == 10
    assert len(calls[0]["df"]) == 21


def test_artifact_tree_hash_is_stable_and_changes_with_file_bytes(tmp_path):
    root = tmp_path / "artifact"
    root.mkdir()
    (root / "config.json").write_text("{}", encoding="utf-8")
    (root / "weights.bin").write_bytes(b"weights-v1")
    first = model_runtime._artifact_tree_sha256(root)
    assert first == model_runtime._artifact_tree_sha256(root)
    (root / "weights.bin").write_bytes(b"weights-v2")
    assert first != model_runtime._artifact_tree_sha256(root)


def test_model_load_records_content_fingerprints_without_breaking_model_load(tmp_path, monkeypatch):
    model_dir = tmp_path / "model-artifact"
    tokenizer_dir = tmp_path / "tokenizer-artifact"
    model_dir.mkdir()
    tokenizer_dir.mkdir()
    (model_dir / "config.json").write_text("{}", encoding="utf-8")
    (model_dir / "weights.bin").write_bytes(b"model")
    (tokenizer_dir / "tokenizer.json").write_text("{}", encoding="utf-8")
    captured = {}

    class Predictor:
        def __init__(self, *_args, **_kwargs):
            pass

    monkeypatch.setattr(model_runtime, "_load_modelscope_artifact", lambda **kwargs: (
        object(), tokenizer_dir if kwargs["label"] == "tokenizer" else model_dir))
    context = _context(
        model_available=lambda: True,
        available_models={"kronos-small": {"name": "Kronos-small", "model_id": "example/Kronos-small",
                                          "tokenizer_id": "example/Kronos-tokenizer",
                                          "context_length": 64, "params": "test", "description": "test"}},
        user_root=tmp_path,
        kronos_cls=object(), tokenizer_cls=object(), predictor_cls=Predictor,
        set_loaded_model_descriptor=lambda descriptor: captured.update(descriptor or {}),
    )
    result, status = load_model_payload({}, context)

    assert status == 200
    assert result["daily_archive_ready"] is True
    assert captured["model_id"] == "example/Kronos-small"
    assert len(captured["weights_sha256"]) == 64
    assert len(captured["tokenizer_sha256"]) == 64


def test_load_model_uses_hash_pinned_local_artifacts_when_configured(tmp_path, monkeypatch):
    model_dir = tmp_path / "Kronos-mini"
    tokenizer_dir = tmp_path / "Kronos-Tokenizer-2k"
    model_dir.mkdir()
    tokenizer_dir.mkdir()
    (model_dir / "config.json").write_text("{}", encoding="utf-8")
    (model_dir / "model.safetensors").write_bytes(b"pinned model")
    (tokenizer_dir / "config.json").write_text("{}", encoding="utf-8")
    (tokenizer_dir / "model.safetensors").write_bytes(b"pinned tokenizer")
    local_artifacts = {
        "model_id": "NeoQuasar/Kronos-mini",
        "tokenizer_id": "NeoQuasar/Kronos-Tokenizer-2k",
        "model_revision": "f4e68697d9d5aed55cef5c96aabc3376bcad9f81",
        "tokenizer_revision": "26966d0035065a0cae0ebad7af8ece35bc1fb51c",
        "model_path_env": "TEST_KRONOS_MODEL_DIR",
        "tokenizer_path_env": "TEST_KRONOS_TOKENIZER_DIR",
        "model_tree_sha256": model_runtime._artifact_tree_sha256(model_dir),
        "tokenizer_tree_sha256": model_runtime._artifact_tree_sha256(tokenizer_dir),
    }
    monkeypatch.setenv("TEST_KRONOS_MODEL_DIR", str(model_dir))
    monkeypatch.setenv("TEST_KRONOS_TOKENIZER_DIR", str(tokenizer_dir))
    loaded = []
    captured = {}

    class Loader:
        @classmethod
        def from_pretrained(cls, path):
            loaded.append(path)
            return object()

    class Predictor:
        def __init__(self, *_args, **_kwargs):
            pass

    context = _context(
        model_available=lambda: True,
        available_models={
            "kronos-mini": {
                "name": "Kronos-mini", "model_id": "legacy/Kronos-mini",
                "tokenizer_id": "legacy/Kronos-Tokenizer", "context_length": 2048,
                "params": "test", "description": "test", "local_artifacts": local_artifacts,
            }
        },
        user_root=tmp_path, kronos_cls=Loader, tokenizer_cls=Loader,
        predictor_cls=Predictor,
        set_loaded_model_descriptor=lambda descriptor: captured.update(descriptor or {}),
    )

    result, status = load_model_payload({"model_key": "kronos-mini"}, context)

    assert status == 200
    assert result["daily_archive_ready"] is True
    assert loaded == [str(tokenizer_dir.resolve()), str(model_dir.resolve())]
    assert captured["model_id"] == "NeoQuasar/Kronos-mini"
    assert captured["model_version"] == "f4e68697d9d5aed55cef5c96aabc3376bcad9f81"
    assert captured["tokenizer_version"] == "26966d0035065a0cae0ebad7af8ece35bc1fb51c"
    assert captured["artifact_source"] == "local_hash_pinned"
    assert captured["tokenizer_sha256"] == local_artifacts["tokenizer_tree_sha256"]


def test_load_model_rejects_hash_mismatch_for_configured_local_artifacts(tmp_path, monkeypatch):
    model_dir = tmp_path / "Kronos-mini"
    tokenizer_dir = tmp_path / "Kronos-Tokenizer-2k"
    for path in (model_dir, tokenizer_dir):
        path.mkdir()
        (path / "config.json").write_text("{}", encoding="utf-8")
        (path / "model.safetensors").write_bytes(b"untrusted")
    monkeypatch.setenv("TEST_KRONOS_MODEL_DIR", str(model_dir))
    monkeypatch.setenv("TEST_KRONOS_TOKENIZER_DIR", str(tokenizer_dir))
    context = _context(
        model_available=lambda: True,
        available_models={
            "kronos-mini": {
                "name": "Kronos-mini", "context_length": 2048, "params": "test",
                "description": "test", "local_artifacts": {
                    "model_path_env": "TEST_KRONOS_MODEL_DIR",
                    "tokenizer_path_env": "TEST_KRONOS_TOKENIZER_DIR",
                    "model_tree_sha256": model_runtime._artifact_tree_sha256(model_dir),
                    "tokenizer_tree_sha256": "0" * 64,
                },
            }
        },
        kronos_cls=SimpleNamespace(from_pretrained=lambda _path: pytest.fail("must reject before loading")),
        tokenizer_cls=SimpleNamespace(from_pretrained=lambda _path: pytest.fail("must reject before loading")),
        user_root=tmp_path,
        predictor_cls=SimpleNamespace,
    )

    result, status = load_model_payload({"model_key": "kronos-mini"}, context)

    assert status == 500
    assert result == {"error": "Model loading failed: tokenizer_local_artifact_hash_mismatch"}


def test_model_load_uses_offline_installed_pinned_artifacts(tmp_path, monkeypatch):
    from webui.services.c6_model_artifact_installer import install_pinned_kronos_mini

    source_models = Path(__file__).resolve().parents[1] / "lab_tmp" / "c6_kronos_mini_runtime_20261103" / "models"
    user_root = tmp_path / "isolated-user"
    install_pinned_kronos_mini(source_models, user_root)
    monkeypatch.delenv("LUMO_KRONOS_MINI_MODEL_DIR", raising=False)
    monkeypatch.delenv("LUMO_KRONOS_MINI_TOKENIZER_DIR", raising=False)
    loaded = []
    captured = {}

    class Loader:
        @classmethod
        def from_pretrained(cls, path):
            loaded.append(Path(path))
            return object()

    class Predictor:
        def __init__(self, *_args, **_kwargs):
            pass

    model_config = {
        "name": "Kronos-mini", "model_id": "legacy/Kronos-mini",
        "tokenizer_id": "legacy/Kronos-Tokenizer-2k", "context_length": 2048,
        "params": "test", "description": "test", "local_artifacts": {
            "model_id": "NeoQuasar/Kronos-mini", "tokenizer_id": "NeoQuasar/Kronos-Tokenizer-2k",
            "model_revision": "f4e68697d9d5aed55cef5c96aabc3376bcad9f81",
            "tokenizer_revision": "26966d0035065a0cae0ebad7af8ece35bc1fb51c",
            "model_path_env": "LUMO_KRONOS_MINI_MODEL_DIR",
            "tokenizer_path_env": "LUMO_KRONOS_MINI_TOKENIZER_DIR",
            "model_tree_sha256": "eb654743c847176651d643be10fee06795123c8f2eac77852e5b78558bdb2a08",
            "tokenizer_tree_sha256": "2cc932c0c789aedd310cfbd3f3ad04b501157895bc7a4220df15118784547419",
        },
    }
    context = _context(model_available=lambda: True, available_models={"kronos-mini": model_config},
                       user_root=user_root, kronos_cls=Loader, tokenizer_cls=Loader,
                       predictor_cls=Predictor,
                       set_loaded_model_descriptor=lambda descriptor: captured.update(descriptor or {}))

    result, status = load_model_payload({"model_key": "kronos-mini"}, context)

    assert status == 200 and result["daily_archive_ready"] is True
    assert loaded == [user_root / "models/c6-pinned/Kronos-Tokenizer-2k",
                      user_root / "models/c6-pinned/Kronos-mini"]
    assert captured["artifact_source"] == "local_hash_pinned"
    assert captured["weights_sha256"] == model_config["local_artifacts"]["model_tree_sha256"]
