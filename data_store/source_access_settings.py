"""Project-owner confirmation of source access, separate from provider evidence.

The saved choice permits only explicitly selected registered read/cache/display/offline-research scopes.
It never creates provider evidence, credentials, model-training or redistribution rights.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile
from typing import Any
from uuid import uuid4

VERSION = "source-access-settings-v1"
FILENAME = "source_access_settings.json"
SOURCE_NAMES = {
    "jvquant": "jvQuant",
    "eastmoney": "东方财富", "tencent": "腾讯财经", "sina": "新浪财经",
    "sohu": "搜狐证券公开历史行情",
    "baostock": "BaoStock", "tushare_pro": "TuShare Pro",
    "jin10": "金十数据", "10jqka": "同花顺",
    "pingan_terminal": "平安证券金融终端（本地导出）",
    "tongdaxin_terminal": "通达信金融终端（用户本地导出）",
}
OWNER_PURPOSES = ("display_history", "current_review", "historical_research")
OWNER_OPERATIONS = frozenset({"data_access", "local_storage", "current_review", "derived_output_display", "offline_research"})


def settings_path(config_dir: str | Path | None = None) -> Path | None:
    root = config_dir or os.environ.get("KRONOS_CONFIG_DIR")
    if config_dir is None:
        # Match account-scoped RuntimeConfigurationService without changing the
        # process-wide environment for other requests.
        from webui.services.user_context import active_root, current_user_id
        uid = current_user_id()
        if uid and uid != "legacy":
            active = active_root()
            base = os.environ.get("KRONOS_USER_DIR")
            root = active / "config" if active is not None else (
                Path(base) / "accounts" / uid / "config" if base else None
            )
    # Standalone research/maintenance scripts run outside the web process and
    # therefore do not always receive KRONOS_CONFIG_DIR.  Reuse the explicitly
    # saved runtime owner-confirmation file when it exists.  The project scope
    # is "个人账户（仅内部研究）": this opens only the owner's internal-research
    # gate, never commercial publication or redistribution.  This is a path
    # discovery fallback only: load_access_settings still validates the signed
    # shape, owner-confirmed mode, selected sources/purposes, and timestamps.
    if root is None:
        runtime_config = Path(__file__).resolve().parents[1] / "runtime" / "config"
        if (runtime_config / FILENAME).is_file():
            root = runtime_config
    return Path(root) / FILENAME if root else None


def load_access_settings(*, config_dir=None, path=None) -> dict[str, Any]:
    target = Path(path) if path is not None else settings_path(config_dir)
    default = {"version": VERSION, "mode": "documented", "confirmed_sources": []}
    if target is None:
        return default
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    except (OSError, UnicodeError, ValueError):
        return {**default, "mode": "invalid", "error": "SOURCE_ACCESS_CONFIG_INVALID"}
    try:
        if raw.get("version") != VERSION or raw.get("mode") not in {"documented", "owner_confirmed"}:
            raise ValueError("invalid mode/version")
        if raw["mode"] == "owner_confirmed":
            sources = raw["confirmed_sources"]
            purposes = raw["purposes"]
            if (not isinstance(sources, list) or not sources or len(sources) != len(set(sources))
                    or any(not isinstance(s, str) or s not in SOURCE_NAMES for s in sources)
                    or not isinstance(purposes, list) or not purposes
                    or any(not isinstance(p, str) or p not in OWNER_PURPOSES for p in purposes)
                    or len(purposes) != len(set(purposes))
                    or raw.get("confirmed") is not True):
                raise ValueError("invalid scope")
            for key in ("confirmed_by", "confirmed_at", "confirmation_id", "environment"):
                if not isinstance(raw.get(key), str) or not raw[key].strip():
                    raise ValueError("missing confirmation metadata")
            stamp = datetime.fromisoformat(raw["confirmed_at"])
            if stamp.tzinfo is None or stamp.utcoffset() is None:
                raise ValueError("confirmation must have timezone")
        return raw
    except (AttributeError, KeyError, TypeError, ValueError):
        return {**default, "mode": "invalid", "error": "SOURCE_ACCESS_CONFIG_INVALID"}


def save_access_settings(config_dir, payload, *, environment, actor="project_owner") -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("配置必须是对象")
    mode = payload.get("mode")
    if mode not in {"documented", "owner_confirmed"}:
        raise ValueError("请选择负责人确认或书面登记模式")
    saved = {"version": VERSION, "mode": mode, "confirmed_sources": []}
    if mode == "owner_confirmed":
        if payload.get("confirmed") is not True:
            raise ValueError("需要确认所选来源和用途已获相应本地使用授权")
        sources = payload.get("confirmed_sources")
        if (not isinstance(sources, list) or not sources
                or any(not isinstance(s, str) or s not in SOURCE_NAMES for s in sources)):
            raise ValueError("请选择有效的数据来源")
        purposes = payload.get("purposes", ["display_history", "current_review"])
        if (not isinstance(purposes, list) or not purposes
                or any(not isinstance(p, str) or p not in OWNER_PURPOSES for p in purposes)
                or len(purposes) != len(set(purposes))):
            raise ValueError("请选择有效且不重复的数据用途")
        if not isinstance(environment, str) or not environment.strip():
            raise ValueError("项目运行环境未登记")
        subject = payload.get("licensee_subject", "")
        if not isinstance(subject, str) or len(subject.strip()) > 256:
            raise ValueError("授权主体记录应为不超过256字的文字")
        saved.update(
            confirmed=True, confirmed_sources=list(dict.fromkeys(sources)),
            purposes=list(purposes), environment=environment,
            licensee_subject=subject.strip(), confirmed_by=actor,
            confirmed_at=datetime.now(timezone.utc).isoformat(), confirmation_id=uuid4().hex,
        )
    target = settings_path(config_dir)
    if target is None:
        raise ValueError("用户配置目录未设置")
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=target.parent,
                                         prefix="source-access-", suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(saved, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()
    return saved
