"""Robyn entry point for the WebUI runtime.

Robyn owns the HTTP runtime. All routes are implemented as native Robyn
handlers backed by shared services in ``webui.core``.
"""

from __future__ import annotations

import json
import mimetypes
import os
import re
import secrets
import sys
import threading
import time as monotonic_time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Mapping
from datetime import date, datetime, timezone
from urllib.parse import parse_qsl, unquote, unquote_plus

from jinja2 import Environment, FileSystemLoader, select_autoescape
from robyn import ALLOW_CORS, Headers, Request, Response, Robyn
from robyn.argument_parser import Config

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# 用点号形式而非 `from webui import core`:后者经由父包属性解析,测试里
# pop 掉 sys.modules["webui.core"] 重载时会拿到陈旧模块(其 CONFIGURATION_SERVICE
# 仍绑定真实用户目录),曾把测试占位 Token 写进真实 tushare_config.json。
import webui.core as webui_core
from webui.parent_watchdog import start_parent_watchdog
from webui.services.model_runtime import load_c6_pinned_model_payload, load_model_payload, loaded_model_info, run_prediction_payload
from webui.services import futures_service, quant_radar_service, star_orbit_service
from webui.services import license_service
from webui.services import eod_collection_control
from webui.services import stock_screener_service
from webui.services import intraday_forecast_journal
from webui.services.watchlist_service import WatchlistStorageError
from webui.services.c6_candidate_snapshot_service import CandidateSnapshotError
from webui.services.c6_request_auth import C6AuthenticationError
from webui.services.http_security import (
    api_auth_required,
    configured_cors_origins,
    proxy_mode_enabled,
    request_peer_is_local,
    remote_write_is_authorized,
    remote_write_route_is_authorized,
    request_origin_is_same_host,
)
from webui.services.user_context import user_scope
from webui.services.daily_forecast_preview_service import build_preview as build_daily_forecast_preview
from webui.services.daily_forecast_application_service import (
    run_formal_daily_forecast,
)
from webui.services.quick_review_llm_service import QUICK_REVIEW_LLM_SERVICE
from data_store import quant_radar_repo, star_orbit_repo
from analysis.c6_f3_evidence_summary import load_c6_f3_evidence_summary
from analysis.c6_research_summary import load_c6_research_summary


def _robyn_config() -> Config:
    config = Config()
    config.log_level = os.environ.get("ROBYN_LOG_LEVEL", "WARN")
    return config


app = Robyn(__file__, config=_robyn_config())
_CORS_ORIGINS = configured_cors_origins()
if _CORS_ORIGINS:
    ALLOW_CORS(app, _CORS_ORIGINS)

TEMPLATE_ENV = Environment(
    loader=FileSystemLoader(str(Path(__file__).resolve().parent / "templates")),
    autoescape=select_autoescape(("html", "xml")),
)

# 静态资源版本号(文件 mtime)：桌面页 HTML 走 no-store 始终最新，但其 ~250KB 的内联 JS 拆成
# /static/lumo_desktop_app.js 后用 ?v=<mtime> 做强缓存——内容不变则 WKWebView 复用已解析的脚本，
# 切换左侧菜单不再每次重新下载+解析整份 JS；文件一改 mtime 变化，URL 即自动失效。
_STATIC_DIR = Path(__file__).resolve().parent / "static"
_WATCHLIST_SAMPLE_AUDIT_LOCK = threading.Lock()
_WATCHLIST_SAMPLE_AUDIT_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_MARKET_INTELLIGENCE_REPAIR_LOCK = threading.Lock()
_MARKET_INTELLIGENCE_REPAIR_STATE: dict[str, Any] = {}


def _resolved_app_db_path() -> Path:
    """Use the same configured SQLite database as data_store readers/writers."""
    from data_store.connection import db_path

    return db_path()


def _asset_version(filename: str) -> str:
    try:
        return str(int((_STATIC_DIR / filename).stat().st_mtime))
    except OSError:
        return "0"


TEMPLATE_ENV.globals["asset_v"] = _asset_version
NATIVE_ROUTE_KEYS: set[tuple[str, str]] = set()
UI_ACTION_TRIGGER_CATALOG = [
    {"key": "single_review", "label": "个股研判", "group": "研判与样本"},
    {"key": "batch_review", "label": "自定义批量研判", "group": "研判与样本"},
    {"key": "watchlist_batch_review", "label": "自选批量研判", "group": "研判与样本"},
    {"key": "prediction_history", "label": "预测历史", "group": "研判与样本"},
    {"key": "watch_samples", "label": "批量生成样本", "group": "研判与样本"},
    {"key": "data_integrity", "label": "数据检查", "group": "数据获取"},
    {"key": "data_repair", "label": "数据修复", "group": "数据获取"},
    {"key": "dashboard_refresh", "label": "市场总览刷新", "group": "数据获取"},
    {"key": "watchlist_refresh", "label": "自选行情刷新", "group": "数据获取"},
    {"key": "policy_refresh", "label": "政策信息刷新", "group": "数据获取"},
    {"key": "flow_radar_refresh", "label": "资金流雷达刷新", "group": "数据获取"},
    {"key": "catalyst_refresh", "label": "隔夜催化刷新", "group": "数据获取"},
    {"key": "kline_refresh", "label": "K 线刷新", "group": "数据获取"},
    {"key": "research_chain", "label": "研判链查看", "group": "单股详情"},
    {"key": "fundamentals", "label": "基本面查看", "group": "单股详情"},
    {"key": "stock_report", "label": "个股报告", "group": "单股详情"},
    {"key": "platform_rating", "label": "平台观点查看", "group": "单股详情"},
    {"key": "logic_support", "label": "研判依据查看", "group": "单股详情"},
    {"key": "three_day_track", "label": "三日走势查看", "group": "单股详情"},
    {"key": "history_open", "label": "历史轨迹查看", "group": "单股详情"},
    {"key": "watchlist_freeze_manual", "label": "自选预测线补跑", "group": "手动触发"},
    {"key": "eod_manual", "label": "盘后行情补跑", "group": "手动触发"},
    {"key": "eod_scheduled", "label": "盘后定时采集", "group": "定时任务"},
    {"key": "watchlist_freeze_scheduled", "label": "自选定时冻结", "group": "定时任务"},
    {"key": "pattern_refresh", "label": "形态库刷新", "group": "数据获取"},
    {"key": "ai_brief", "label": "生成自选简报", "group": "研判与样本"},
    {"key": "ai_digest", "label": "生成自选日报", "group": "研判与样本"},
]
UI_ACTION_TRIGGER_KEYS = {item["key"] for item in UI_ACTION_TRIGGER_CATALOG}


@contextmanager
def _single_user_scope(request: Request):
    """Use the shared local data root; app login never selects a tenant.

    API decorators enforce remote credentials before entering this scope.
    """
    with user_scope("legacy", base_root=webui_core.USER_ROOT):
        yield {"id": "legacy", "username": "本机用户"}


def _native_route(method: str, route: str):
    def decorator(handler):
        normalized_method = method.upper()
        if route.startswith("/api/"):
            from functools import wraps

            @wraps(handler)
            def scoped(request, *args, **kwargs):
                peer = getattr(request, "ip_addr", None)
                local_peer = request_peer_is_local(peer, trust_proxy_mode=proxy_mode_enabled())
                # [AUDIT #27 FIX] Block DNS-rebinding on direct loopback requests by enforcing local Host header.
                if local_peer and not proxy_mode_enabled():
                    raw_host = str(request.headers.get("Host") or "").strip().lower()
                    if raw_host:
                        host_only = raw_host.split("]")[0].lstrip("[") if raw_host.startswith("[") else raw_host.split(":")[0]
                        if host_only not in {"127.0.0.1", "localhost", "::1"}:
                            return _json_response(
                                {"success": False, "error": "invalid_host_header"},
                                status_code=403,
                            )
                if normalized_method == "GET" and (not local_peer or api_auth_required()):
                    if not remote_write_is_authorized(
                        peer, request.headers.get("Authorization") or "",
                        force_remote=proxy_mode_enabled(),
                    ):
                        return _json_response(
                            {"success": False, "error": "remote_read_auth_required"},
                            status_code=401,
                        )
                with _single_user_scope(request):
                    return handler(request, *args, **kwargs)

            registered = scoped
        else:
            registered = handler
        app.add_route(normalized_method, route, registered)
        NATIVE_ROUTE_KEYS.add((normalized_method, route))
        return registered

    return decorator


def _native_get(route: str):
    return _native_route("GET", route)


def _native_post(route: str):
    from functools import wraps

    def decorate(handler):
        @wraps(handler)
        def guarded(request, *args, **kwargs):
            peer = getattr(request, "ip_addr", None)
            remote_peer = not request_peer_is_local(peer, trust_proxy_mode=proxy_mode_enabled())
            origin = request.headers.get("Origin")
            if origin and not request_origin_is_same_host(request.headers):
                return _json_response(
                    {"success": False, "error": "csrf_origin_rejected"}, status_code=403,
                )
            if not remote_write_route_is_authorized(
                route,
                peer,
                request.headers.get("Authorization") or "",
                force_remote=proxy_mode_enabled(),
            ):
                return _json_response(
                    {"success": False, "error": "remote_write_auth_required"},
                    status_code=401,
                )
            return handler(request, *args, **kwargs)

        return _native_route("POST", route)(guarded)

    return decorate


def _jvquant_individual_request(handler):
    """Paid fallback is opt-in and authenticated; background jobs never bind it."""
    from functools import wraps
    @wraps(handler)
    def wrapped(request, *args, **kwargs):
        if str(_query_value(request, "jvquant_fallback", "0")) != "1":
            return handler(request, *args, **kwargs)
        from webui.services.jvquant_fallback_service import JvQuantFallbackService, individual_scope
        from webui.services.user_context import tenant_root
        try:
            with _single_user_scope(request) as user:
                service = JvQuantFallbackService(tenant_root(webui_core.USER_ROOT, user["id"]) / "config")
                with individual_scope(service):
                    return handler(request, *args, **kwargs)
        except C6AuthenticationError as exc:
            return _c6_auth_error(exc)
        except (ValueError, OSError):
            return _json_response({"success": False, "error": "jvquant_configuration_or_storage_unavailable"}, status_code=503)
    return wrapped


def _safe_unquote_plus(value: Any) -> str:
    text = "" if value is None else str(value)
    try:
        return unquote_plus(text)
    except Exception:
        return text


def _iter_query_pairs(query_params: Any) -> list[tuple[str, str]]:
    if query_params is None:
        return []
    try:
        query_dict = query_params.to_dict()
    except AttributeError:
        query_dict = {}

    pairs: list[tuple[str, str]] = []
    for key, value in query_dict.items():
        decoded_key = _safe_unquote_plus(key)
        if isinstance(value, list):
            pairs.extend((decoded_key, _safe_unquote_plus(item)) for item in value)
        else:
            pairs.append((decoded_key, _safe_unquote_plus(value)))
    return pairs


def _raw_request_path(request: Request) -> str:
    path = getattr(getattr(request, "url", None), "path", "") or "/"
    return path if path.startswith("/") else f"/{path}"


def _split_path_query(path: str) -> tuple[str, list[tuple[str, str]]]:
    clean_path, separator, query_string = str(path or "/").partition("?")
    if not clean_path.startswith("/"):
        clean_path = f"/{clean_path}"
    query_pairs = parse_qsl(query_string, keep_blank_values=True) if separator else []
    return clean_path or "/", [(str(key), str(value)) for key, value in query_pairs]


def _request_query_pairs(request: Request) -> list[tuple[str, str]]:
    _path, path_pairs = _split_path_query(_raw_request_path(request))
    return path_pairs + _iter_query_pairs(request.query_params)


def _query_value(request: Request, name: str, default: Any = None) -> Any:
    for key, value in _request_query_pairs(request):
        if key == name:
            return value
    return default


def _path_param(request: Request, name: str, fallback: Any = None) -> str:
    value = fallback
    path_params = getattr(request, "path_params", None)
    if value is None and isinstance(path_params, dict):
        value = path_params.get(name)
    value = "" if value is None else str(value)
    raw = value.split("?", 1)[0]
    try:
        return unquote(raw)
    except Exception:
        return raw


def _stock_suite_history_selector_error(request: Request) -> str | None:
    """Validate explicit historical selectors before any live quote access.

    ``date`` and ``as_of`` used to be silently ignored by the v1 route, which
    made a historical request look like a current review.  Keep validation at
    the HTTP boundary so malformed or ambiguous selectors cannot reach either
    the quote provider or the suite cache.  A syntactically valid selector is
    handled by the explicit v2 historical contract; the caller decides whether
    that contract is enabled.
    """
    raw_date = str(_query_value(request, "date", "") or "").strip()
    raw_as_of = str(_query_value(request, "as_of", "") or "").strip()
    if raw_date and raw_as_of:
        return "conflicting_date_parameters"
    if raw_date:
        try:
            date.fromisoformat(raw_date)
        except ValueError:
            return "invalid_date"
    if raw_as_of:
        try:
            # ``as_of`` is a calendar selector for this endpoint.  Accept the
            # same ISO date form as ``date`` and reject timestamps that would
            # otherwise create an implicit timezone/cutoff policy.
            date.fromisoformat(raw_as_of)
        except ValueError:
            return "invalid_as_of"
    return None


def _request_json(request: Request) -> dict[str, Any]:
    body = _request_body(request)
    if isinstance(body, bytes):
        body = body.decode("utf-8", errors="replace")
    if not body:
        return {}
    try:
        payload = json.loads(str(body))
    except (TypeError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _json_response(payload: Any, status_code: int = 200,
                   headers: Mapping[str, str] | None = None) -> Response:
    safe_payload = webui_core._json_safe(payload)
    response_headers = {"Content-Type": "application/json; charset=utf-8"}
    if headers:
        response_headers.update({str(key): str(value) for key, value in headers.items()})
    return Response(
        status_code=status_code,
        headers=Headers(response_headers),
        description=json.dumps(safe_payload, ensure_ascii=False, default=str),
    )


def _stock_universe_rejection_response(code: Any, name: Any = "") -> Response | None:
    """Fail stock research endpoints closed outside the current main-board pool."""
    from data_store.stock_universe import (
        CURRENT_STOCK_UNIVERSE,
        CURRENT_STOCK_UNIVERSE_LABEL,
        current_stock_universe_rejection,
        normalize_stock_code,
    )

    normalized = normalize_stock_code(code)
    if not normalized:
        return _json_response({"error": "Invalid stock code"}, status_code=400)
    reason = current_stock_universe_rejection(normalized, name)
    if not reason:
        return None
    return _json_response({
        "success": False,
        "error": "暂无此股票信息（非沪深主板或 ST）",
        "reason_code": "outside_current_stock_universe",
        "universe_reason": reason,
        "stock_universe": CURRENT_STOCK_UNIVERSE,
        "stock_universe_label": CURRENT_STOCK_UNIVERSE_LABEL,
    }, status_code=422)


_C6_DAILY_EVIDENCE_RESOLVER = None


def _c6_auth_error(exc: C6AuthenticationError) -> Response:
    """Compatibility response for service-level legacy credential errors."""
    return _json_response({"success": False, "error": exc.code}, status_code=401)


def _text_response(text: str, status_code: int = 200, content_type: str = "text/plain; charset=utf-8") -> Response:
    return Response(
        status_code=status_code,
        headers=Headers({"Content-Type": content_type}),
        description=text,
    )


def _html_response(html: str, status_code: int = 200) -> Response:
    return _text_response(html, status_code=status_code, content_type="text/html; charset=utf-8")


def _render_template(template_name: str, **context: Any) -> Response:
    html = TEMPLATE_ENV.get_template(template_name).render(**context)
    # 应用外壳页面禁用缓存：Tauri 用 WKWebView，桌面页 URL 固定为 http://127.0.0.1:7070/desktop，
    # 不加 no-store 时升级新构建后 WKWebView 会回放旧构建的缓存页
    # （曾导致已改为 ${analysts.length} 的源码仍持续显示「投资人评审团（51）」）。
    return Response(
        status_code=200,
        headers=Headers({
            "Content-Type": "text/html; charset=utf-8",
            "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
            "Pragma": "no-cache",
            "Expires": "0",
        }),
        description=html,
    )


def _safe_child_path(root: Path, relative_path: str) -> Path | None:
    root_path = root.resolve()
    candidate = (root_path / str(relative_path).replace("\\", "/")).resolve()
    try:
        candidate.relative_to(root_path)
    except ValueError:
        return None
    return candidate if candidate.is_file() else None


def _file_response(path: Path | None, cache_immutable: bool = False, attachment: bool = False) -> Response:
    if path is None:
        return _text_response("Not Found", status_code=404)
    content_type = mimetypes.guess_type(path.name)[0]
    if content_type is None:
        # .md 在多数环境 guess 不出 → 曾以 application/octet-stream 直出,WKWebView
        # 猜编码把中文渲成乱码;显式给 markdown 类型,其余未知类型保持二进制。
        content_type = "text/markdown" if path.suffix.lower() in (".md", ".markdown") else "application/octet-stream"
    if content_type.startswith("text/") or content_type == "application/json":
        content_type += "; charset=utf-8"
    headers: dict[str, str] = {"Content-Type": content_type}
    if attachment:
        headers["Content-Disposition"] = f'attachment; filename="{path.name}"'
    if cache_immutable:
        # 带 ?v=<版本> 的静态资源按内容版本强缓存：版本不变即永久命中(不再下载/重解析)，
        # 版本变化(文件 mtime 改变)即换 URL 自动失效。仅作用于显式带版本号的请求，
        # 无版本号的旧资源维持原有(无显式缓存头)行为，避免误缓存正在迭代的 CSS。
        headers["Cache-Control"] = "public, max-age=31536000, immutable"
    return Response(
        status_code=200,
        headers=Headers(headers),
        description=path.read_bytes(),
    )


def _request_body(request: Request) -> bytes | str:
    body = getattr(request, "body", b"")
    if body is None:
        return b""
    return body


def _env_int(name: str, default: int) -> int:
    try:
        return max(1, int(os.environ.get(name, default)))
    except (TypeError, ValueError):
        return default


def _env_enabled(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes", "on"}


# ---------------------------------------------------------------------------
# 设备验证门禁：打包态(或 KRONOS_LICENSE_REQUIRED=1)下，激活通过前拦截全部功能。
# 老启动器 lumo_modern_gui 的验证从未接入 Tauri 打包链，这里在 HTTP 层补上：
# 页面 302 → /activate，API 403，激活面(激活页/授权API/静态资源)放行。
#
# [已按需求注释关闭] 2026-09-11
# 桌面端不再做设备验证，本钩子直接放行；开关侧 webui/services/license_service.py
# 的 license_required() 也一并返回 False。恢复时需把两处一起还原
# (取消下面 _license_gate 的注释，并还原 license_required())。
# 注意: /activate 页面与 /api/license/* 接口保留不动，激活能力仍可用，
# 只是不再强制拦截。
# ---------------------------------------------------------------------------

_LICENSE_ALLOWED_PREFIXES = ("/api/license/", "/static/", "/assets/")
_LICENSE_ALLOWED_PATHS = {"/activate", "/favicon.ico"}


def _license_path_allowed(path: str) -> bool:
    return path in _LICENSE_ALLOWED_PATHS or path.startswith(_LICENSE_ALLOWED_PREFIXES)


@app.before_request()
def _license_gate(request: Request):
    # --- 原门禁拦截逻辑(注释保留, 恢复时取消注释) ---
    # if not license_service.license_required():
    #     return request
    # path, _query = _split_path_query(_raw_request_path(request))
    # method = str(getattr(request, "method", "GET") or "GET").upper()
    # if method == "OPTIONS" or _license_path_allowed(path):
    #     return request
    # if license_service.is_activated():
    #     return request
    # if path.startswith("/api/"):
    #     return _json_response(
    #         {"error": "license_required", "message": "设备未激活授权，请先完成设备验证"},
    #         status_code=403,
    #     )
    # return Response(
    #     status_code=302,
    #     headers=Headers({"Location": "/activate"}),
    #     description="",
    # )

    # 桌面端设备验证已关闭: 一律放行
    return request


@_native_get("/activate")
def activate_page(request: Request) -> Response:
    return _render_template("activation.html", status=license_service.activation_status())


@_native_get("/api/license/status")
def api_license_status(request: Request) -> Response:
    return _json_response(license_service.activation_status())


@_native_post("/api/license/activate")
def api_license_activate(request: Request) -> Response:
    body = _request_json(request)
    ok, message = license_service.activate(body.get("license_code", ""))
    payload: dict[str, Any] = {"success": ok, "message": message}
    if ok:
        payload["status"] = license_service.activation_status()
    return _json_response(payload, status_code=200 if ok else 400)


def _model_status_payload() -> dict[str, Any]:
    disabled = os.environ.get("KRONOS_DISABLE_TORCH", "0").lower() in {"1", "true", "yes"}
    bundle_mode = os.environ.get("KRONOS_BACKEND_BUNDLE_MODE", "source")
    if not webui_core.MODEL_AVAILABLE:
        message = "Kronos model library not available, please install related dependencies"
        if disabled:
            message = "当前桌面 lite 包未内置 Kronos/PyTorch 推理依赖，请使用 full backend 构建或源码环境载入模型"
        return {
            "available": False,
            "loaded": False,
            "message": message,
            "bundle_mode": bundle_mode,
            "torch_disabled": disabled,
        }
    if webui_core.predictor is None:
        return {
            "available": True,
            "loaded": False,
            "message": "Kronos model available but not loaded",
            "bundle_mode": bundle_mode,
            "torch_disabled": disabled,
        }
    return {
        "available": True,
        "loaded": True,
        "message": "Kronos model loaded and available",
        "bundle_mode": bundle_mode,
        "torch_disabled": disabled,
        "current_model": loaded_model_info(webui_core.predictor),
    }


def _dataframe_info(df: Any) -> dict[str, Any]:
    def detect_timeframe() -> str:
        if len(df) < 2 or "timestamps" not in df.columns:
            return "Unknown"

        time_diffs = [
            df["timestamps"].iloc[index] - df["timestamps"].iloc[index - 1]
            for index in range(1, min(10, len(df)))
        ]
        if not time_diffs:
            return "Unknown"

        avg_diff = sum(time_diffs, webui_core.pd.Timedelta(0)) / len(time_diffs)
        if avg_diff < webui_core.pd.Timedelta(minutes=1):
            return f"{avg_diff.total_seconds():.0f} seconds"
        if avg_diff < webui_core.pd.Timedelta(hours=1):
            return f"{avg_diff.total_seconds() / 60:.0f} minutes"
        if avg_diff < webui_core.pd.Timedelta(days=1):
            return f"{avg_diff.total_seconds() / 3600:.0f} hours"
        return f"{avg_diff.days} days"

    return {
        "rows": len(df),
        "columns": list(df.columns),
        "start_date": df["timestamps"].min().isoformat() if "timestamps" in df.columns else "N/A",
        "end_date": df["timestamps"].max().isoformat() if "timestamps" in df.columns else "N/A",
        "price_range": {
            "min": float(df[["open", "high", "low", "close"]].min().min()),
            "max": float(df[["open", "high", "low", "close"]].max().max()),
        },
        "prediction_columns": ["open", "high", "low", "close"] + (["volume"] if "volume" in df.columns else []),
        "timeframe": detect_timeframe(),
    }


@_native_get("/")
def index(request: Request) -> Response:
    return _render_template(
        "stock_analysis_home.html",
        desktop_mode=webui_core.desktop_mode_enabled(),
        desktop_embed=str(_query_value(request, "desktop_embed", "")).strip() == "1",
    )


@_native_get("/prediction")
def prediction_console(request: Request) -> Response:
    return _render_template("index.html")


@_native_get("/research/c6")
def c6_research_page(request: Request) -> Response:
    return _render_template("c6_research.html")


@_native_get("/api/c6/research-summary")
def c6_research_summary(request: Request) -> Response:
    try:
        payload = load_c6_research_summary(webui_core.PROJECT_ROOT_PATH)
    except FileNotFoundError:
        return _json_response(
            {"success": False, "error": "c6_research_summary_unavailable"},
            status_code=503,
        )
    except json.JSONDecodeError:
        return _json_response(
            {"success": False, "error": "c6_research_summary_invalid_json"},
            status_code=503,
        )
    except OSError:
        # Do not reflect host/container filesystem paths to the browser.
        return _json_response(
            {"success": False, "error": "c6_research_summary_unavailable"},
            status_code=503,
        )
    except ValueError as exc:
        # The summary reader emits stable integrity/schema/contract codes. Keep
        # those useful for diagnosis while preventing arbitrary exception text
        # from becoming a filesystem or implementation detail disclosure.
        code = str(exc)
        allowed_codes = {
            "c6_research_summary_integrity_mismatch",
            "c6_research_summary_schema_unsupported",
            "c6_research_summary_effect_status_invalid",
            "c6_research_summary_horizons_invalid",
            "c6_research_summary_denominator_invalid",
        }
        error = code if code in allowed_codes else "c6_research_summary_invalid"
        return _json_response({"success": False, "error": error}, status_code=503)
    return _json_response(payload)


@_native_get("/api/c6/f3-evidence-summary")
def c6_f3_evidence_summary(request: Request) -> Response:
    try:
        payload = load_c6_f3_evidence_summary(webui_core.PROJECT_ROOT_PATH)
    except FileNotFoundError:
        return _json_response(
            {"success": False, "error": "c6_f3_evidence_summary_unavailable"},
            status_code=503,
        )
    except json.JSONDecodeError:
        return _json_response(
            {"success": False, "error": "c6_f3_evidence_summary_invalid_json"},
            status_code=503,
        )
    except OSError:
        return _json_response(
            {"success": False, "error": "c6_f3_evidence_summary_unavailable"},
            status_code=503,
        )
    except ValueError as exc:
        allowed_codes = {
            "c6_f3_evidence_summary_integrity_mismatch",
            "c6_f3_evidence_summary_schema_unsupported",
            "c6_f3_evidence_summary_contract_invalid",
        }
        code = str(exc)
        error = code if code in allowed_codes else "c6_f3_evidence_summary_invalid"
        return _json_response({"success": False, "error": error}, status_code=503)
    return _json_response(payload)


@_native_post("/api/c6/model/load")
def c6_load_model(request: Request) -> Response:
    """Load the local research model; remote writes still require proxy credentials."""
    with _single_user_scope(request):
        body = _request_json(request)
        if body.get("model_key") != "kronos-mini" or body.get("device", "cpu") != "cpu":
            return _json_response({"success": False, "error": "c6_model_profile_unsupported"}, status_code=422)
        payload, status_code = load_c6_pinned_model_payload(
            {"model_key": "kronos-mini", "device": "cpu"},
            webui_core._model_runtime_context(),
        )
        return _json_response(payload, status_code=status_code)


@_native_post("/api/c6/candidate-snapshots")
def c6_candidate_snapshot_save(request: Request) -> Response:
    """Persist a completed candidate query as an immutable, account-scoped snapshot."""
    body = _request_body(request)
    size = len(body.encode("utf-8")) if isinstance(body, str) else len(body or b"")
    if size > 16 * 1024 * 1024:
        return _json_response({"success": False, "error": "request_too_large"}, status_code=413)
    try:
        with _single_user_scope(request):
            payload = _request_json(request)
            result = webui_core.C6_CANDIDATE_SNAPSHOT_SERVICE.save_query(payload)
    except CandidateSnapshotError as exc:
        return _json_response({"success": False, "error": exc.code}, status_code=exc.status_code)
    return _json_response({"success": True, "snapshot": result}, status_code=201)


@_native_get("/api/c6/candidate-snapshots")
def c6_candidate_snapshot_list(request: Request) -> Response:
    limit = webui_core._safe_int(_query_value(request, "limit"), 50, minimum=1, maximum=200) or 50
    try:
        with _single_user_scope(request):
            result = webui_core.C6_CANDIDATE_SNAPSHOT_SERVICE.list_queries(limit=limit)
    except CandidateSnapshotError as exc:
        return _json_response({"success": False, "error": exc.code}, status_code=exc.status_code)
    return _json_response({"success": True, **result})


@_native_get("/api/c6/candidate-snapshots/:query_id")
def c6_candidate_snapshot_get(request: Request) -> Response:
    query_id = _path_param(request, "query_id")
    try:
        with _single_user_scope(request):
            result = webui_core.C6_CANDIDATE_SNAPSHOT_SERVICE.get_query(query_id)
    except CandidateSnapshotError as exc:
        return _json_response({"success": False, "error": exc.code}, status_code=exc.status_code)
    return _json_response({"success": True, "snapshot": result})


def _knowledge_graph_dispatch(request: Request, method: str) -> Response:
    from webui.services.knowledge_graph_application_service import dispatch
    path, _ = _split_path_query(_raw_request_path(request))
    if path == "/api/research/knowledge":
        path += "/"
    body = _request_body(request) or b""
    if isinstance(body, str):
        body = body.encode("utf-8")
    headers = {}
    for name in ("authorization", "content-type"):
        value = request.headers.get(name)
        if value:
            headers[name] = value
    try:
        status, response_headers, payload = dispatch(
            root=webui_core.USER_ROOT, token=os.environ.get("LUMO_RESEARCH_TOKEN", ""),
            semantic=os.environ.get("LUMO_RESEARCH_ENABLE_LOCAL_SEMANTIC_INDEX", "0") == "1",
            method=method, path=path, query=_request_query_pairs(request), headers=headers, body=body,
        )
    except Exception:
        return _json_response({"error": "knowledge_graph_service_unavailable"}, status_code=503)
    return Response(status_code=status, headers=Headers(response_headers), description=payload)


@_native_get("/api/research/knowledge")
@_native_get("/api/research/knowledge/*path")
def knowledge_graph_get(request: Request, path=None) -> Response:
    return _knowledge_graph_dispatch(request, "GET")


@_native_post("/api/research/knowledge/*path")
def knowledge_graph_post(request: Request, path=None) -> Response:
    return _knowledge_graph_dispatch(request, "POST")


def _desktop_response(page: str = "features") -> Response:
    page = webui_core.resolve_desktop_page(page)
    if page not in webui_core.DESKTOP_PAGES:
        return _text_response("Not Found", status_code=404)
    return _render_template(
        "desktop.html",
        research_dashboard_url="/api/research/knowledge",
        pages=webui_core.DESKTOP_PAGES,
        active_page=page,
        page_title=webui_core.DESKTOP_PAGES[page]["title"],
        page_subtitle=webui_core.DESKTOP_PAGES[page]["subtitle"],
        desktop_mode=webui_core.desktop_mode_enabled(),
    )


@_native_get("/desktop")
def desktop_home(request: Request) -> Response:
    return _desktop_response("features")


@_native_get("/desktop/:page")
def desktop_page(request: Request, page=None) -> Response:
    return _desktop_response(_path_param(request, "page", page))


@_native_get("/static/*filename")
def static_asset(request: Request, filename=None) -> Response:
    relative = _path_param(request, "filename", filename)
    path = _safe_child_path(webui_core.PROJECT_ROOT / "webui" / "static", relative)
    # 仅当 URL 带 ?v=<版本> 时启用强缓存(版本即缓存键)；裸 URL 维持原行为。
    versioned = bool(_query_value(request, "v", ""))
    return _file_response(path, cache_immutable=versioned)


@_native_get("/figures/*filename")
def figures(request: Request, filename=None) -> Response:
    relative = _path_param(request, "filename", filename)
    return _file_response(_safe_child_path(webui_core.PROJECT_ROOT / "figures", relative))


@_native_get("/assets/*filename")
def assets(request: Request, filename=None) -> Response:
    relative = _path_param(request, "filename", filename)
    return _file_response(_safe_child_path(webui_core.PROJECT_ROOT / "assets", relative))


@_native_get("/favicon.ico")
def favicon(request: Request) -> Response:
    return _file_response(_safe_child_path(webui_core.PROJECT_ROOT / "assets", "lumo_ai_stock.ico"))


@_native_get("/particles")
def particles(request: Request) -> Response:
    path = webui_core.PROJECT_ROOT / "webui" / "templates" / "market_particles.html"
    return _file_response(path if path.is_file() else None)


@_native_get("/analysis-reports/*subpath")
def analysis_report(request: Request, subpath=None) -> Response:
    safe_path = _path_param(request, "subpath", subpath).replace("\\", "/")
    root_key, _separator, filename = safe_path.partition("/")
    directory = webui_core.REPORT_DIRS.get(root_key)
    if not directory or not filename:
        return _text_response("Not Found", status_code=404)
    return _file_response(_safe_child_path(directory, filename), attachment=filename.lower().endswith((".xlsx", ".xls")))


@_native_get("/api/data-files")
def get_data_files(request: Request) -> Response:
    return _json_response(webui_core.load_data_files())


@_native_post("/api/load-data")
def load_data(request: Request) -> Response:
    try:
        data = _request_json(request)
        file_path = data.get("file_path")
        if not file_path:
            return _json_response({"error": "File path cannot be empty"}, status_code=400)

        df, error = webui_core.load_data_file(file_path)
        if error:
            return _json_response({"error": error}, status_code=400)

        return _json_response(
            {
                "success": True,
                "data_info": _dataframe_info(df),
                "message": f"Successfully loaded data, total {len(df)} rows",
            }
        )
    except Exception as exc:
        return _json_response({"error": f"Failed to load data: {exc}"}, status_code=500)


@_native_post("/api/predict")
def predict(request: Request) -> Response:
    payload, status_code = run_prediction_payload(
        _request_json(request),
        webui_core._model_runtime_context(),
    )
    return _json_response(payload, status_code=status_code)


@_native_post("/api/load-model")
def load_model(request: Request) -> Response:
    payload, status_code = load_model_payload(
        _request_json(request),
        webui_core._model_runtime_context(),
    )
    return _json_response(payload, status_code=status_code)


@_native_get("/api/available-models")
def get_available_models(request: Request) -> Response:
    return _json_response(
        {
            "models": webui_core.AVAILABLE_MODELS,
            "model_available": webui_core.MODEL_AVAILABLE,
        }
    )


@_native_get("/api/model-status")
def get_model_status(request: Request) -> Response:
    return _json_response(_model_status_payload())


@_native_get("/api/settings")
def get_settings(request: Request) -> Response:
    response = _json_response(webui_core.CONFIGURATION_SERVICE.settings_payload())
    response.headers["Cache-Control"] = "no-store"
    return response


@_native_post("/api/settings/llm")
def save_llm_settings(request: Request) -> Response:
    return _json_response(webui_core.CONFIGURATION_SERVICE.save_llm_settings(_request_json(request)))


@_native_post("/api/settings/tushare")
def save_tushare_settings(request: Request) -> Response:
    return _json_response(webui_core.CONFIGURATION_SERVICE.save_tushare_settings(_request_json(request)))


@_native_post("/api/settings/data-sources")
def save_data_source_preferences(request: Request) -> Response:
    try:
        response = _json_response(
            webui_core.CONFIGURATION_SERVICE.save_data_source_preferences(_request_json(request))
        )
    except ValueError as exc:
        response = _json_response({"success": False, "error": str(exc)}, status_code=400)
    except OSError:
        response = _json_response(
            {"success": False, "error": "数据源优先级配置保存失败，请检查配置目录。"},
            status_code=503,
        )
    response.headers["Cache-Control"] = "no-store"
    return response


@_native_get("/api/settings/source-access")
def get_source_access_settings(request: Request) -> Response:
    response = _json_response(webui_core.CONFIGURATION_SERVICE.source_access_payload())
    response.headers["Cache-Control"] = "no-store"
    return response


@_native_post("/api/settings/source-access")
def save_source_access_settings(request: Request) -> Response:
    try:
        response = _json_response(
            webui_core.CONFIGURATION_SERVICE.save_source_access_settings(_request_json(request))
        )
    except ValueError as exc:
        response = _json_response({"success": False, "error": str(exc)}, status_code=400)
    except OSError:
        response = _json_response(
            {"success": False, "error": "数据源访问配置保存失败，请检查配置目录。"},
            status_code=503,
        )
    response.headers["Cache-Control"] = "no-store"
    return response


@_native_get("/api/implementation-status")
def get_implementation_status(request: Request) -> Response:
    from webui.services.implementation_status import implementation_status

    return _json_response(implementation_status())


def _jvquant_settings_response(request: Request, *, save: bool = False) -> Response:
    from webui.services.jvquant_settings_service import JvQuantSettingsService
    from webui.services.user_context import tenant_root
    try:
        with _single_user_scope(request) as user:
            service = JvQuantSettingsService(tenant_root(webui_core.USER_ROOT, user["id"]) / "config")
            settings = service.save(_request_json(request)) if save else service.public()
            response = _json_response({"success": True, "settings": settings})
    except C6AuthenticationError as exc:
        return _c6_auth_error(exc)
    except ValueError:
        response = _json_response({"success": False, "error": "jvquant_settings_invalid"}, status_code=400)
    except OSError:
        response = _json_response({"success": False, "error": "jvquant_settings_storage_unavailable"}, status_code=503)
    response.headers["Cache-Control"] = "no-store"
    return response


@_native_get("/api/settings/jvquant")
def get_jvquant_settings(request: Request) -> Response:
    return _jvquant_settings_response(request)


@_native_post("/api/settings/jvquant")
def save_jvquant_settings(request: Request) -> Response:
    return _jvquant_settings_response(request, save=True)


@_native_get("/api/stock-dashboard")
def get_stock_dashboard(request: Request) -> Response:
    refresh_market = str(_query_value(request, "refresh", "") or "").lower() in {"1", "true", "yes"}
    include_jobs = str(_query_value(request, "include_jobs", "1") or "").lower() not in {"0", "false", "no"}
    if include_jobs:
        market_dashboard = webui_core._build_market_dashboard(force_market_refresh=refresh_market)
    else:
        service = webui_core.MARKET_INTELLIGENCE_SERVICE
        snapshot = service.cached_snapshot()
        payload = snapshot.get("payload") if isinstance(snapshot, dict) else None
        age = snapshot.get("age_seconds") if isinstance(snapshot, dict) else None
        ttl = snapshot.get("ttl_seconds") if isinstance(snapshot, dict) else None
        fresh = payload is not None and isinstance(age, (int, float)) and isinstance(ttl, (int, float)) and age < ttl
        refresh_state = None
        if refresh_market or not fresh:
            refresh_state = _start_market_intelligence_refresh(manual=refresh_market)
        market_dashboard = webui_core._build_market_dashboard(
            intelligence_snapshot=payload if isinstance(payload, dict) else _empty_market_intelligence_payload(),
        )
        if refresh_state is not None:
            market_dashboard["intelligence_refresh_state"] = {
                "state": refresh_state.get("state", "running"),
                "job_id": refresh_state.get("job_id"),
                "message": refresh_state.get("message") or "市场资讯正在后台刷新。",
            }
    dashboard = {
        "generated_at": webui_core.datetime.datetime.now().isoformat(),
        "market": market_dashboard,
        "opportunity": webui_core._load_latest_opportunities(),
        "batch": webui_core._load_batch_summary(),
        "reports": webui_core._load_report_history(),
        "modules": webui_core._module_health(),
        "model": {
            "library_available": webui_core.MODEL_AVAILABLE,
            "loaded": webui_core.predictor is not None,
            "available_models": webui_core.AVAILABLE_MODELS,
        },
        "settings": webui_core.CONFIGURATION_SERVICE.settings_payload(),
        "jobs": webui_core._get_job_summary_snapshot() if include_jobs else None,
    }
    return _json_response(dashboard)


@_native_get("/api/official-policy-feed")
def get_official_policy_feed(request: Request) -> Response:
    force_refresh = str(_query_value(request, "refresh", "") or "").lower() in {"1", "true", "yes"}
    return _json_response(webui_core.OFFICIAL_POLICY_SERVICE.load(force_refresh=force_refresh))


@_native_get("/api/market-cloud")
def get_market_cloud(request: Request) -> Response:
    refresh_market = str(_query_value(request, "refresh", "") or "").lower() in {"1", "true", "yes"}
    limit = webui_core._safe_int(_query_value(request, "limit"), 5000, minimum=100, maximum=6000) or 5000
    trade_date = _query_value(request, "date", "")
    return _json_response(webui_core._market_cloud_payload(
        force_refresh=refresh_market,
        limit=limit,
        trade_date=trade_date,
    ))


@_native_get("/api/stock-kline/:stock_code")
@_jvquant_individual_request
def get_stock_kline(request: Request, stock_code=None) -> Response:
    requested_purpose = _query_value(request, "purpose", "")
    payload, error = webui_core._get_stock_kline_payload(
        _path_param(request, "stock_code", stock_code),
        period=_query_value(request, "period", "daily"),
        limit=_query_value(request, "limit", 120),
        enforce_research_universe=False,
        as_of=_query_value(request, "as_of", "") or None,
        purpose=(
            "verified_target_outcome" if requested_purpose == "verified_target_outcome"
            else "display_history" if requested_purpose == "three_day_forecast"
            else "historical_research" if requested_purpose == "historical_research"
            else None
        ),
        target_date=_query_value(request, "target_date", "") or None,
        prefer_adjusted=(
            requested_purpose == "three_day_forecast"
            and _query_value(request, "prefer_adjusted", "") == "1"
        ),
    )
    if error:
        return _json_response({"error": error}, status_code=400)
    return _json_response({"success": True, "data": payload})


@_native_post("/api/data/ensure")
def ensure_data_range(request: Request) -> Response:
    """Queue an explicit W0-gated daily OHLCV coverage/ensure request."""
    from webui.services.data_ensure_jobs import DataEnsureRequestError, submit_data_ensure

    try:
        with _single_user_scope(request):
            result, status_code = submit_data_ensure(webui_core.JOB_SERVICE, _request_json(request))
    except DataEnsureRequestError as exc:
        return _json_response(
            {"success": False, "error": exc.message, "reason_code": exc.code},
            status_code=exc.status_code,
        )
    job = result["job"]
    return _json_response(
        {
            "success": True,
            "job_id": job["id"],
            "status": job["status"],
            "reused": result["reused"],
            "status_url": f"/api/data/jobs/{job['id']}",
        },
        status_code=status_code,
    )


@_native_get("/api/data/jobs/:job_id")
def get_data_ensure_job(request: Request, job_id=None) -> Response:
    try:
        with _single_user_scope(request):
            job = webui_core._get_job_snapshot(_path_param(request, "job_id", job_id))
    except C6AuthenticationError as exc:
        return _c6_auth_error(exc)
    if not job or job.get("type") != "data_ensure":
        return _json_response(
            {"success": False, "error": "数据补齐任务不存在", "reason_code": "job_not_found"},
            status_code=404,
        )
    result = job.get("result") or {}
    return _json_response(
        {
            "success": True,
            "job_id": job["id"],
            "status": job["status"],
            "created_at": job.get("created_at"),
            "updated_at": job.get("updated_at"),
            "progress": job.get("progress"),
            "request": {
                key: (job.get("params") or {}).get(key)
                for key in ("dataset", "instrument", "start", "end", "frequency", "purpose")
            },
            "result": result,
            "error": job.get("error"),
            "real_order_sent": False,
        }
    )


def _daily_forecast_error_payload(
    code: str,
    *,
    message: str | None = None,
    reason_codes: list[str] | None = None,
    data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return one stable error envelope for the legacy-compatible review API."""
    safe_code = str(code or "daily_forecast_unavailable")
    safe_reasons = [item for item in (reason_codes or []) if isinstance(item, str)]
    return {
        "success": False,
        "data": data,
        "error": {
            "code": safe_code,
            "message": str(message or safe_code),
            "reason_codes": safe_reasons,
        },
    }


@_native_post("/api/daily-forecast")
def daily_forecast_create(request: Request) -> Response:
    from webui.services.review_orchestration_service import ReviewRequestError
    if len(_request_body(request) or b"") > 65536:
        return _json_response({"success": False, "error": "request_too_large"}, status_code=413)
    try:
        with _single_user_scope(request):
            review_request = _request_json(request)
            scope_error = _stock_universe_rejection_response(review_request.get("code"))
            if scope_error:
                return scope_error
            result = webui_core.run_daily_forecast_review(review_request)
    except C6AuthenticationError as exc:
        return _c6_auth_error(exc)
    except ReviewRequestError as exc:
        return _json_response(
            _daily_forecast_error_payload(exc.code, message=exc.message), status_code=400
        )
    if result.get("success") is True:
        return _json_response({"success": True, "data": result}, status_code=200)
    reason_codes = result.get("reason_codes")
    error_code = result.get("gate_state") or result.get("validation_status") or "daily_forecast_unavailable"
    return _json_response(
        _daily_forecast_error_payload(
            error_code,
            message="日线研判未形成可用归档",
            reason_codes=reason_codes if isinstance(reason_codes, list) else [],
            data=result,
        ),
        status_code=503,
    )


def _run_daily_forecast_archive_evaluation(job_id: str, params: dict[str, Any]) -> None:
    """Run the bounded, read-only archive review outside the request thread."""
    jobs = webui_core.JOB_SERVICE
    try:
        from webui.services.paths import results_dir
        from data_store.daily_forecast_repo import DailyForecastRepository
        from webui.services.daily_forecast_evaluation_service import evaluate_account_archive

        def progress(update):
            jobs.update(job_id, progress={
                "kind": "daily_forecast_archive_evaluation",
                "phase": str(update.get("phase") or "working"),
                "completed": update.get("completed"),
                "total": update.get("total"),
                "selected_limit": update.get("selected_limit", 1000),
                "selected_so_far": update.get("selected_so_far", 0),
            })

        result = evaluate_account_archive(
            DailyForecastRepository(results_dir()),
            limit=int(params.get("limit", 1000)), on_progress=progress,
        )
        jobs.update(job_id, status="finished", result=result,
                    finished_at=webui_core.datetime.datetime.now().isoformat(),
                    progress={"kind": "daily_forecast_archive_evaluation",
                              "phase": "completed",
                              "completed": result.get("archive_scope", {}).get("total_validated_forecasts", 0),
                              "total": result.get("archive_scope", {}).get("total_validated_forecasts", 0),
                              "selected_limit": params.get("limit", 1000),
                              "selected_so_far": result.get("archive_scope", {}).get("evaluated_forecasts", 0)})
    except Exception as exc:
        webui_core.logger.exception("Daily forecast archive evaluation failed")
        jobs.update(job_id, status="failed", error=f"{type(exc).__name__}: {exc}",
                    finished_at=webui_core.datetime.datetime.now().isoformat(),
                    progress={"kind": "daily_forecast_archive_evaluation", "phase": "failed"})


@_native_get("/api/daily-forecast/evaluation")
def evaluate_daily_forecast_archive(request: Request) -> Response:
    """Queue one de-duplicated read-only archive evaluation for the local scope."""
    try:
        job, created = webui_core.JOB_SERVICE.start_active_idempotent(
            "daily_forecast_archive_evaluation", {"limit": 1000},
            _run_daily_forecast_archive_evaluation,
        )
    except (OSError, ValueError, RuntimeError) as exc:
        response = _json_response({"success": False, "status": "not_confirmed",
                                   "error": str(exc)}, status_code=503)
        response.headers["Cache-Control"] = "no-store"
        return response
    response = _json_response({
        "success": True, "status": job.get("status"), "job_id": job.get("id"),
        "already_running": not created,
        "progress": job.get("progress"),
        "result": job.get("result") if job.get("status") == "completed" else None,
        "error": job.get("error") if job.get("status") == "failed" else None,
    }, status_code=202 if job.get("status") in {"queued", "running"} else 200)
    response.headers["Cache-Control"] = "no-store"
    return response

@_native_get("/api/daily-forecast/target-history")
def daily_forecast_target_history(request: Request) -> Response:
    """Return compact frozen forecasts for the requested target sessions."""
    code = str(_query_value(request, "code", "") or "").strip()
    scope_error = _stock_universe_rejection_response(code)
    if scope_error:
        return scope_error
    raw_dates = str(_query_value(request, "target_dates", "") or "")
    target_dates = [item.strip() for item in raw_dates.split(",") if item.strip()]
    if not 1 <= len(target_dates) <= 6:
        return _json_response({"success": False, "error": "daily_forecast_target_dates_invalid"},
                              status_code=400)
    try:
        with _single_user_scope(request):
            from webui.services.paths import results_dir
            from data_store.daily_forecast_repo import DailyForecastRepository

            result = DailyForecastRepository(results_dir()).target_forecasts(code, target_dates)
    except C6AuthenticationError as exc:
        response = _c6_auth_error(exc)
        response.headers["Cache-Control"] = "no-store"
        return response
    except (OSError, ValueError) as exc:
        response = _json_response({"success": False, "status": "not_confirmed",
                                   "error": str(exc)}, status_code=409)
        response.headers["Cache-Control"] = "no-store"
        return response
    response = _json_response({"success": True, **result})
    response.headers["Cache-Control"] = "no-store"
    return response


@_native_get("/api/daily-forecast/:forecast_id")
def daily_forecast_get(request: Request, forecast_id=None) -> Response:
    from webui.services.review_orchestration_service import ReviewRequestError
    try:
        with _single_user_scope(request):
            result = webui_core.get_daily_forecast(_path_param(request, "forecast_id", forecast_id))
    except C6AuthenticationError as exc:
        return _c6_auth_error(exc)
    except ReviewRequestError as exc:
        return _json_response(
            _daily_forecast_error_payload(exc.code, message=exc.message), status_code=400
        )
    except FileNotFoundError:
        return _json_response(
            _daily_forecast_error_payload(
                "forecast_not_found", message="forecast_not_found"
            ),
            status_code=404,
        )
    return _json_response({"success": True, "data": result})


@_native_post("/api/daily-forecast/preview")
def daily_forecast_preview(request: Request) -> Response:
    """Build an unconfirmed P3 baseline preview from the already loaded chart bars.

    This route is read-only: it does not fetch market data, persist forecasts,
    or claim that browser-supplied rows are authenticated evidence.
    """
    raw_body = _request_body(request)
    body_size = len(raw_body.encode("utf-8")) if isinstance(raw_body, str) else len(raw_body)
    if body_size > 2 * 1024 * 1024:
        return _json_response({"success": False, "error": "preview_request_too_large"}, status_code=413)
    payload = _request_json(request)
    requested_model = str(payload.get("model") or "B0").strip().upper()
    scope_error = _stock_universe_rejection_response(payload.get("code"))
    if scope_error:
        return scope_error
    try:
        kronos_runner = None
        kronos_model_ref = None
        if requested_model in {"KRONOS", "KRONOS-MINI"}:
            from webui.services.model_runtime import run_kronos_daily_bars

            runtime_context = webui_core._model_runtime_context()
            kronos_model_ref = (
                runtime_context.get_loaded_model_descriptor()
                if callable(runtime_context.get_loaded_model_descriptor) else None
            )
            predictor = runtime_context.get_predictor()
            if predictor is not None and runtime_context.pandas is not None and kronos_model_ref:
                def kronos_runner(records, target_dates):
                    return run_kronos_daily_bars(
                        records, target_dates, predictor=predictor,
                        pandas=runtime_context.pandas, model_ref=kronos_model_ref,
                    )
        result = build_daily_forecast_preview(
            payload.get("code"),
            payload.get("kline_payload"),
            model=payload.get("model", "B0"),
            kronos_runner=kronos_runner,
            kronos_model_ref=kronos_model_ref,
        )
    except ValueError as exc:
        return _json_response({"success": False, "error": str(exc),
                               "status": "not_confirmed"}, status_code=422)
    return _json_response({"success": True, **result})


@_native_post("/api/daily-forecast/run")
def run_daily_forecast(request: Request) -> Response:
    """Run/archive a formal forecast only from trusted server-side evidence."""
    raw_body = _request_body(request)
    body_size = len(raw_body.encode("utf-8")) if isinstance(raw_body, str) else len(raw_body or b"")
    if body_size > 64 * 1024:
        return _json_response({"success": False, "status": "not_confirmed",
                               "reasons": ["forecast_request_too_large"]}, status_code=413)
    try:
        with _single_user_scope(request):
            payload = _request_json(request)
            scope_error = _stock_universe_rejection_response(payload.get("code"))
            if scope_error:
                return scope_error
            resolver = _C6_DAILY_EVIDENCE_RESOLVER
            if resolver is None:
                # Linux deployments may opt in by provisioning the fixed,
                # root-owned signer pin and signed evidence bundle. Merely
                # setting a client header or POST field can never configure it.
                from webui.services.c6_daily_evidence_resolver import (
                    configured_daily_evidence_resolver,
                )
                resolver = configured_daily_evidence_resolver()
            if callable(resolver):
                from data_store.connection import get_conn
                from webui.services.paths import user_root
                connection_factory = get_conn
                account_root = user_root()
            else:
                # The unavailable resolver path must not open or initialize a DB.
                connection_factory = lambda: None
                account_root = webui_core.USER_ROOT
            requested_model = str(payload.get("model") or "B0").upper()
            if requested_model == "KRONOS":
                return _json_response({"success": False, "status": "not_confirmed", "reasons": ["kronos_not_admitted_for_formal_forecast"]}, status_code=422)
            kronos_runner = None
            kronos_model_ref = None
            if requested_model == "KRONOS":
                from webui.services.model_runtime import run_kronos_daily_bars

                runtime_context = webui_core._model_runtime_context()
                kronos_model_ref = (
                    runtime_context.get_loaded_model_descriptor()
                    if callable(runtime_context.get_loaded_model_descriptor) else None
                )
                predictor = runtime_context.get_predictor()
                if predictor is not None and runtime_context.pandas is not None and kronos_model_ref:
                    def kronos_runner(records, target_dates):
                        return run_kronos_daily_bars(
                            records, target_dates, predictor=predictor,
                            pandas=runtime_context.pandas, model_ref=kronos_model_ref,
                        )
            result = run_formal_daily_forecast(
                code=payload.get("code"),
                requested_start=payload.get("requested_start"),
                requested_end=payload.get("requested_end"),
                model=requested_model,
                evidence_resolver=resolver,
                connection_factory=connection_factory,
                user_data_root=account_root,
                kronos_runner=kronos_runner,
                kronos_model_ref=kronos_model_ref,
            )
    except C6AuthenticationError as exc:
        return _c6_auth_error(exc)
    status_code = 201 if result.get("success") is True else (
        503 if result.get("status") == "unavailable"
        or "trusted_daily_evidence_resolver_not_configured" in result.get("reasons", [])
        else 409)
    return _json_response(result, status_code=status_code)


@_native_get("/api/stock/chart-rank-evidence")
def chart_rank_evidence(request: Request) -> Response:
    from webui.services.chart_rank_evidence import read_chart_m1_rank
    from data_store.stock_universe import normalize_stock_code, current_stock_universe_rejection
    code = normalize_stock_code(_query_value(request, "code"))
    if not code or current_stock_universe_rejection(code):
        return _json_response({"error": "invalid_stock_code"}, status_code=400)
    # Robyn may already decode query values. Preserve a decoded timezone '+' instead
    # of applying unquote_plus a second time.
    raw_cutoff = request.query_params.to_dict().get("cutoff", "")
    if isinstance(raw_cutoff, list):
        raw_cutoff = raw_cutoff[0] if len(raw_cutoff) == 1 else ""
    cutoff = unquote(str(raw_cutoff)) if isinstance(raw_cutoff, str) else ""
    return _json_response(read_chart_m1_rank(
        code, str(_query_value(request, "day") or ""), cutoff,
        str(_query_value(request, "batch_id") or ""), str(_query_value(request, "sha256") or "")))


@_native_get("/api/forward-ledger/summary")
def get_forward_ledger_summary(request: Request) -> Response:
    from analysis.forward_ledger import get_ledger_summary
    db_path = _resolved_app_db_path()
    return _json_response({"success": True, "ledger": get_ledger_summary(db_path)})


@_native_post("/api/forward-ledger/run")
def run_forward_ledger_snapshot(request: Request) -> Response:
    from analysis.forward_ledger import get_ledger_summary
    from data_store.eod_control_state import read_worker_status
    from scripts.eod_collector_scheduler import (
        record_forward_ledger_from_eod_result, run_forward_ledger_maturity,
    )

    db_path = _resolved_app_db_path()
    status = read_worker_status()
    detail = status.get("last_result_detail") if isinstance(status.get("last_result_detail"), dict) else {}
    frozen_result = {
        "status": detail.get("eod_status") or status.get("last_result"),
        "trade_date": detail.get("trade_date") or status.get("last_attempt_trade_date"),
        "manifest": detail.get("manifest"),
        "request_record": detail.get("request_record"),
        "source_details": detail.get("source_details"),
        "target_roster": detail.get("target_roster"),
        "qfq_coverage": detail.get("qfq_coverage"),
    }
    rec = record_forward_ledger_from_eod_result(frozen_result, db_path=db_path)
    bf = run_forward_ledger_maturity(db_path=db_path)
    return _json_response({
        "success": bool(rec.get("ok")),
        "record": rec,
        "backfill": bf,
        "ledger": get_ledger_summary(db_path),
    })


@_native_post("/api/holding-rebalance/check")
def check_holding_rebalance(request: Request) -> Response:
    from analysis.forward_ledger import evaluate_holding_rebalance
    payload = _request_json(request)
    codes = payload.get("codes") if isinstance(payload, dict) else []
    db_path = _resolved_app_db_path()
    result = evaluate_holding_rebalance(codes, db_path=db_path)
    return _json_response({"success": bool(result.get("ok")), **result})


@_native_get("/api/mine-sweeper/blacklist")
def get_mine_sweeper_blacklist(request: Request) -> Response:
    from analysis.mine_sweeper import HARD_MINE_RULES_SUMMARY, list_blacklist
    db_path = _resolved_app_db_path()
    items = list_blacklist(db_path=db_path)
    return _json_response({
        "success": True,
        "count": len(items),
        "rules": HARD_MINE_RULES_SUMMARY,
        "items": items,
    })


@_native_post("/api/mine-sweeper/blacklist/add")
def add_mine_sweeper_blacklist(request: Request) -> Response:
    from analysis.mine_sweeper import add_to_blacklist, list_blacklist
    payload = _request_json(request)
    code = str(payload.get("code") or "").strip() if isinstance(payload, dict) else ""
    name = str(payload.get("name") or "").strip() if isinstance(payload, dict) else ""
    reason = str(payload.get("reason") or "").strip() if isinstance(payload, dict) else ""
    db_path = _resolved_app_db_path()
    try:
        item = add_to_blacklist(code, name=name, reason=reason, db_path=db_path)
    except ValueError as exc:
        return _json_response({"success": False, "error": str(exc)}, status_code=400)
    items = list_blacklist(db_path=db_path)
    return _json_response({"success": True, "item": item, "count": len(items), "items": items})


@_native_post("/api/mine-sweeper/blacklist/remove")
def remove_mine_sweeper_blacklist(request: Request) -> Response:
    from analysis.mine_sweeper import list_blacklist, remove_from_blacklist
    payload = _request_json(request)
    code = str(payload.get("code") or "").strip() if isinstance(payload, dict) else ""
    db_path = _resolved_app_db_path()
    removed = remove_from_blacklist(code, db_path=db_path)
    items = list_blacklist(db_path=db_path)
    return _json_response({"success": True, "removed": removed, "count": len(items), "items": items})


@_native_post("/api/mine-sweeper/check")
def check_mine_sweeper_batch(request: Request) -> Response:
    from analysis.mine_sweeper import evaluate_batch_mines
    from datetime import datetime, timezone
    payload = _request_json(request)
    raw_codes = payload.get("codes") if isinstance(payload, dict) else []
    if isinstance(raw_codes, str):
        codes = [c.strip() for c in raw_codes.replace("，", ",").replace("\n", ",").split(",") if c.strip()]
    elif isinstance(raw_codes, list):
        codes = [str(c).strip() for c in raw_codes if str(c).strip()]
    else:
        codes = []
    db_path = _resolved_app_db_path()
    cutoff = datetime.now(timezone.utc)
    try:
        from data_store.official_calendar import latest_completed_session

        as_of_date = latest_completed_session(cutoff)
    except (OSError, ValueError, TypeError):
        as_of_date = None
    result = evaluate_batch_mines(
        codes, db_path=db_path,
        as_of_date=as_of_date,
        observation_cutoff_at=cutoff.isoformat(),
    )
    return _json_response({"success": True, **result})


@_native_get("/api/ai-brief/status")
def get_ai_brief_status_api(request: Request) -> Response:
    from analysis.ai_brief_service import get_ai_brief_status
    return _json_response({"success": True, **get_ai_brief_status()})


@_native_post("/api/ai-brief/analyze")
def post_ai_brief_analyze_api(request: Request) -> Response:
    from analysis.ai_brief_service import StockResearchAIBlocked, generate_stock_ai_brief
    payload = _request_json(request)
    code = str(payload.get("code") or "").strip() if isinstance(payload, dict) else ""
    force = bool(payload.get("force")) if isinstance(payload, dict) else False
    db_path = _resolved_app_db_path()
    try:
        result = generate_stock_ai_brief(code, force=force, db_path=db_path)
    except StockResearchAIBlocked as exc:
        return _json_response({"success": False, "status": "disabled", "error": str(exc), "reason": exc.reason_code}, status_code=410)
    except ValueError as exc:
        return _json_response({"success": False, "error": str(exc)}, status_code=400)
    except Exception as exc:
        return _json_response({"success": False, "error": str(exc)}, status_code=502)
    return _json_response({"success": True, "brief": result})


@_native_post("/api/ai-brief/news-events")
def post_ai_news_events_api(request: Request) -> Response:
    from analysis.ai_brief_service import StockResearchAIBlocked, classify_stock_news_events
    payload = _request_json(request)
    code = str(payload.get("code") or "").strip() if isinstance(payload, dict) else ""
    force = bool(payload.get("force")) if isinstance(payload, dict) else False
    db_path = _resolved_app_db_path()
    try:
        result = classify_stock_news_events(code, force=force, db_path=db_path)
    except StockResearchAIBlocked as exc:
        return _json_response({"success": False, "status": "disabled", "error": str(exc), "reason": exc.reason_code}, status_code=410)
    except ValueError as exc:
        return _json_response({"success": False, "error": str(exc)}, status_code=400)
    except Exception as exc:
        return _json_response({"success": False, "error": str(exc)}, status_code=502)
    return _json_response({"success": True, "events": result})


@_native_get("/api/ai-brief/watchlist-digest")
def get_ai_watchlist_digest_api(request: Request) -> Response:
    from analysis.ai_brief_service import StockResearchAIBlocked, generate_watchlist_daily_digest
    db_path = _resolved_app_db_path()
    wl_items = webui_core.WATCHLIST_SERVICE.list_items()
    codes = [str(x.get("code") or "").strip() for x in wl_items if str(x.get("code") or "").strip()]
    try:
        result = generate_watchlist_daily_digest(codes, force=False, db_path=db_path)
    except StockResearchAIBlocked as exc:
        return _json_response({"success": False, "status": "disabled", "error": str(exc), "reason": exc.reason_code}, status_code=410)
    except ValueError as exc:
        return _json_response({"success": False, "error": str(exc)}, status_code=400)
    except Exception as exc:
        return _json_response({"success": False, "error": str(exc)}, status_code=502)
    return _json_response({"success": True, "digest": result})


@_native_post("/api/ai-brief/watchlist-digest/refresh")
def post_ai_watchlist_digest_refresh_api(request: Request) -> Response:
    from analysis.ai_brief_service import StockResearchAIBlocked, generate_watchlist_daily_digest
    db_path = _resolved_app_db_path()
    wl_items = webui_core.WATCHLIST_SERVICE.list_items()
    codes = [str(x.get("code") or "").strip() for x in wl_items if str(x.get("code") or "").strip()]
    try:
        result = generate_watchlist_daily_digest(codes, force=True, db_path=db_path)
    except StockResearchAIBlocked as exc:
        return _json_response({"success": False, "status": "disabled", "error": str(exc), "reason": exc.reason_code}, status_code=410)
    except ValueError as exc:
        return _json_response({"success": False, "error": str(exc)}, status_code=400)
    except Exception as exc:
        return _json_response({"success": False, "error": str(exc)}, status_code=502)
    return _json_response({"success": True, "digest": result})


@_native_get("/api/intraday-review/:stock_code")
def get_intraday_review(request: Request, stock_code=None) -> Response:
    code = _path_param(request, "stock_code", stock_code)
    return _json_response({
        "success": False,
        "available": False,
        "status": "retired",
        "code": code,
        "message": "5分钟盘中预测已下线，当前聚焦日线 M1.0、盘面攻防位与持仓调仓体检。",
    })


@_native_post("/api/intraday-forecast-snapshot")
def save_intraday_forecast_snapshot(request: Request) -> Response:
    return _json_response({
        "success": False,
        "available": False,
        "status": "retired",
        "message": "5分钟盘中预测已下线，当前聚焦日线 M1.0、盘面攻防位与持仓调仓体检。",
    })


@_native_get("/api/intraday-forecast-journal/:trade_date")
def review_intraday_forecast_journal(request: Request, trade_date=None) -> Response:
    day = str(_path_param(request, "trade_date", trade_date) or "").strip()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
        return _json_response({"error": "日期格式应为 YYYY-MM-DD"}, status_code=400)
    snapshots = intraday_forecast_journal.list_day(day)
    codes = sorted({item["code"] for item in snapshots})
    bars_by_code = {}
    for code in codes:
        payload, error = webui_core._get_stock_kline_payload(
            code, period="5m", limit=500, enforce_research_universe=False
        )
        bars_by_code[code] = [] if error else (payload or {}).get("records", [])
    result = intraday_forecast_journal.review_day(day, bars_by_code)
    return _json_response({"success": True, "data": result})


@_native_get("/api/stock-context/:stock_code")
def get_stock_context(request: Request, stock_code=None) -> Response:
    code = _path_param(request, "stock_code", stock_code)
    scope_error = _stock_universe_rejection_response(code, _query_value(request, "name", ""))
    if scope_error:
        return scope_error
    payload, error = webui_core._stock_context_payload(
        code,
        stock_name=_query_value(request, "name", ""),
    )
    if error:
        return _json_response({"error": error}, status_code=400)
    return _json_response(payload)


@_native_get("/api/platform-ratings/:stock_code")
def get_platform_ratings(request: Request, stock_code=None) -> Response:
    """Fetch source-linked public institutional ratings on demand."""
    from webui.services.platform_rating_service import get_platform_ratings as load_ratings

    code = _path_param(request, "stock_code", stock_code)
    scope_error = _stock_universe_rejection_response(code, _query_value(request, "name", ""))
    if scope_error:
        return scope_error
    refresh = str(_query_value(request, "refresh", "") or "").lower() in {"1", "true", "yes"}
    try:
        return _json_response(load_ratings(code, refresh=refresh))
    except ValueError as exc:
        return _json_response({"success": False, "error": str(exc)}, status_code=400)
    except Exception as exc:  # noqa: BLE001
        webui_core.logger.exception("主流平台评级读取失败 (%s)", code)
        return _json_response({"success": False, "error": "平台评级数据暂时不可用。"}, status_code=500)


@_native_get("/api/stock-overseas-exposure/:stock_code")
def get_stock_overseas_exposure(request: Request, stock_code=None) -> Response:
    """On-demand, evidence-linked review of overseas revenue and dependency leads."""
    from webui.services.overseas_exposure_service import inspect_overseas_exposure

    code = _path_param(request, "stock_code", stock_code)
    scope_error = _stock_universe_rejection_response(code, _query_value(request, "name", ""))
    if scope_error:
        return scope_error
    refresh = str(_query_value(request, "refresh", "") or "").lower() in {"1", "true", "yes"}
    try:
        return _json_response(inspect_overseas_exposure(code, refresh=refresh))
    except ValueError as exc:
        return _json_response({"success": False, "error": str(exc)}, status_code=400)
    except Exception as exc:  # noqa: BLE001
        webui_core.logger.exception("海外敞口核查失败 (%s)", code)
        return _json_response({"success": False, "error": str(exc)}, status_code=500)


@_native_get("/api/stock-analysis-suite/:stock_code")
@_jvquant_individual_request
def get_stock_analysis_suite(request: Request, stock_code=None) -> Response:
    code = _path_param(request, "stock_code", stock_code)
    normalized = webui_core.normalize_stock_codes([code])
    if not normalized:
        return _json_response({"success": False, "error": f"invalid stock code: {code!r}"}, status_code=400)
    code = normalized[0]
    name = _query_value(request, "name", "")
    scope_error = _stock_universe_rejection_response(code, name)
    if scope_error:
        return scope_error
    force_refresh = str(_query_value(request, "refresh", "") or "").lower() in {"1", "true", "yes"}
    contract_version = str(_query_value(request, "contract", "") or "").strip()
    if contract_version not in {"", "2"}:
        return _json_response({"success": False, "error": "unsupported contract version"}, status_code=400)
    contract_mode = str(_query_value(request, "mode", "auto") or "auto").strip().lower()
    selector_error = _stock_suite_history_selector_error(request)
    if selector_error:
        return _json_response({"success": False, "reason": selector_error}, status_code=400)
    requested_date = str(_query_value(request, "date", "") or "").strip() or None
    requested_as_of = str(_query_value(request, "as_of", "") or "").strip() or None
    if (requested_date or requested_as_of) and not (
        contract_version == "2" and contract_mode == "historical"
    ):
        return _json_response({
            "success": False,
            "status": "not_evaluable",
            "reason": "historical_snapshot_unsupported",
        }, status_code=422)
    if contract_version == "2" and contract_mode == "historical":
        from webui.services.first_screen_contract import build_contract_v2_response
        from webui.services.first_screen_history_reader import read_local_history
        as_of = requested_as_of or requested_date
        requested_start = (_query_value(request, "start") or "").strip() or None
        requested_end = (_query_value(request, "end") or "").strip() or None
        lookback_raw = (_query_value(request, "lookback_days") or "").strip()
        try:
            lookback_days = int(lookback_raw) if lookback_raw else 120
        except ValueError:
            lookback_days = 0
        historical = read_local_history(
            code=code,
            as_of=as_of,
            requested_start=requested_start,
            requested_end=requested_end,
            lookback_days=lookback_days,
        )
        response = build_contract_v2_response(
            code=code, name=name, mode=contract_mode,
            historical=historical,
            refresh_requested=force_refresh,
        )
        status_code = int(response.pop("status_code", 200))
        return _json_response(
            response,
            status_code=status_code,
            headers={"Cache-Control": "private, no-store"},
        )
    try:
        quote_fallback = None
        quote, quote_error = webui_core._online_quote_for_analysis(code)
        if isinstance(quote, Mapping):
            scope_error = _stock_universe_rejection_response(code, quote.get("name"))
            if scope_error:
                return scope_error
        if quote_error:
            if contract_version == "2":
                from webui.services.first_screen_contract import build_contract_v2_response
                historical = None
                if contract_mode == "auto":
                    from webui.services.first_screen_history_reader import read_local_history
                    as_of = (_query_value(request, "as_of") or "").strip() or None
                    requested_start = (_query_value(request, "start") or "").strip() or None
                    requested_end = (_query_value(request, "end") or "").strip() or None
                    lookback_raw = (_query_value(request, "lookback_days") or "").strip()
                    try:
                        lookback_days = int(lookback_raw) if lookback_raw else 120
                    except ValueError:
                        lookback_days = 0
                    historical = read_local_history(
                        code=code,
                        as_of=as_of,
                        requested_start=requested_start,
                        requested_end=requested_end,
                        lookback_days=lookback_days,
                    )
                response = build_contract_v2_response(
                    code=code, name=name, mode=contract_mode,
                    quote_error=quote_error, historical=historical,
                    refresh_requested=force_refresh,
                )
                status_code = int(response.pop("status_code", 200))
                return _json_response(
                    response,
                    status_code=status_code,
                    headers={"Cache-Control": "private, no-store"},
                )
            # A failed live quote does not invalidate the last verified completed
            # QFQ session. Return a clearly dated EOD review from that local source;
            # never label its close as real-time or silently substitute today's price.
            try:
                from analysis.stock_analysis_suite import StockAnalysisSuite
                local_frame = StockAnalysisSuite()._load_ohlcv(code)
                if local_frame is None or local_frame.empty or "close" not in local_frame.columns:
                    raise ValueError("verified local QFQ history is unavailable")
                local_close = float(local_frame["close"].iloc[-1])
                if local_close <= 0:
                    raise ValueError("verified local QFQ close is invalid")
                local_stamp = datetime.fromisoformat(str(local_frame["timestamps"].iloc[-1])[:10])
                quote_fallback = {
                    "as_of": local_stamp.date().isoformat(),
                    "close": local_close,
                    "source": "verified_local_qfq_eod",
                }
                quote = {"price": local_close}
            except Exception as fallback_exc:  # noqa: BLE001
                return _json_response({
                    "success": False,
                    "state": "online_data_unavailable",
                    "error": quote_error,
                    "local_eod_fallback_error": str(fallback_exc),
                    "stock": {"code": code, "name": name},
                    "analysis": None,
                }, status_code=503)
        current_price = quote["price"]
        try:
            from zoneinfo import ZoneInfo
            today_local = datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
        except Exception:
            today_local = datetime.now().date().isoformat()
        quote_fallback_reason = None
        quote_published_at = None
        if quote_fallback is not None:
            quote_as_of = quote_fallback["as_of"]
            quote_source = quote_fallback["source"]
            quote_received_at = None
            basis_status = "latest_verified_eod_fallback"
        else:
            raw_quote_day = str(quote.get("quote_date") or "").strip()
            quote_as_of = (f"{raw_quote_day[:4]}-{raw_quote_day[4:6]}-{raw_quote_day[6:8]}"
                           if len(raw_quote_day) == 8 and raw_quote_day.isdigit()
                           else raw_quote_day[:10] or None)
            quote_source = str(quote.get("source") or "online_quote_provider")
            quote_received_at = quote.get("received_at")
            quote_fallback_reason = str(quote.get("fallback_reason") or "").strip() or None
            quote_published_at = (quote.get("provider_published_at") or quote.get("updated_at")
                                  or quote.get("update_time") or quote.get("timestamp"))
            if quote_as_of == today_local and quote_published_at:
                basis_status = "same_day_online_quote"
            elif quote_as_of == today_local:
                basis_status = "same_day_quote_time_unverified"
            else:
                basis_status = "dated_online_quote"
        # A timestamped quote from an earlier date is a historical observation,
        # not a current risk-control price. Keep it visible, but do not pass it
        # into the live-price recalculation or label it as an intraday quote.
        same_day_timestamped_quote = bool(
            quote_fallback is None
            and quote_as_of == today_local
            and quote_published_at
        )
        from webui.services.jvquant_fallback_service import active_service
        suite_service = webui_core.STOCK_SUITE_SERVICE
        if active_service() is not None:
            # Private fallback data must not enter the shared orchestrator cache.
            from webui.services.stock_suite_service import StockSuiteService
            suite_service = StockSuiteService()
        resolved_name = name or (
            str(quote.get("name") or "").strip()
            if isinstance(quote, Mapping) else ""
        )
        payload = suite_service.get_suite(
            code,
            # The quote source already returned a dated security identity. Use
            # that name for the header and ST gate even when optional online
            # sector enrichment is disabled for the page.
            name=resolved_name,
            # The live quote is checked on every request, and the current price
            # is passed separately to recompute price-sensitive risk control.
            # Keep the suite cache for ordinary page reads; only an explicit
            # refresh=1 should invalidate and rebuild the full data suite.
            force_refresh=force_refresh,
            current_price=(
                current_price
                if current_price > 0
                and same_day_timestamped_quote
                else None
            ),
        )
        # Suite services may return a cached dict. Keep page-only evidence
        # annotations request-local so an auxiliary source never leaks into
        # the cached score/analysis object used by another request.
        payload = dict(payload)
        local_market_data = payload.get("daily_ohlcv_input") or {}
        local_as_of = local_market_data.get("as_of")
        local_rows = local_market_data.get("rows")
        local_qfq_anchor = str(
            local_market_data.get("adjustment_anchor_date")
            or str(local_market_data.get("basis_reference") or "").removeprefix(
                "front_adjusted_as_of_"
            )
        )[:10] or None
        local_qfq_basis_status = str(
            local_market_data.get("basis_reference_status") or "unknown"
        )
        local_qfq_basis_verified = bool(
            local_market_data.get("adjustment_mode") == "qfq"
            and local_qfq_basis_status == "known"
            and local_qfq_anchor
            and local_as_of
            and local_qfq_anchor <= local_as_of
        )
        local_ohlcv_source = str(local_market_data.get("source") or "unknown")

        if quote_fallback is not None:
            reason = (f"实时行情源未返回有效报价；本页按已核验的本地前复权收盘数据研判，"
                      f"截止 {quote_as_of}，不代表盘中或当日收盘行情。")
        else:
            reason = (f"报价来源 {quote_source}，报价日期 {quote_as_of or '未提供'}，"
                      f"上游更新时间 {quote_published_at or '未提供'}；"
                      f"前复权日线截至 {local_as_of or '未核实'}，不可把盘中报价当作收盘日线。")
            if quote_fallback_reason:
                reason += f" 行情适配器回退原因：{quote_fallback_reason}。"

        qfq_basis_reason = (
            f"行情来源 {local_ohlcv_source} 的复权类型为前复权，锚点 {local_qfq_anchor}，契约可核验。"
            if local_qfq_basis_verified else
            f"行情来源 {local_ohlcv_source} 标注前复权，但复权锚点未核验；该序列不应冒充已验证前复权或用于跨源合并。"
        )

        payload["review_data_basis"] = {
            "status": basis_status,
            "quote_as_of": quote_as_of,
            "quote_source": quote_source,
            "quote_received_at": quote_received_at,
            "quote_provider_published_at": quote_published_at if quote_fallback is None else None,
            "quote_fallback_reason": quote_fallback_reason,
            "quote_time_verified": bool(quote_fallback is None and quote_published_at),
            "daily_ohlcv_as_of": local_as_of,
            "daily_ohlcv_rows": local_rows,
            "daily_ohlcv_source": local_ohlcv_source,
            "adjustment_mode": local_market_data.get("adjustment_mode"),
            "daily_ohlcv_adjustment_anchor_date": local_qfq_anchor,
            "daily_ohlcv_basis_reference_status": local_qfq_basis_status,
            "daily_ohlcv_basis_verified": local_qfq_basis_verified,
            "daily_ohlcv_coverage_status": local_market_data.get("coverage_status"),
            "quote_price": quote_fallback["close"] if quote_fallback else current_price,
            "online_quote_available": quote_fallback is None,
            # The adapter supplies an as-of timestamp but does not expose a
            # freshness SLA or trading-session validation. Keep same-day
            # observations distinct from quotes proven current in real time.
            "same_day_online_quote_available": same_day_timestamped_quote,
            "realtime_quote_available": False,
            "realtime_quote_error": str(quote_error) if quote_error else None,
            "reason": reason,
        }
        auxiliary_capital_flow = None
        if contract_mode in {"auto", "realtime"} and local_as_of:
            try:
                from data_store.external_moneyflow_repo import get_eastmoney_current_review_window

                candidate_flow = get_eastmoney_current_review_window(code, local_as_of, days=5)
                flow_reason_codes = (candidate_flow.get("reason_codes") or []) if isinstance(candidate_flow, Mapping) else []
                flow_ready = isinstance(candidate_flow, Mapping) and candidate_flow.get("data_status") == "ready"
                flow_method_changed = (
                    isinstance(candidate_flow, Mapping)
                    and "moneyflow_method_changed_aggregate_suppressed" in flow_reason_codes
                )
                if (isinstance(candidate_flow, Mapping)
                        and (flow_ready or flow_method_changed)
                        and candidate_flow.get("formal_usable_for_prediction") is False
                        and len(candidate_flow.get("daily_records") or []) == 5):
                    auxiliary_capital_flow = candidate_flow
                    payload["auxiliary_evidence"] = {"capital_flow": candidate_flow}
                    overview_for_flow = dict(payload.get("overview") or {})
                    signals = list(overview_for_flow.get("key_signals") or [])
                    flow_label = "东财五日资金流代理（辅助）"
                    if flow_ready:
                        flow_value = f"{float(candidate_flow['value']):,.0f} 元"
                        flow_detail = (
                            f"{candidate_flow['source']} / {candidate_flow['method']}，"
                            f"五个交易日截至 {candidate_flow['data_as_of']}；仅辅助观察，"
                            "不进入评分、预测或回测。上游发布时间未知，不代表投资者身份。"
                        )
                        deep_flow_text = (
                            f"东财 efinance 资金净额代理：五个交易日合计 "
                            f"{float(candidate_flow['value']):,.0f} 元，截至 "
                            f"{candidate_flow['data_as_of']}。仅辅助观察；上游发布时间未提供，"
                            "不识别下单者身份，不进入评分、预测或回测。"
                        )
                    else:
                        daily_flow = "；".join(
                            f"{row['trade_date']} {float(row['net_amount']):,.0f} 元（{row['method']}）"
                            for row in candidate_flow["daily_records"]
                        )
                        flow_value = "5 日逐日记录齐；口径变化，未合计"
                        flow_detail = (
                            f"{candidate_flow['source']} 的五个交易日逐日记录截至 "
                            f"{candidate_flow['data_as_of']}，但统计方法发生变化，故不计算五日合计。"
                            f"逐日值：{daily_flow}。仅辅助观察，不进入评分、预测或回测；"
                            "上游发布时间未知，也不代表投资者身份。"
                        )
                        deep_flow_text = flow_detail
                    if not any(isinstance(item, Mapping) and item.get("label") == flow_label
                               for item in signals):
                        signals.append({
                            "label": flow_label,
                            "value": flow_value,
                            "tone": "warn",
                            "reason": flow_detail,
                        })
                        overview_for_flow["key_signals"] = signals
                    deep_signals = list(overview_for_flow.get("deep_signals") or [])
                    if not any(isinstance(item, Mapping)
                               and item.get("tag") == "资金"
                               and item.get("source_id") == candidate_flow.get("source")
                               for item in deep_signals):
                        deep_signals.append({
                            "tag": "资金",
                            "source_id": candidate_flow.get("source"),
                            "text": deep_flow_text,
                        })
                        overview_for_flow["deep_signals"] = deep_signals
                    payload["overview"] = overview_for_flow
            except Exception:  # noqa: BLE001 - auxiliary data must never break page analysis
                webui_core.logger.exception("辅助资金流证据读取失败 (%s)", code)
        overview = dict(payload.get("overview") or {})
        key_signals = list(overview.get("key_signals") or [])
        key_signals.extend([
            {"label": "行情报价日期", "value": quote_as_of or "来源未给日期",
             "tone": "warn" if quote_fallback or not quote_as_of or not (quote_fallback is None and quote_published_at) else "info",
             "reason": reason},
            {"label": "前复权日线截止", "value": local_as_of or "未核实",
             "tone": "warn" if local_as_of is None else "info", "reason": reason},
            {"label": "前复权锚点", "value": local_qfq_anchor or "未确认",
             "tone": "info" if local_qfq_basis_verified else "warn",
             "reason": qfq_basis_reason},
        ])
        overview["key_signals"] = key_signals
        payload["overview"] = overview
        risk = dict(payload.get("risk_control") or {})
        price_basis = dict(risk.get("price_basis") or {})
        risk_uses_same_day_quote = bool(same_day_timestamped_quote
                                        and price_basis.get("source") == "realtime_quote")
        risk_price_source = (
            quote_source if risk_uses_same_day_quote
            else quote_fallback["source"] if quote_fallback is not None
            else local_ohlcv_source
        )
        risk_price_as_of = (
            quote_as_of if risk_uses_same_day_quote or quote_fallback is not None
            else local_as_of
        )
        price_basis.update({
            "source": risk_price_source,
            "as_of": risk_price_as_of,
            "provider_source": quote_source,
            "received_at": quote_received_at,
            "provider_published_at": quote_published_at if quote_fallback is None else None,
            "fallback_reason": quote_fallback_reason,
            "quote_time_verified": bool(quote_fallback is None and quote_published_at),
            "same_day_quote": risk_uses_same_day_quote,
            "realtime": False,
        })
        risk["price_basis"] = price_basis
        risk["data_as_of"] = local_as_of
        risk["freshness_reason"] = reason
        payload["risk_control"] = risk
        if quote_fallback is not None:
            warnings = list(payload.get("warnings") or [])
            warnings.append(reason)
            payload["warnings"] = warnings
        if not local_qfq_basis_verified:
            warnings = list(payload.get("warnings") or [])
            warnings.append(qfq_basis_reason)
            payload["warnings"] = warnings
        if active_service() is not None:
            payload["jvquant_fallback_policy"] = {
                "scope": "authenticated_individual_only",
                "source_status": "unverified_until_account_response_checked",
                "cache_scope": "request_local_suite",
                "minute_ohlcv_supported": False,
            }
        if contract_version == "2":
            from webui.services.first_screen_contract import build_contract_v2_response
            response = build_contract_v2_response(
                code=code, name=name, mode=contract_mode, quote=quote,
                suite=payload, auxiliary_capital_flow=auxiliary_capital_flow,
                refresh_requested=force_refresh,
            )
            response.pop("status_code", None)
            return _json_response(
                response,
                headers={"Cache-Control": "private, no-store"},
            )
    except ValueError as exc:
        return _json_response({"success": False, "error": str(exc)}, status_code=400)
    except Exception as exc:  # noqa: BLE001
        return _json_response({"success": False, "error": str(exc)}, status_code=500)
    return _json_response(payload)


@_native_get("/api/stock-capital-rankings/:stock_code")
def get_stock_analysis_suite_capital_rankings(request: Request, stock_code=None) -> Response:
    code = _path_param(request, "stock_code", stock_code)
    scope_error = _stock_universe_rejection_response(code)
    if scope_error:
        return scope_error
    date = (_query_value(request, "date") or "").strip() or None
    start_date = (_query_value(request, "start_date") or "").strip() or None
    end_date = (_query_value(request, "end_date") or "").strip() or None
    days = webui_core._safe_int(_query_value(request, "days"), 5, minimum=1, maximum=120) or 5
    try:
        payload = webui_core.STOCK_SUITE_SERVICE.get_capital_rankings(
            code,
            date=date,
            days=days,
            start_date=start_date,
            end_date=end_date,
        )
    except ValueError as exc:
        return _json_response({"success": False, "error": str(exc)}, status_code=400)
    except Exception as exc:  # noqa: BLE001
        return _json_response({"success": False, "error": str(exc)}, status_code=500)
    return _json_response(payload)


@_native_get("/api/diagnostics/data-sources")
def get_diagnostics_data_sources(request: Request) -> Response:
    """最近 24h 各数据源同步摘要（从 sync_log 读取）。"""
    try:
        from data_store import sync_log_repo

        summary = sync_log_repo.summary_last_24h()
    except Exception as exc:  # noqa: BLE001
        return _json_response({"error": str(exc)}, status_code=500)
    return _json_response(summary)


@_native_get("/api/diagnostics/data-integrity")
def get_diagnostics_data_integrity(request: Request) -> Response:
    """Read-only project data audit assembled from saved receipts and caches."""
    from data_store import sync_log_repo
    from data_store.eod_control_state import read_worker_status
    from webui.services.data_integrity_audit import (
        build_data_integrity_audit,
        collect_local_db_truth,
    )

    from webui.services.user_context import current_user_id
    user_id = current_user_id() or "local_default"
    with _WATCHLIST_SAMPLE_AUDIT_LOCK:
        cached = _WATCHLIST_SAMPLE_AUDIT_CACHE.get(user_id)
    watchlist_status = cached[1] if cached and monotonic_time.monotonic() - cached[0] <= 60 else None

    try:
        sync_summary = sync_log_repo.summary_last_24h()
    except Exception:  # noqa: BLE001 - report as unverified in the shared builder
        webui_core.logger.exception("通用同步回执读取失败")
        sync_summary = None

    db_truth = collect_local_db_truth()
    payload = build_data_integrity_audit(
        worker_status=read_worker_status(),
        watchlist_status=watchlist_status,
        market_intelligence_snapshot=webui_core.MARKET_INTELLIGENCE_SERVICE.cached_snapshot(),
        market_pulse_snapshot=webui_core.MARKET_PULSE_SERVICE.cached_snapshot(),
        policy_snapshot=webui_core.OFFICIAL_POLICY_SERVICE.cached_snapshot(),
        sync_summary=sync_summary,
        db_truth=db_truth,
    )
    payload["watchlist_status_pending"] = watchlist_status is None and not db_truth.get("wl_total")
    response = _json_response(payload)
    response.headers["Cache-Control"] = "no-store"
    return response


@_native_get("/api/diagnostics/factor-inventory")
def get_diagnostics_factor_inventory(request: Request) -> Response:
    """Return the read-only factor/source inventory used by the dev review path.

    This endpoint deliberately accepts no provider, database, or evidence path
    from the browser.  It exposes code-declared inputs and their explicit
    ``unknown``/``not_started`` states without changing any score or forecast.
    """
    from analysis.factor_inventory import build_factor_inventory

    as_of = (_query_value(request, "as_of") or "").strip() or None
    try:
        return _json_response(build_factor_inventory(inventory_as_of=as_of))
    except ValueError as exc:
        return _json_response({"success": False, "error": str(exc)}, status_code=400)
    except Exception:  # noqa: BLE001 - diagnostics must not leak internals
        webui_core.logger.exception("因子来源盘点读取失败")
        return _json_response({"success": False, "error": "因子来源盘点暂时不可用。"}, status_code=500)


@_native_post("/api/stock-analysis-suite/:stock_code/ai")
def post_stock_analysis_suite_ai(request: Request, stock_code=None) -> Response:
    code = _path_param(request, "stock_code", stock_code)
    normalized = webui_core.normalize_stock_codes([code])
    if not normalized:
        return _json_response({"success": False, "error": f"invalid stock code: {code!r}"}, status_code=400)
    code = normalized[0]
    body = _request_json(request) or {}
    name = str(body.get("name") or "")
    scope_error = _stock_universe_rejection_response(code, name)
    if scope_error:
        return scope_error
    return _json_response({
        "success": False,
        "status": "disabled",
        "reason": "third_party_ai_judgment_disabled",
        "error": "股票方向、风险与建议仅由 Lumo 自有研判逻辑生成。",
    }, status_code=410)


@_native_get("/api/stock-analysis-suite/:stock_code/ai")
def get_stock_analysis_suite_ai(request: Request, stock_code=None) -> Response:
    code = _path_param(request, "stock_code", stock_code)
    normalized = webui_core.normalize_stock_codes([code])
    if not normalized:
        return _json_response({"success": False, "error": f"invalid stock code: {code!r}"}, status_code=400)
    code = normalized[0]
    scope_error = _stock_universe_rejection_response(code)
    if scope_error:
        return scope_error
    return _json_response({
        "success": False,
        "status": "disabled",
        "reason": "third_party_ai_judgment_disabled",
        "error": "历史第三方 AI 判断仅留档，不进入当前研判。",
    }, status_code=410)


@_native_post("/api/stock-analysis-suite/:stock_code/related-news/refresh")
def post_stock_analysis_suite_related_news_refresh(request: Request, stock_code=None) -> Response:
    code = _path_param(request, "stock_code", stock_code)
    body = _request_json(request) or {}
    scope_error = _stock_universe_rejection_response(code, body.get("name", ""))
    if scope_error:
        return scope_error
    force_refresh = bool(body.get("force_refresh", False))
    try:
        payload = webui_core.STOCK_SUITE_SERVICE.refresh_related_news(
            code, force_refresh=force_refresh)
    except ValueError as exc:
        return _json_response({"success": False, "error": str(exc)}, status_code=400)
    except Exception as exc:  # noqa: BLE001
        return _json_response({"success": False, "error": str(exc)}, status_code=500)
    return _json_response(payload)


@_native_get("/api/stock-analysis-suite/:stock_code/related-news/status")
def get_stock_analysis_suite_related_news_status(request: Request, stock_code=None) -> Response:
    code = _path_param(request, "stock_code", stock_code)
    scope_error = _stock_universe_rejection_response(code)
    if scope_error:
        return scope_error
    try:
        payload = webui_core.STOCK_SUITE_SERVICE.get_related_news_status(code)
    except ValueError as exc:
        return _json_response({"success": False, "error": str(exc)}, status_code=400)
    except Exception as exc:  # noqa: BLE001
        return _json_response({"success": False, "error": str(exc)}, status_code=500)
    return _json_response(payload)


@_native_post("/api/stock-analysis-suite/:stock_code/panel-overlay")
def post_stock_analysis_suite_panel_overlay(request: Request, stock_code=None) -> Response:
    code = _path_param(request, "stock_code", stock_code)
    normalized = webui_core.normalize_stock_codes([code])
    if not normalized:
        return _json_response({"success": False, "error": f"invalid stock code: {code!r}"}, status_code=400)
    code = normalized[0]
    body = _request_json(request) or {}
    scope_error = _stock_universe_rejection_response(code, body.get("name", ""))
    if scope_error:
        return scope_error
    return _json_response({
        "success": False,
        "status": "disabled",
        "reason": "third_party_ai_judgment_disabled",
        "error": "第三方多空点评已停用，页面只显示本地研判证据。",
        "overlay": None,
        "merged_panel": None,
    }, status_code=410)


@_native_post("/api/opportunity-discovery/start")
def start_opportunity_discovery(request: Request) -> Response:
    params, error = webui_core.ANALYSIS_JOB_PARSER.opportunity_params(_request_json(request))
    if error:
        return _json_response({"error": error}, status_code=400)
    return _json_response(webui_core.start_command_center_recompute(), status_code=410)


@_native_post("/api/batch-analysis/start")
def start_batch_analysis(request: Request) -> Response:
    payload = _request_json(request) or {}
    params, error = webui_core.ANALYSIS_JOB_PARSER.batch_params(payload)
    if error:
        return _json_response({"error": error}, status_code=400)
    # Homepage quick reviews can update the recommendation board, but the
    # board service independently enforces full assessment and qualification.
    params["update_recommendations"] = bool(payload.get("update_recommendations"))
    # Client-supplied mode fields are never trusted for a ranking exemption.
    params["_admission_entrypoint"] = "batch-analysis-v1"
    job, created = webui_core.JOB_SERVICE.start_active_idempotent(
        "batch_analysis", params, webui_core._run_batch_analysis_job,
    )
    return _json_response({"success": True, "already_running": not created,
                           "job": webui_core._get_job_snapshot(job["id"])})


@_native_post("/api/push/scan-now")
def start_manual_stock_push_scan(request: Request) -> Response:
    """Full-market scan has been retired."""
    return _json_response(
        {"success": False, "status": "disabled", "error": "全市场筛股功能已下线。"},
        status_code=410,
    )

@_native_post("/api/quick-review/start")
def start_explicit_single_quick_review(request: Request) -> Response:
    """Start the dedicated, one-symbol quick-review flow with trusted context."""
    payload = _request_json(request) or {}
    params, error = webui_core.ANALYSIS_JOB_PARSER.batch_params(payload)
    if error:
        return _json_response({"error": error}, status_code=400)
    codes = params.get("stock_codes") if isinstance(params.get("stock_codes"), list) else []
    if len(codes) != 1:
        return _json_response({
            "error": "主动单股研判入口必须且只能提交一只股票；多股任务请使用批量研判。"
        }, status_code=400)
    params["update_recommendations"] = True
    params["save_prediction_history"] = True
    # This marker is server-owned and the job type/code count are checked again
    # when results are read back. A batch payload cannot claim the exemption.
    params["_admission_entrypoint"] = webui_core.SINGLE_REVIEW_ENTRYPOINT
    job, created = webui_core.JOB_SERVICE.start_active_idempotent(
        "batch_analysis", params, webui_core._run_batch_analysis_job,
    )
    return _json_response({"success": True, "already_running": not created,
                           "job": webui_core._get_job_snapshot(job["id"])})


@_native_post("/api/quick-review-llm")
def start_quick_review_llm(request: Request) -> Response:
    """Generate a fact-cited explanation from one completed quick-review snapshot."""
    body = _request_json(request) or {}
    # The client may select a completed job and code, but cannot supply its own
    # facts, verification flags, scores or directions to the formatter.
    job_id = str(body.get("job_id") or "").strip() if isinstance(body, dict) else ""
    code = str(body.get("code") or "").strip() if isinstance(body, dict) else ""
    if not job_id or not re.fullmatch(r"\d{6}", code):
        return _json_response({"success": False, "error": "需要已完成研判任务 ID 和股票代码。"}, status_code=400)
    job = webui_core._get_job_snapshot(job_id)
    if not isinstance(job, dict) or job.get("type") != "batch_analysis" or job.get("status") != "finished":
        return _json_response({"success": False, "error": "研判任务不存在或尚未完成。"}, status_code=404)
    result = job.get("result") if isinstance(job.get("result"), dict) else {}
    stocks = result.get("stocks") if isinstance(result.get("stocks"), list) else []
    matches = [stock for stock in stocks if isinstance(stock, dict) and stock.get("code") == code]
    if len(matches) != 1:
        return _json_response({"success": False, "error": "任务中没有唯一匹配的股票快照。"}, status_code=400)
    try:
        return _json_response(QUICK_REVIEW_LLM_SERVICE.start(
            matches[0], force_refresh=bool(body.get("force_refresh", False))))
    except ValueError as exc:
        return _json_response({"success": False, "status": "failed", "error": str(exc)}, status_code=400)
    except Exception as exc:  # noqa: BLE001
        webui_core.logger.exception("快速研判模型复核启动失败")
        return _json_response({"success": False, "status": "failed", "error": "模型复核暂时不可用；原规则研判结果未受影响。"}, status_code=500)


@_native_get("/api/quick-review-llm/:job_id")
def get_quick_review_llm(request: Request, job_id=None) -> Response:
    return _json_response(QUICK_REVIEW_LLM_SERVICE.get(_path_param(request, "job_id", job_id)))


def _hydrate_history_stock_names(items: list[dict]) -> list[dict]:
    """Fill missing or numeric-only stock names in prediction-history payloads from local SQLite."""
    from analysis.mine_sweeper import resolve_stock_names
    codes: set[str] = set()
    for entry in items:
        res = entry.get("result") if isinstance(entry, dict) else None
        if not isinstance(res, dict):
            continue
        for st in (res.get("stocks") or []):
            if isinstance(st, dict):
                c = str(st.get("code") or "").strip()
                n = str(st.get("name") or "").strip()
                if c and (not n or n == c or n == "名称待获取"):
                    codes.add(c)
        for sl in (res.get("daily_candidate_slots") or []):
            if isinstance(sl, dict):
                c = str(sl.get("code") or "").strip()
                n = str(sl.get("name") or "").strip()
                if c and (not n or n == c or n == "名称待获取"):
                    codes.add(c)
    if not codes:
        return items
    name_map = resolve_stock_names(list(codes))
    if not name_map:
        return items
    for entry in items:
        res = entry.get("result") if isinstance(entry, dict) else None
        if not isinstance(res, dict):
            continue
        for st in (res.get("stocks") or []):
            if isinstance(st, dict):
                c = str(st.get("code") or "").strip()
                n = str(st.get("name") or "").strip()
                if c in name_map and (not n or n == c or n == "名称待获取"):
                    st["name"] = name_map[c]
        for sl in (res.get("daily_candidate_slots") or []):
            if isinstance(sl, dict):
                c = str(sl.get("code") or "").strip()
                n = str(sl.get("name") or "").strip()
                if c in name_map and (not n or n == c or n == "名称待获取"):
                    sl["name"] = name_map[c]
    return items


@_native_get("/api/prediction-history")
def get_prediction_history(request: Request) -> Response:
    # The customer-facing list is compact by default. Full snapshots remain
    # available only when a caller explicitly requests summary=0; the UI loads
    # one full record through /api/prediction-history/:history_id on demand.
    summary_value = _query_value(request, "summary", None)
    summary_flag = summary_value is None or str(summary_value).strip().lower() in {"1", "true", "yes"}
    default_limit = 50 if summary_flag else 100
    limit = webui_core._safe_int(_query_value(request, "limit", str(default_limit)), default_limit,
                                 minimum=1, maximum=200)
    if summary_flag:
        items = _hydrate_history_stock_names(webui_core.PREDICTION_HISTORY_SERVICE.list_summaries(limit))
        return _json_response({"items": items, "summary_only": True})
    items = webui_core.PREDICTION_HISTORY_SERVICE.list(limit)
    # Re-apply the current per-stock feedback correction when an older
    # snapshot is reopened.  The saved base snapshot remains unchanged.
    items = _hydrate_history_stock_names(webui_core.STOCK_FEEDBACK_SERVICE.decorate_history(items))
    from webui.services.stock_review_presentation import review_display_copy
    return _json_response({"items": review_display_copy(items)})


@_native_get("/api/prediction-history/:history_id")
def get_prediction_history_detail(request: Request, history_id=None) -> Response:
    record_id = _path_param(request, "history_id", history_id)
    record = webui_core.PREDICTION_HISTORY_SERVICE.get(record_id)
    if record is None:
        return _json_response({"success": False, "error": "预测历史记录不存在"}, status_code=404)
    decorated = _hydrate_history_stock_names(webui_core.STOCK_FEEDBACK_SERVICE.decorate_history([record]))
    from analysis.health_indicator_hydrator import hydrate_stocks_health_indicators
    for entry in decorated:
        res = entry.get("result") if isinstance(entry, dict) else None
        if isinstance(res, dict) and isinstance(res.get("stocks"), list):
            hydrate_stocks_health_indicators(res["stocks"])
    from webui.services.stock_review_presentation import review_display_copy
    return _json_response({"success": True, "item": review_display_copy(decorated[0] if decorated else record)})


@_native_get("/api/stock/forecast-track")
def get_stock_forecast_track_api(request: Request) -> Response:
    raw_code = str(_query_value(request, "code", "") or "").strip()
    digits = "".join(ch for ch in raw_code if ch.isdigit())
    code = digits.zfill(6) if digits else raw_code
    anchor_date = str(_query_value(request, "anchor_date", "") or "").strip() or None
    days = webui_core._safe_int(_query_value(request, "days", "15"), 15, minimum=5, maximum=60)
    from analysis.forecast_track_service import get_stock_forecast_track
    payload = get_stock_forecast_track(code=code, anchor_date=anchor_date, days=days)
    status = 200 if payload.get("success") else 400
    return _json_response(payload, status_code=status)


@_native_get("/api/market/turnover-gate")
def get_market_turnover_gate_api(request: Request) -> Response:
    from analysis.market_turnover_gate import evaluate_market_turnover_gate
    return _json_response(evaluate_market_turnover_gate(allow_online=True))


@_native_post("/api/market/turnover-gate")
def update_market_turnover_gate_api(request: Request) -> Response:
    from analysis.market_turnover_gate import evaluate_market_turnover_gate, save_gate_config
    raw_body = getattr(request, "body", None) or "{}"
    if isinstance(raw_body, bytes):
        raw_body = raw_body.decode("utf-8", errors="ignore")
    try:
        body = json.loads(raw_body) if isinstance(raw_body, str) else (raw_body if isinstance(raw_body, dict) else {})
    except Exception:
        body = {}
    threshold = body.get("threshold_trillion")
    enabled = body.get("enabled")
    save_gate_config(
        threshold_trillion=float(threshold) if threshold is not None else None,
        enabled=bool(enabled) if enabled is not None else None,
    )
    return _json_response(evaluate_market_turnover_gate(allow_online=True))


@_native_get("/api/market/external-windvane")
def get_external_windvane_api(request: Request) -> Response:
    from analysis.external_market_service import fetch_external_windvane
    return _json_response(fetch_external_windvane())


@_native_get("/api/market/overnight-catalysts")
def get_overnight_catalysts_api(request: Request) -> Response:
    refresh = str(_query_value(request, "refresh", "0") or "").strip().lower() in {"1", "true", "yes"}
    from analysis.overnight_catalyst_service import scan_overnight_catalysts
    return _json_response(scan_overnight_catalysts(force_refresh=refresh))


@_native_get("/api/market/watchlist-freeze-status")
def get_watchlist_freeze_status_api(request: Request) -> Response:
    from analysis.forecast_track_service import get_watchlist_freeze_status
    return _json_response(get_watchlist_freeze_status())


@_native_get("/api/market/watchlist-print-summary")
def get_watchlist_print_summary_api(request: Request) -> Response:
    """Return a 1-page printable summary table of all watchlist stocks' latest frozen forecasts."""
    import sqlite3 as _sqlite3
    from datetime import datetime as _dt
    from analysis.mine_sweeper import resolve_stock_names
    from analysis.overnight_catalyst_service import parse_catalyst_payload_for_code
    from data_store.connection import db_path as _db_path

    wl_items = webui_core.WATCHLIST_SERVICE.list_items()
    codes = [
        "".join(ch for ch in str(it.get("code") or "") if ch.isdigit()).zfill(6)
        for it in (wl_items or [])
        if str(it.get("code") or "").strip()
    ]
    name_map = resolve_stock_names(codes) if codes else {}
    rows_out: list[dict[str, Any]] = []
    latest_anchor = ""
    cat_payload: dict[str, Any] | None = None
    conn = _sqlite3.connect(str(_db_path()), timeout=10.0)
    conn.row_factory = _sqlite3.Row
    try:
        crow = conn.execute(
            "SELECT payload_json FROM overnight_catalyst_cache ORDER BY updated_at DESC LIMIT 1"
        ).fetchone()
        if crow and crow["payload_json"]:
            try:
                cat_payload = json.loads(crow["payload_json"])
            except Exception:
                cat_payload = None
        for code in codes:
            trow = conn.execute(
                """
                SELECT anchor_date, created_at, direction, anchor_close,
                       target_1d, target_2d, target_3d,
                       support_price, resistance_price, summary
                FROM stock_forecast_tracks
                WHERE code = ?
                ORDER BY anchor_date DESC, created_at DESC
                LIMIT 1
                """,
                (code,),
            ).fetchone()
            cat_info = parse_catalyst_payload_for_code(cat_payload, code) if cat_payload else {}
            if trow:
                ad = str(trow["anchor_date"] or "")
                if ad > latest_anchor:
                    latest_anchor = ad
                ac = float(trow["anchor_close"] or 0.0)
                t1 = float(trow["target_1d"] or 0.0)
                t1_pct = round((t1 / ac - 1.0) * 100.0, 2) if ac > 0 else None
                rows_out.append({
                    "code": code,
                    "name": name_map.get(code, code),
                    "anchor_date": ad,
                    "created_at": str(trow["created_at"] or ""),
                    "anchor_close": round(ac, 2) if ac > 0 else None,
                    "direction": str(trow["direction"] or "震荡"),
                    "target_1d": round(t1, 2) if t1 > 0 else None,
                    "target_1d_pct": t1_pct,
                    "support_price": round(float(trow["support_price"]), 2) if trow["support_price"] is not None else None,
                    "resistance_price": round(float(trow["resistance_price"]), 2) if trow["resistance_price"] is not None else None,
                    "catalyst_label": str(cat_info.get("catalyst_label") or "无"),
                    "catalyst_headline": str(cat_info.get("catalyst_headline") or ""),
                    "summary": str(trow["summary"] or ""),
                })
            else:
                rows_out.append({
                    "code": code,
                    "name": name_map.get(code, code),
                    "anchor_date": "",
                    "created_at": "",
                    "anchor_close": None,
                    "direction": "待冻结",
                    "target_1d": None,
                    "target_1d_pct": None,
                    "support_price": None,
                    "resistance_price": None,
                    "catalyst_label": str(cat_info.get("catalyst_label") or "无"),
                    "catalyst_headline": str(cat_info.get("catalyst_headline") or ""),
                    "summary": "尚未冻结预测记录",
                })
    finally:
        conn.close()
    return _json_response({
        "success": True,
        "generated_at": _dt.now().strftime("%Y-%m-%d %H:%M:%S"),
        "anchor_date": latest_anchor,
        "model_version": "Lumo-A股低波反转+隔夜催化v2(±1.0%统一阈值)",
        "total": len(rows_out),
        "rows": rows_out,
    })


_WATCHLIST_FREEZE_LOCK = threading.Lock()
_WATCHLIST_FREEZE_RUNNING = False


@_native_post("/api/market/watchlist-freeze-run")
def run_watchlist_freeze_api(request: Request) -> Response:
    global _WATCHLIST_FREEZE_RUNNING
    from analysis.forecast_track_service import batch_freeze_watchlist_tracks, get_watchlist_freeze_status
    with _WATCHLIST_FREEZE_LOCK:
        if _WATCHLIST_FREEZE_RUNNING:
            st = get_watchlist_freeze_status()
            st["running"] = True
            st["message"] = "已有自选冻结任务正在后台运行中，请勿重复触发。"
            return _json_response(st)
        _WATCHLIST_FREEZE_RUNNING = True

    def _bg():
        global _WATCHLIST_FREEZE_RUNNING
        try:
            batch_freeze_watchlist_tracks()
        finally:
            with _WATCHLIST_FREEZE_LOCK:
                _WATCHLIST_FREEZE_RUNNING = False

    threading.Thread(target=_bg, name="watchlist-freeze-bg", daemon=True).start()
    st = get_watchlist_freeze_status()
    st["running"] = True
    st["message"] = "已启动后台自选冻结任务，完成后自动更新状态。"
    return _json_response(st)


@_native_post("/api/prediction-history/:history_id/score")
def rate_prediction_history(request: Request, history_id=None) -> Response:
    payload = _request_json(request) or {}
    score = webui_core._safe_int(payload.get("score"), None, minimum=1, maximum=5)
    if score is None:
        return _json_response({"success": False, "error": "评分必须是 1 到 5 分"}, status_code=400)
    note = str(payload.get("note") or "").strip()
    if len(note) > 500:
        return _json_response({"success": False, "error": "评分说明最多 500 个字符"}, status_code=400)
    record = webui_core.PREDICTION_HISTORY_SERVICE.rate(
        _path_param(request, "history_id", history_id), score, note
    )
    if record is None:
        return _json_response({"success": False, "error": "预测历史记录不存在或已移除"}, status_code=404)
    return _json_response({"success": True, "item": record})


@_native_post("/api/prediction-history/:history_id/stock/:stock_code/feedback")
def rate_prediction_history_stock(request: Request, history_id=None, stock_code=None) -> Response:
    """Record a per-stock 差/中/优秀 label after a completed review only."""
    review_id = _path_param(request, "history_id", history_id)
    raw_code = _path_param(request, "stock_code", stock_code)
    normalized = webui_core.normalize_stock_codes([raw_code])
    if not normalized:
        return _json_response({"success": False, "error": "股票代码无效"}, status_code=400)
    payload = _request_json(request) or {}
    label = str(payload.get("label") or "").strip().lower()
    if label not in {"poor", "fair", "excellent"}:
        return _json_response({"success": False, "error": "反馈必须是差、中或优秀（poor/fair/excellent）"}, status_code=400)
    note = str(payload.get("note") or "").strip()
    if len(note) > 500:
        return _json_response({"success": False, "error": "反馈说明最多 500 个字符"}, status_code=400)
    base_score = payload.get("base_score")
    try:
        base_score = float(base_score) if base_score is not None else None
    except (TypeError, ValueError):
        base_score = None
    history = webui_core.PREDICTION_HISTORY_SERVICE.get(review_id)
    try:
        feedback = webui_core.STOCK_FEEDBACK_SERVICE.record(
            review_id=review_id,
            stock_code=normalized[0],
            label=label,
            history_record=history,
            base_score=base_score,
            note=note,
        )
    except ValueError as exc:
        return _json_response({"success": False, "error": str(exc)}, status_code=409)
    return _json_response({"success": True, "feedback": feedback})


@_native_post("/api/prediction-history/:history_id/remove")
def remove_prediction_history(request: Request, history_id=None) -> Response:
    removed = webui_core.PREDICTION_HISTORY_SERVICE.remove(
        _path_param(request, "history_id", history_id)
    )
    if not removed:
        return _json_response({"success": False, "error": "预测历史记录不存在或已移除"}, status_code=404)
    return _json_response({"success": True, "removed": True})


@_native_get("/api/ui-action-triggers")
def list_ui_action_triggers(request: Request) -> Response:
    import sqlite3
    from datetime import datetime
    from zoneinfo import ZoneInfo

    scope_id = webui_core.JOB_SERVICE._scope_id()
    try:
        events = webui_core.JOB_STORE.list_ui_action_triggers(scope_id=scope_id, limit=100)
        events.extend(webui_core.JOB_STORE.list_ui_action_triggers(scope_id="system", limit=30))
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
        return _json_response({"success": False, "error": "trigger_history_unavailable", "detail": str(exc)}, status_code=503)
    events.sort(key=lambda item: str(item.get("triggered_at") or ""), reverse=True)
    return _json_response({
        "success": True,
        "today": datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat(),
        "catalog": UI_ACTION_TRIGGER_CATALOG,
        "events": events[:120],
    })


@_native_post("/api/ui-action-triggers/trigger")
def record_ui_action_trigger(request: Request) -> Response:
    import sqlite3
    payload = _request_json(request)
    action_key = str(payload.get("action_key") or "").strip()
    if action_key not in UI_ACTION_TRIGGER_KEYS:
        return _json_response({"success": False, "error": "unknown_action_key"}, status_code=400)
    target = str(payload.get("target") or "").strip()[:48] or None
    try:
        event = webui_core.JOB_STORE.record_ui_action_trigger(
            action_key,
            scope_id=webui_core.JOB_SERVICE._scope_id(),
            trigger_source="button",
            target=target,
        )
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
        return _json_response({"success": False, "error": "trigger_history_write_failed", "detail": str(exc)}, status_code=503)
    return _json_response({"success": True, "event": event})


@_native_get("/api/jobs")
def list_jobs(request: Request) -> Response:
    return _json_response({"jobs": webui_core._get_job_summary_snapshot()})


@_native_get("/api/jobs/:job_id")
def get_job(request: Request, job_id=None) -> Response:
    job = webui_core._get_job_snapshot(_path_param(request, "job_id", job_id))
    if not job:
        return _json_response({"error": "Job not found"}, status_code=404)
    result = job.get("result") if isinstance(job, dict) else None
    stocks = result.get("stocks") if isinstance(result, dict) else None
    if isinstance(stocks, list):
        from analysis.health_indicator_hydrator import hydrate_stocks_health_indicators
        hydrate_stocks_health_indicators(stocks)
        from webui.services.short_term_replay_service import load_latest_short_term_replay

        for stock in stocks:
            if not isinstance(stock, dict) or not stock.get("code"):
                continue
            replay = load_latest_short_term_replay(stock["code"], webui_core.USER_ROOT)
            if replay:
                stock["historical_replay"] = replay
    from webui.services.stock_review_presentation import review_display_copy
    return _json_response({"job": review_display_copy(job)})


def _safe_portfolio_user_id(value: Any) -> bool:
    """Accept only one conservative, non-device Windows path component."""
    if (not isinstance(value, str) or not value or value in {".", ".."}
            or value != value.strip() or value.endswith((".", " "))
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", value)):
        return False
    device_stem = value.split(".", 1)[0].upper()
    return device_stem not in {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$",
                               *(f"COM{n}" for n in range(1, 10)),
                               *(f"LPT{n}" for n in range(1, 10))}


def _portfolio_user_context():
    """Return only the fixed local legacy identity and existing data root."""
    from webui.services.user_context import current_user_id

    user_id = current_user_id()
    if not _safe_portfolio_user_id(user_id):
        return None, None
    return user_id, _portfolio_readonly_tenant_root(user_id)


_PORTFOLIO_IDENTITY_OVERRIDE_FIELDS = frozenset({
    "user_id", "tenant_id", "_user_id", "actor_id", "created_by", "owner_id", "account_id",
})


def _portfolio_secure_open_directory(path: Path, expected_identity=None):
    """Open a service-owned directory without following unsafe path components."""
    import stat

    if (expected_identity is not None
            and (not isinstance(expected_identity, tuple) or len(expected_identity) != 2
                 or any(type(value) is not int or value < 0 for value in expected_identity))):
        return None
    if (not isinstance(path, Path) or not path.is_absolute()
            or any(part in {"", ".", ".."} for part in path.parts[1:])):
        return None
    if os.name == "nt":
        from webui.services.portfolio_local_readers import _validate_no_reparse_components
        try:
            root = _validate_no_reparse_components(path)
            info = root.lstat()
            reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
            if (not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode)
                    or getattr(info, "st_file_attributes", 0) & reparse_flag):
                return None
            identity = (int(info.st_dev), int(info.st_ino))
            if expected_identity is not None and identity != expected_identity:
                return None
            # Windows directory descriptors do not provide the POSIX openat
            # contract; the shared reader revalidates this fixed root before,
            # during, and after its bounded history-file read.
            return None, identity
        except (OSError, RuntimeError, TypeError, ValueError):
            return None
    if (os.name != "posix" or not hasattr(os, "O_DIRECTORY")
            or not hasattr(os, "O_NOFOLLOW")
            or os.open not in getattr(os, "supports_dir_fd", set())
            or not hasattr(os, "geteuid") or os.geteuid() == 0):
        return None
    directory_access = getattr(os, "O_PATH", os.O_RDONLY)
    flags = directory_access | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    descriptor = None
    keep_descriptor = False
    try:
        descriptor = os.open(path.anchor, flags)
        for component in path.parts[1:]:
            child = None
            try:
                child = os.open(component, flags, dir_fd=descriptor)
                info = os.fstat(child)
                if not stat.S_ISDIR(info.st_mode):
                    return None
                # A different local UID must not be able to rename any traversed
                # component after this check. Root-owned sticky directories are
                # safe for private per-user descendants; same-UID processes remain
                # inside the service account trust boundary.
                sticky_root_temp = info.st_uid == 0 and bool(info.st_mode & stat.S_ISVTX)
                if (info.st_uid not in {0, os.geteuid()}
                        or (info.st_mode & (stat.S_IWGRP | stat.S_IWOTH)
                            and not sticky_root_temp)):
                    return None
                parent = descriptor
                descriptor = child
                child = None
                os.close(parent)
            finally:
                if child is not None:
                    os.close(child)
        info = os.fstat(descriptor)
        if (not stat.S_ISDIR(info.st_mode)
                or info.st_uid != os.geteuid()
                or info.st_mode & (stat.S_IWGRP | stat.S_IWOTH)):
            return None
        identity = (info.st_dev, info.st_ino)
        if expected_identity is not None and identity != expected_identity:
            return None
        keep_descriptor = True
        return descriptor, identity
    except (OSError, TypeError, ValueError):
        return None
    finally:
        if descriptor is not None and not keep_descriptor:
            os.close(descriptor)


def _portfolio_readonly_tenant_root_ref(user_id: str, expected_identity=None):
    """Return an existing tenant path and its identity from a no-follow open."""
    if not _safe_portfolio_user_id(user_id):
        return None
    base = Path(os.environ.get("KRONOS_USER_DIR") or webui_core.USER_ROOT).expanduser()
    if not base.is_absolute() or any(part == ".." for part in base.parts):
        return None
    candidate = base if user_id == "legacy" else base / "accounts" / user_id
    try:
        root = Path(os.path.abspath(str(candidate)))
        opened = _portfolio_secure_open_directory(root, expected_identity)
        if opened is None:
            return None
        descriptor, identity = opened
        if descriptor is not None:
            os.close(descriptor)
        return root, identity
    except (OSError, RuntimeError, TypeError, ValueError):
        return None


def _portfolio_readonly_tenant_root(user_id: str) -> Path | None:
    """Resolve an existing account root without creating directories or stores."""
    root_ref = _portfolio_readonly_tenant_root_ref(user_id)
    return root_ref[0] if root_ref is not None else None


def _portfolio_history_rows_readonly(root: Path, expected_root_identity: tuple[int, int]) -> list[dict[str, Any]]:
    """Read the tenant's bounded prediction-history JSON without creating it."""
    import stat
    from webui.services.portfolio_local_readers import MAX_HISTORY_BYTES

    if os.name == "nt":
        from webui.services.portfolio_local_readers import _read_history_windows
        payload = _read_history_windows(root, expected_root_identity)

        def reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
            result: dict[str, Any] = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError("prediction_history_duplicate_json_key")
                result[key] = value
            return result

        def reject_non_finite_constant(value: str) -> None:
            raise ValueError(f"prediction_history_non_finite_json_number:{value}")

        rows = json.loads(payload.decode("utf-8-sig"), object_pairs_hook=reject_duplicate_keys,
                          parse_constant=reject_non_finite_constant)
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise ValueError("prediction_history_root_or_row_invalid")
        return rows

    opened_root = _portfolio_secure_open_directory(root, expected_root_identity)
    if opened_root is None:
        raise ValueError("prediction_history_tenant_root_identity_mismatch")
    max_bytes = MAX_HISTORY_BYTES
    dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    file_flags = (os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_NONBLOCK", 0)
                  | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_BINARY", 0))
    root_fd, opened_identity = opened_root
    if opened_identity != expected_root_identity:
        os.close(root_fd)
        raise ValueError("prediction_history_tenant_root_identity_mismatch")
    data_fd = None
    descriptor = None
    try:
        try:
            data_fd = os.open("data", dir_flags, dir_fd=root_fd)
        except FileNotFoundError:
            return []
        try:
            descriptor = os.open("prediction_history.json", file_flags, dir_fd=data_fd)
        except FileNotFoundError:
            return []
        opened = os.fstat(descriptor)
        if not stat.S_ISREG(opened.st_mode) or opened.st_size < 0 or opened.st_size > max_bytes:
            raise ValueError("prediction_history_path_or_size_invalid")
        chunks: list[bytes] = []
        remaining = max_bytes + 1
        while remaining:
            chunk = os.read(descriptor, min(1024 * 1024, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        payload = b"".join(chunks)
        after = os.fstat(descriptor)
        before_identity = (opened.st_dev, opened.st_ino, opened.st_size,
                           getattr(opened, "st_mtime_ns", None), getattr(opened, "st_ctime_ns", None))
        after_identity = (after.st_dev, after.st_ino, after.st_size,
                          getattr(after, "st_mtime_ns", None), getattr(after, "st_ctime_ns", None))
        if (len(payload) > max_bytes or not stat.S_ISREG(after.st_mode)
                or before_identity != after_identity):
            raise ValueError("prediction_history_changed_or_unsafe_during_read")
    finally:
        if descriptor is not None:
            os.close(descriptor)
        if data_fd is not None:
            os.close(data_fd)
        os.close(root_fd)

    def reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("prediction_history_duplicate_json_key")
            result[key] = value
        return result

    def reject_non_finite_constant(value: str) -> None:
        raise ValueError(f"prediction_history_non_finite_json_number:{value}")

    rows = json.loads(payload.decode("utf-8-sig"), object_pairs_hook=reject_duplicate_keys,
                       parse_constant=reject_non_finite_constant)
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ValueError("prediction_history_root_or_row_invalid")
    return rows


def _portfolio_query_candidate_binding(*, user_id: str, root: Path,
                                        tenant_root_identity: tuple[int, int],
                                        history_id: str, as_of: str) -> dict[str, Any]:
    """Recompute an explicit query-save candidate snapshot from one tenant record."""
    from analysis.portfolio.contracts import build_candidate_snapshot
    from webui.services.portfolio_local_readers import PortfolioLocalCandidateReader

    reader = PortfolioLocalCandidateReader(
        trusted_tenant_root=root,
        trusted_tenant_id=user_id,
        expected_tenant_root_identity=tenant_root_identity,
        history_record_id=history_id,
        as_of=as_of,
        trusted_receipt_key=os.environ.get("C5_HISTORY_RECEIPT_KEY"),
    )
    evidence = reader.read_candidate_evidence()
    raw_evidence = evidence.get("raw_evidence")
    history_content_sha256 = None
    if isinstance(raw_evidence, dict):
        import hashlib
        canonical_evidence = json.dumps(
            raw_evidence, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
        history_content_sha256 = hashlib.sha256(canonical_evidence).hexdigest()
    requested = evidence.get("requested_codes")
    requested = requested if isinstance(requested, list) else []
    evidence_rows = evidence.get("candidates")
    evidence_rows = evidence_rows if isinstance(evidence_rows, list) else []
    records: list[dict[str, Any]] = []
    fully_ready = (evidence.get("complete") is True and evidence.get("c1_ready") is True
                   and evidence.get("c1_adapter_usable") is True)
    for row in evidence_rows:
        if not isinstance(row, dict):
            records.append({"code": None, "status": "failed", "coverage": {
                "reason_codes": ["candidate_evidence_row_invalid"]}})
            continue
        code = row.get("code")
        if code is None:
            code = row.get("requested_code")
        records.append({
            "code": code,
            "status": "ready" if fully_ready and row.get("disposition") == "evidence_present" else "failed",
            "score": row.get("score"),
            "assessment_ref": row.get("assessment_ref"),
            "received_at": row.get("received_at"),
            "coverage": {
                "history_record_id": history_id,
                "history_content_sha256": history_content_sha256,
                "disposition": row.get("disposition"),
                "reason_codes": row.get("reason_codes", []),
                "assessment_sha256": row.get("assessment_sha256"),
                "first_available_at": row.get("first_available_at"),
                "first_available_semantics": row.get("first_available_semantics"),
                "source_refs": row.get("source_refs"),
                "trust_status": evidence.get("trust", {}).get("local_writer_receipt"),
            },
        })
    requested_unique = evidence.get("requested_unique_codes")
    requested_unique = requested_unique if isinstance(requested_unique, list) else []
    source_count = evidence.get("record_row_count")
    source_total = max(source_count, len(requested_unique)) if (
        isinstance(source_count, int) and not isinstance(source_count, bool) and source_count >= 0
    ) else len(requested_unique)
    snapshot = build_candidate_snapshot(
        source_id=f"query-save:{history_id}",
        source_kind="batch",
        as_of=as_of,
        requested_codes=requested,
        records=records,
        source_total=source_total,
        complete=fully_ready and source_count == len(records),
    )
    return {"evidence": evidence, "candidate_snapshot": snapshot,
            "candidate_records": records, "candidate_complete": fully_ready and source_count == len(records),
            "source_total": source_total}


def _portfolio_query_as_of(request: Request) -> str | None:
    pairs = _iter_query_pairs(getattr(request, "query_params", None))
    times = [value for key, value in pairs if key == "as_of"]
    return times[0] if len(times) == 1 else None


def _portfolio_preview_rows(rows: Any, fields: tuple[str, ...]) -> list[dict[str, Any]]:
    """Keep the full row denominator while omitting nested raw research payloads."""
    if not isinstance(rows, list):
        return []
    sanitized: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            sanitized.append({"disposition": "malformed", "reason_codes": ["preview_row_invalid"]})
            continue
        sanitized.append({key: row[key] for key in fields if key in row})
    return sanitized


@_native_get("/api/portfolio/query-save-history")
def list_portfolio_query_save_history(request: Request) -> Response:
    """List explicit tenant history IDs; never choose a default/latest source."""
    from webui.services.portfolio_local_readers import HISTORY_ID_PATTERN, POOL_SCHEMA

    from webui.services.user_context import current_user_id
    user_id = current_user_id()
    root_ref = _portfolio_readonly_tenant_root_ref(user_id)
    if root_ref is None:
        return _json_response({"success": False, "status": "blocked",
                               "reason_codes": ["tenant_history_root_unavailable"]}, status_code=503)
    root, tenant_root_identity = root_ref
    pairs = _iter_query_pairs(getattr(request, "query_params", None))
    limits = [value for key, value in pairs if key == "limit"]
    offsets = [value for key, value in pairs if key == "offset"]
    if len(limits) > 1 or len(offsets) > 1 or any(key not in {"limit", "offset"}
                                                   for key, _value in pairs):
        return _json_response({"success": False, "status": "blocked",
                               "reason_codes": ["history_pagination_parameter_invalid_or_duplicate"]},
                              status_code=400)
    try:
        limit = int(limits[0]) if limits else 50
        offset = int(offsets[0]) if offsets else 0
    except (TypeError, ValueError, OverflowError):
        return _json_response({"success": False, "status": "blocked",
                               "reason_codes": ["history_pagination_parameter_invalid"]}, status_code=400)
    if not 1 <= limit <= 100 or not 0 <= offset <= 100000:
        return _json_response({"success": False, "status": "blocked",
                               "reason_codes": ["history_pagination_parameter_out_of_bounds"]}, status_code=400)
    try:
        rows = _portfolio_history_rows_readonly(root, tenant_root_identity)
    except (OSError, ValueError, UnicodeDecodeError, json.JSONDecodeError, RecursionError):
        return _json_response({"success": False, "status": "blocked",
                               "reason_codes": ["tenant_history_read_unavailable"]}, status_code=503)
    items = []
    seen_ids: set[str] = set()
    duplicate_ids: set[str] = set()
    for row in rows:
        history_id = row.get("id")
        if isinstance(history_id, str) and HISTORY_ID_PATTERN.fullmatch(history_id):
            if history_id in seen_ids:
                duplicate_ids.add(history_id)
            seen_ids.add(history_id)
        pool = row.get("portfolio_candidate_pool")
        pool = pool if isinstance(pool, dict) else {}
        requested = pool.get("requested_codes")
        evidence_rows = pool.get("records")
        items.append({
            "history_id": history_id if isinstance(history_id, str) else None,
            "job_id": row.get("job_id") if isinstance(row.get("job_id"), str) else None,
            "created_at": row.get("created_at") if isinstance(row.get("created_at"), str) else None,
            "start_date": row.get("start_date") if isinstance(row.get("start_date"), str) else None,
            "end_date": row.get("end_date") if isinstance(row.get("end_date"), str) else None,
            "history_schema": pool.get("schema_version") if isinstance(pool.get("schema_version"), str) else None,
            "candidate_pool_versioned": pool.get("schema_version") == POOL_SCHEMA,
            "requested_count": len(requested) if isinstance(requested, list) else None,
            "saved_record_count": len(evidence_rows) if isinstance(evidence_rows, list) else None,
            "selection_status": "blocked_duplicate_history_id" if history_id in duplicate_ids else (
                "explicit_selection_required" if isinstance(history_id, str)
                and HISTORY_ID_PATTERN.fullmatch(history_id) else "history_id_invalid"),
            "effect_status": "not_confirmed",
        })
    for item in items:
        if item["history_id"] in duplicate_ids:
            item["selection_status"] = "blocked_duplicate_history_id"
    return _json_response({"success": True, "items": items[offset:offset + limit],
                           "total_history_records": len(items), "offset": offset,
                           "limit": limit, "has_more": offset + limit < len(items),
                           "invalid_history_id_count": sum(item["selection_status"] == "history_id_invalid"
                                                            for item in items),
                           "duplicate_history_id_count": len(duplicate_ids),
                           "effect_status": "not_confirmed"})


@_native_get("/api/portfolio/query-save-history/:history_id/preview")
def preview_portfolio_query_save_history(request: Request, history_id=None) -> Response:
    from webui.services.portfolio_local_readers import HISTORY_ID_PATTERN
    from webui.services.user_context import current_user_id
    user_id = current_user_id()
    root_ref = _portfolio_readonly_tenant_root_ref(user_id)
    if root_ref is None:
        return _json_response({"success": False, "status": "blocked",
                               "reason_codes": ["tenant_history_root_unavailable"]}, status_code=503)
    root, tenant_root_identity = root_ref
    selected_id = _path_param(request, "history_id", history_id)
    if not isinstance(selected_id, str) or not HISTORY_ID_PATTERN.fullmatch(selected_id):
        return _json_response({"success": False, "status": "blocked",
                               "reason_codes": ["history_id_invalid"]}, status_code=400)
    as_of = _portfolio_query_as_of(request)
    pairs = _iter_query_pairs(getattr(request, "query_params", None))
    if (len([value for key, value in pairs if key == "as_of"]) != 1
            or any(key != "as_of" for key, _value in pairs) or as_of is None):
        return _json_response({"success": False, "status": "blocked",
                               "reason_codes": ["preview_requires_one_explicit_as_of"]}, status_code=400)
    try:
        binding = _portfolio_query_candidate_binding(
            user_id=user_id, root=root, tenant_root_identity=tenant_root_identity,
            history_id=selected_id, as_of=as_of)
    except (OSError, ValueError, TypeError, RuntimeError, OverflowError, RecursionError):
        return _json_response({"success": False, "status": "blocked",
                               "reason_codes": ["query_save_preview_unavailable"]}, status_code=503)
    evidence = binding["evidence"]
    snapshot = binding["candidate_snapshot"]
    return _json_response({
        "success": True,
        "history_id": selected_id,
        "source_id": f"query-save:{selected_id}",
        "source_kind": "batch",
        "as_of": snapshot.get("as_of"),
        "candidate_snapshot_id": snapshot.get("snapshot_id"),
        "candidate_input_hash": snapshot.get("input_hash"),
        "status": "blocked" if not evidence.get("c1_ready") else snapshot.get("status"),
        "complete": evidence.get("complete") is True,
        "c1_ready": evidence.get("c1_ready") is True,
        "counts": snapshot.get("counts", {}),
        "requested_codes": evidence.get("requested_codes", []),
        "requested_dispositions": evidence.get("requested_dispositions", []),
        "candidates": _portfolio_preview_rows(evidence.get("candidates"), (
            "ordinal", "requested_code", "parser_normalized_code", "code", "disposition",
            "reason_codes", "record_version", "assessment_ref", "assessment_sha256",
            "assessment_hash_integrity", "assessment_status", "score", "decision_score",
            "score_validation_status", "source_refs", "received_at", "first_available_at",
            "first_available_semantics",
        )),
        "record_row_count": evidence.get("record_row_count"),
        "record_row_dispositions": _portfolio_preview_rows(evidence.get("record_row_dispositions"), (
            "ordinal", "code", "disposition", "reason_codes",
        )),
        "result_row_summary": evidence.get("result_row_summary", {}),
        "diagnostics": evidence.get("diagnostics", []),
        "trust": evidence.get("trust", {}),
        "effect_status": "not_confirmed",
    })


def _portfolio_service_for(root, *, candidate_reader=None, account_reader=None, price_reader=None):
    """Build C5 with explicit, fail-closed readers/adapters and tenant storage."""
    from data_store.portfolio_snapshot_repo import PortfolioSnapshotRepository
    from webui.services.portfolio_service import PortfolioService
    from webui.services.portfolio_snapshot_service import PortfolioSnapshotService

    repository = PortfolioSnapshotRepository(root / "data" / "portfolio_c5")
    # The host has no approved C1 readers or C2/C4 adapters registered yet.
    # Query-save history can supply a bound, research-only candidate snapshot;
    # account/price evidence remains explicitly unavailable until separately
    # reviewed adapters satisfy their protected contracts.
    snapshots = PortfolioSnapshotService(
        candidate_reader=candidate_reader,
        account_reader=account_reader,
        price_reader=price_reader,
    )
    return PortfolioService(snapshot_service=snapshots, repository=repository)


def _run_portfolio_build(job_id: str, params: dict[str, Any]) -> None:
    from webui.services.user_context import current_user_id, user_scope

    # BackgroundJobService captures this trusted ContextVar when the job is
    # created. Never select a tenant from mutable job params or fall back to
    # the shared/legacy service.
    trusted_user_id = current_user_id()
    if not _safe_portfolio_user_id(trusted_user_id):
        webui_core.logger.critical(
            "C5 job %s cannot be finalized: trusted tenant context is missing or invalid", job_id)
        return
    param_user_id = params.get("_user_id")
    jobs = None
    try:
        # Resolve the JobService from the trusted context first. A forged or
        # missing parameter tenant can then be terminally recorded in that
        # tenant's job store without requiring any filesystem root or touching
        # a worker/service factory.
        jobs = webui_core._account_proxy("JOB_SERVICE").for_user(trusted_user_id)
        if not _safe_portfolio_user_id(param_user_id) or param_user_id != trusted_user_id:
            jobs.update(job_id, status="failed", error="portfolio_job_tenant_identity_mismatch",
                        finished_at=webui_core.datetime.datetime.now().isoformat())
            return
        raw_root_identity = params.get("_tenant_root_identity")
        if (not isinstance(raw_root_identity, (list, tuple)) or len(raw_root_identity) != 2
                or any(type(value) is not int or value < 0 for value in raw_root_identity)):
            webui_core.logger.critical(
                "C5 job %s cannot be finalized: tenant-root identity is missing or invalid "
                "(tenant=%s)", job_id, trusted_user_id)
            return
        expected_root_identity = (raw_root_identity[0], raw_root_identity[1])
        root_ref = _portfolio_readonly_tenant_root_ref(
            trusted_user_id, expected_root_identity)
        if root_ref is None:
            webui_core.logger.critical(
                "C5 job %s cannot be finalized: trusted tenant root is unavailable or unsafe "
                "(tenant=%s)", job_id, trusted_user_id)
            return
        root, tenant_root_identity = root_ref
        with user_scope(trusted_user_id):
            source_id = params.get("source_id")
            history_id = params.get("_query_save_history_id")
            source_match = re.fullmatch(r"query-save:([0-9a-f]{32})", source_id or "")
            candidate_reader = None
            if source_match is not None and history_id == source_match.group(1):
                def candidate_reader(request_source_id: str, request_source_kind: str):
                    if request_source_id != source_id or request_source_kind != "batch":
                        raise ValueError("query_save_candidate_request_binding_mismatch")
                    bound = _portfolio_query_candidate_binding(
                        user_id=trusted_user_id, root=root, history_id=history_id,
                        tenant_root_identity=tenant_root_identity, as_of=params["as_of"])
                    evidence = bound["evidence"]
                    return {
                        "requested_codes": evidence.get("requested_codes", []),
                        "records": bound["candidate_records"],
                        "source_total": bound["source_total"],
                        "complete": bound["candidate_complete"],
                    }
            def execute_build(account_reader=None, price_reader=None):
                service = _portfolio_service_for(
                    root, candidate_reader=candidate_reader,
                    account_reader=account_reader, price_reader=price_reader)
                return service.build(
                    source_id=params["source_id"], source_kind=params["source_kind"],
                    as_of=params["as_of"],
                    candidate_snapshot_id=params["candidate_snapshot_id"],
                    candidate_input_hash=params["candidate_input_hash"],
                    returns=params["returns"],
                    risk_config=params["risk_config"], constraints=params["constraints"],
                    search=params["search"], allocation_method=params["allocation_method"],
                    forecast_inputs=params["forecast_inputs"], scenario_inputs=params["scenario_inputs"],
                    max_age_seconds=params["max_age_seconds"], persist=True,
                )

            reader_diagnostics: dict[str, Any]
            if candidate_reader is None:
                result = execute_build()
                reader_diagnostics = {
                    "status": "blocked",
                    "reason_codes": ["query_save_candidate_source_unavailable"],
                    "effect_status": "not_confirmed",
                }
            else:
                try:
                    from webui.services.portfolio_local_account_price_readers import (
                        PortfolioLocalAccountPriceReaders,
                    )
                    local_readers = PortfolioLocalAccountPriceReaders(
                        authenticated_tenant_id=trusted_user_id,
                        trusted_tenant_root=root,
                        as_of=params["as_of"],
                    )
                except Exception as exc:
                    result = execute_build()
                    reader_diagnostics = {
                        "status": "blocked",
                        "reason_codes": ["local_account_price_reader_initialization_failed"],
                        "diagnostic_class": type(exc).__name__,
                        "effect_status": "not_confirmed",
                    }
                else:
                    with local_readers.c1_readers() as reader_bindings:
                        result = execute_build(
                            reader_bindings["account_reader"], reader_bindings["price_reader"])
                        reader_diagnostics = reader_bindings["diagnostics"]
            stages = result.get("stages")
            if isinstance(stages, dict):
                stages["local_account_price_readers"] = reader_diagnostics
            finished = webui_core.datetime.datetime.now().isoformat()
            response = service.to_response(result)
            response["counts"] = result.get("counts", {})
            response["persistence_status"] = result.get("persistence_status", "confirmed"
                                                        if result.get("snapshot_id") else "not_confirmed")
            succeeded = result.get("status") == "ready" and bool(result.get("snapshot_id"))
            jobs.update(job_id, status="finished" if succeeded else "failed",
                        result=response,
                        error=None if succeeded else json.dumps({
                            "status": result.get("status", "blocked"),
                            "reason_codes": result.get("reason_codes", ["portfolio_build_blocked"]),
                            "stage_errors": result.get("stage_errors", []),
                            "counts": result.get("counts", {}),
                        }, ensure_ascii=False, sort_keys=True),
                        finished_at=finished)
    except Exception as exc:
        try:
            if jobs is None:
                jobs = webui_core._account_proxy("JOB_SERVICE").for_user(trusted_user_id)
            jobs.update(job_id, status="failed", error=f"portfolio_build_failed:{type(exc).__name__}",
                        finished_at=webui_core.datetime.datetime.now().isoformat())
        except Exception as persist_exc:
            webui_core.logger.critical(
                "C5 job %s failed and tenant-scoped terminal state could not be persisted "
                "(tenant=%s, worker_error=%s, persistence_error=%s)",
                job_id, trusted_user_id, type(exc).__name__, type(persist_exc).__name__)


@_native_post("/api/portfolio/build")
def build_portfolio(request: Request) -> Response:
    """Queue an isolated C5 research build; missing evidence remains blocked."""
    user_id, _root = _portfolio_user_context()
    if user_id is None:
        return _json_response({"success": False, "status": "blocked",
                               "reason_codes": ["trusted_user_scope_required"]}, status_code=503)
    payload = _request_json(request)
    if any(field in payload for field in _PORTFOLIO_IDENTITY_OVERRIDE_FIELDS):
        return _json_response({"success": False, "status": "blocked",
                               "reason_codes": ["request_identity_override_forbidden"]}, status_code=400)
    candidate_snapshot_id = payload.get("candidate_snapshot_id")
    candidate_input_hash = payload.get("candidate_input_hash")
    if candidate_snapshot_id is None or candidate_input_hash is None:
        return _json_response({"success": False, "status": "blocked",
                               "reason_codes": ["candidate_binding_pair_incomplete"]}, status_code=422)

    binding_errors: list[str] = []
    snapshot_id_valid = (
        isinstance(candidate_snapshot_id, str)
        and re.fullmatch(r"candidate-v1:[0-9a-f]{64}", candidate_snapshot_id) is not None
    )
    input_hash_valid = (
        isinstance(candidate_input_hash, str)
        and re.fullmatch(r"[0-9a-f]{64}", candidate_input_hash) is not None
    )
    if not snapshot_id_valid:
        binding_errors.append("candidate_snapshot_id_format_invalid")
    if not input_hash_valid:
        binding_errors.append("candidate_input_hash_format_invalid")
    if (snapshot_id_valid and input_hash_valid
            and candidate_snapshot_id != f"candidate-v1:{candidate_input_hash}"):
        binding_errors.append("candidate_binding_id_hash_disagree")
    if binding_errors:
        return _json_response({"success": False, "status": "blocked",
                               "reason_codes": binding_errors}, status_code=422)

    required = ("source_id", "source_kind", "as_of", "returns", "risk_config",
                "constraints", "search", "allocation_method", "forecast_inputs", "scenario_inputs")
    if any(key not in payload for key in required):
        return _json_response({"success": False, "status": "blocked",
                               "reason_codes": ["portfolio_request_fields_missing"]}, status_code=422)
    objects = ("returns", "risk_config", "constraints", "search", "forecast_inputs", "scenario_inputs")
    if (not all(isinstance(payload.get(key), dict) for key in objects)
            or not all(isinstance(payload.get(key), str) and payload[key].strip()
                       for key in ("source_id", "source_kind", "as_of", "allocation_method"))):
        return _json_response({"success": False, "status": "blocked",
                               "reason_codes": ["portfolio_request_fields_invalid"]}, status_code=422)

    query_source_match = re.fullmatch(r"query-save:([0-9a-f]{32})", payload["source_id"])
    if query_source_match is None or payload["source_kind"] != "batch":
        return _json_response({"success": False, "status": "blocked",
                               "reason_codes": ["explicit_query_save_history_source_required"]},
                              status_code=422)
    readonly_root_ref = _portfolio_readonly_tenant_root_ref(user_id)
    if readonly_root_ref is None:
        return _json_response({"success": False, "status": "blocked",
                               "reason_codes": ["tenant_history_root_unavailable"]}, status_code=503)
    readonly_root, tenant_root_identity = readonly_root_ref
    try:
        bound = _portfolio_query_candidate_binding(
            user_id=user_id, root=readonly_root, tenant_root_identity=tenant_root_identity,
            history_id=query_source_match.group(1), as_of=payload["as_of"])
    except (OSError, ValueError, TypeError, RuntimeError, OverflowError, RecursionError):
        return _json_response({"success": False, "status": "blocked",
                               "reason_codes": ["query_save_candidate_binding_unavailable"]}, status_code=503)
    actual_candidate = bound["candidate_snapshot"]
    if (actual_candidate.get("snapshot_id") != candidate_snapshot_id
            or actual_candidate.get("input_hash") != candidate_input_hash):
        return _json_response({"success": False, "status": "blocked",
                               "reason_codes": ["candidate_binding_does_not_match_selected_history"]},
                              status_code=409)
    evidence = bound["evidence"]
    if (evidence.get("complete") is not True or evidence.get("c1_ready") is not True
            or evidence.get("c1_adapter_usable") is not True
            or bound.get("candidate_complete") is not True):
        return _json_response({
            "success": False,
            "status": "blocked",
            "reason_codes": ["selected_query_save_is_not_a_c1_ready_candidate_source"],
            "candidate_diagnostics": evidence.get("diagnostics", []),
            "effect_status": "not_confirmed",
        }, status_code=422)

    import hashlib
    attempt_id = payload.get("retry_attempt_id")
    if attempt_id is not None and (not isinstance(attempt_id, str) or not attempt_id.strip()
                                   or len(attempt_id) > 128):
        return _json_response({"success": False, "reason_codes": ["retry_attempt_id_invalid"]}, status_code=422)
    identity_request = {key: value for key, value in payload.items() if key != "retry_attempt_id"}
    identity_request["candidate_snapshot_id"] = candidate_snapshot_id
    identity_request["candidate_input_hash"] = candidate_input_hash
    identity_request["_tenant_root_identity"] = list(tenant_root_identity)
    identity = {"user_id": user_id, "request": identity_request}
    request_hash = hashlib.sha256(json.dumps(
        identity, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        default=str).encode("utf-8")).hexdigest()
    params = {**payload,
              "candidate_snapshot_id": candidate_snapshot_id,
              "candidate_input_hash": candidate_input_hash,
              "max_age_seconds": payload.get("max_age_seconds", 86400),
              "_user_id": user_id, "_request_hash": request_hash,
              "_tenant_root_identity": list(tenant_root_identity),
              "_query_save_history_id": (query_source_match.group(1)
                                         if query_source_match is not None else None)}
    idempotency_identity = request_hash + ":" + (attempt_id or "initial")
    params["_idempotency_identity"] = idempotency_identity
    jobs = webui_core._account_proxy("JOB_SERVICE").for_user(user_id)
    job, created = jobs.start_idempotent(
        "portfolio_c5_build", params, _run_portfolio_build,
        key_name="_idempotency_identity", key_value=idempotency_identity,
    )
    if not created and job.get("status") in {"failed", "cancelled"}:
        return _json_response({"success": False, "status": "failed",
                               "job_id": job["id"],
                               "reason_codes": ["retry_attempt_id_required" if attempt_id is None
                                                else "new_retry_attempt_id_required"],
                               "retry_field": "retry_attempt_id"}, status_code=409)
    return _json_response({"success": True, "job_id": job["id"], "status": job["status"],
                           "reused": not created, "attempt_id": attempt_id or "initial",
                           "status_url": f"/api/portfolio/jobs/{job['id']}"},
                          status_code=202)


@_native_get("/api/portfolio/jobs/:job_id")
def get_portfolio_job(request: Request, job_id=None) -> Response:
    """Read only portfolio jobs from the caller's trusted tenant store."""
    user_id, root = _portfolio_user_context()
    if user_id is None or root is None:
        return _json_response({"success": False, "status": "blocked",
                               "reason_codes": ["trusted_user_scope_or_tenant_root_unavailable"]},
                              status_code=503)
    job = webui_core._account_proxy("JOB_SERVICE").for_user(user_id).get(
        _path_param(request, "job_id", job_id))
    if not job or job.get("type") != "portfolio_c5_build":
        return _json_response({"success": False, "reason_codes": ["portfolio_job_not_found"]}, status_code=404)
    result = job.get("result") if isinstance(job.get("result"), dict) else None
    portfolio_id = result.get("portfolio_id") if result else None
    return _json_response({"success": True, "job": {
        "id": job.get("id"), "status": job.get("status"),
        "progress": job.get("progress"), "progress_message": job.get("progress_message"),
        "portfolio_id": portfolio_id, "result": result,
        "error": job.get("error"), "created_at": job.get("created_at"),
        "finished_at": job.get("finished_at"),
    }})


@_native_get("/api/portfolio/:portfolio_id")
def get_portfolio(request: Request, portfolio_id=None) -> Response:
    user_id, root = _portfolio_user_context()
    if user_id is None or root is None:
        return _json_response({"success": False, "status": "blocked",
                               "reason_codes": ["trusted_user_scope_or_tenant_root_unavailable"]},
                              status_code=503)
    service = _portfolio_service_for(root)
    result = service.get(_path_param(request, "portfolio_id", portfolio_id))
    if result.get("status") == "unavailable":
        return _json_response({"success": False, "portfolio": result}, status_code=404)
    return _json_response({"success": True, "portfolio": service.to_response(result)})


@_native_post("/api/portfolio/:portfolio_id/review")
def append_portfolio_review(request: Request, portfolio_id=None) -> Response:
    user_id, root = _portfolio_user_context()
    if user_id is None or root is None:
        return _json_response({"success": False, "status": "blocked",
                               "reason_codes": ["trusted_user_scope_or_tenant_root_unavailable"]},
                              status_code=503)
    headers = getattr(request, "headers", None)
    key = headers.get("Idempotency-Key") if headers is not None and hasattr(headers, "get") else None
    payload = _request_json(request)
    if any(field in payload for field in _PORTFOLIO_IDENTITY_OVERRIDE_FIELDS):
        return _json_response({"success": False, "status": "blocked",
                               "reason_codes": ["request_identity_override_forbidden"]}, status_code=400)
    review_payload = dict(payload)
    review_payload["actor_id"] = user_id
    if not isinstance(key, str) or not key.strip():
        import hashlib
        key_material = json.dumps({"portfolio_id": _path_param(request, "portfolio_id", portfolio_id),
                                   "review": review_payload}, sort_keys=True, separators=(",", ":"),
                                  ensure_ascii=False, default=str).encode("utf-8")
        key = hashlib.sha256(key_material).hexdigest()
    service = _portfolio_service_for(root)
    result = service.append_review(_path_param(request, "portfolio_id", portfolio_id),
                                   review_payload, key.strip())
    if result.get("status") != "appended":
        return _json_response({"success": False, **result}, status_code=422)
    return _json_response({"success": True, **result})




@_native_get("/api/trading-clients")
def list_trading_clients(request: Request) -> Response:
    refresh = str(_query_value(request, "refresh", "") or "").lower() in {"1", "true", "yes"}
    return _json_response(webui_core.TRADING_CLIENT_SERVICE.discover_clients(refresh=refresh))


@_native_post("/api/trading-clients/open")
def open_trading_client(request: Request) -> Response:
    payload = _request_json(request)
    client_id = str(payload.get("client_id") or "").strip()
    target = payload.get("target") or {}
    if not client_id or not isinstance(target, dict):
        return _json_response({"success": False, "error": "参数不完整"}, status_code=400)
    result = webui_core.TRADING_CLIENT_SERVICE.open_target(client_id, target)
    return _json_response(result, status_code=200 if result.get("success") else 400)


def _capital_ranking_payload(request: Request, kind: str) -> dict[str, Any]:
    date = (_query_value(request, "date") or "").strip() or None
    start_date = (_query_value(request, "start_date") or "").strip() or None
    end_date = (_query_value(request, "end_date") or "").strip() or None
    mode = (_query_value(request, "mode") or "single").strip()
    if mode not in ("single", "aggregate"):
        mode = "single"
    days = webui_core._safe_int(_query_value(request, "days"), 1, minimum=1, maximum=120) or 1
    top_n = webui_core._safe_int(_query_value(request, "top"), 50, minimum=1, maximum=500) or 50
    with_quotes = str(_query_value(request, "quotes", "1")).strip().lower() not in ("0", "false", "no")
    no_quant = str(_query_value(request, "no_quant", "0")).strip().lower() in ("1", "true", "yes")
    svc = webui_core.CAPITAL_RANKINGS_SERVICE
    if kind == "moneyflow":
        return svc.moneyflow_ranking(
            date=date,
            days=days,
            top_n=top_n,
            mode=mode,
            with_quotes=with_quotes,
            start_date=start_date,
            end_date=end_date,
            no_quant=no_quant,
        )
    return svc.dragon_tiger_ranking(
        date=date,
        days=days,
        top_n=top_n,
        mode=mode,
        with_quotes=with_quotes,
        start_date=start_date,
        end_date=end_date,
        no_quant=no_quant,
    )


@_native_get("/api/capital-rankings/moneyflow")
def capital_rankings_moneyflow(request: Request) -> Response:
    return _json_response(_capital_ranking_payload(request, "moneyflow"))


@_native_get("/api/capital-rankings/dragon-tiger")
def capital_rankings_dragon_tiger(request: Request) -> Response:
    return _json_response(_capital_ranking_payload(request, "dragon_tiger"))


@_native_get("/api/capital-flow/persistence")
def capital_flow_persistence(request: Request) -> Response:
    """近 N 个交易日连续主力净流入候选(日频估算,非 Level-2 实时数据)。"""
    days = webui_core._safe_int(_query_value(request, "days"), 5, minimum=3, maximum=20) or 5
    min_days = webui_core._safe_int(_query_value(request, "min_days"), 3, minimum=2, maximum=20) or 3
    min_days = min(min_days, days)
    try:
        min_amount = float(_query_value(request, "min_daily_amount_wan") or 3000)
    except (TypeError, ValueError):
        min_amount = 3000
    min_amount = max(0, min(1000000, min_amount))
    limit = webui_core._safe_int(_query_value(request, "limit"), 12, minimum=1, maximum=100) or 12
    raw_codes = str(_query_value(request, "codes", "") or "")
    codes = [part.strip() for part in re.split(r"[,，;；\s]+", raw_codes) if part.strip()]
    invalid = [code for code in codes if not re.fullmatch(r"\d{6}(?:\.(?:SH|SZ|BJ))?", code, re.I)]
    if invalid:
        return _json_response({"status": "invalid", "reason": "股票代码需为 6 位 A 股代码。", "invalid_codes": invalid[:10]}, status_code=400)
    if len(codes) > 30:
        return _json_response({"status": "invalid", "reason": "单次最多查询 30 只股票。"}, status_code=400)
    return _json_response(webui_core.CAPITAL_FLOW_MONITOR_SERVICE.persistence_radar(
        days=days, min_consecutive_days=min_days, min_daily_amount_wan=min_amount,
        limit=limit, codes=codes or None,
    ))


@_native_post("/api/capital-rankings/backfill")
def capital_rankings_backfill(request: Request) -> Response:
    body = _request_json(request) or {}
    days = webui_core._safe_int(body.get("days"), 30, minimum=1, maximum=120) or 30
    kinds = body.get("kinds") if isinstance(body.get("kinds"), list) else ["moneyflow", "dragon_tiger"]
    params = {"days": days, "kinds": kinds}
    job = webui_core.JOB_SERVICE.start(
        "capital_backfill", params, webui_core._run_capital_backfill_job
    )
    return _json_response({
        "job_id": job["id"], "status": "queued",
        "job": webui_core._get_job_snapshot(job["id"]),
    })


@_native_get("/api/opportunity-report")
def opportunity_report_cards(request: Request) -> Response:
    file = (_query_value(request, "file") or "").strip()
    payload = webui_core.load_opportunity_report_cards(file)
    if payload is None:
        return _json_response({"error": "Report not found"}, status_code=404)
    return _json_response(payload)


@_native_get("/api/opportunity-canvas")
def opportunity_canvas(request: Request) -> Response:
    """投资机会画布按日切换:?run_id=N 优先,否则 ?date=YYYY-MM-DD 当日最新 run。"""
    run_id_raw = (_query_value(request, "run_id") or "").strip()
    date = (_query_value(request, "date") or "").strip()
    run_id = None
    if run_id_raw:
        try:
            run_id = int(run_id_raw)
        except (TypeError, ValueError):
            run_id = None
    fn = getattr(webui_core, "opportunity_canvas_payload", None)
    if not callable(fn):
        return _json_response({
            "nodes": [],
            "edges": [],
            "run": None,
            "meta": {"message": "全市场机会扫描已下线，请前往分析首页查看自选股研判"},
        })
    try:
        payload = fn(run_id=run_id, date=date or None)
    except Exception as exc:  # noqa: BLE001
        return _json_response({
            "nodes": [],
            "edges": [],
            "run": None,
            "meta": {"message": f"历史快照暂不可用：{exc}"},
        })
    if payload is None:
        return _json_response({
            "nodes": [],
            "edges": [],
            "run": None,
            "meta": {"message": "该日暂无机会画布记录"},
        })
    return _json_response(payload)


# ----------------------------- 风险·机遇 作战大屏 command center -----------------------------

@_native_get("/api/command-center/overview")
def command_center_overview(request: Request) -> Response:
    quotes_only = str(_query_value(request, "quotes_only", "") or "").lower() in {"1", "true", "yes"}
    date = (_query_value(request, "date") or "").strip() or None
    return _json_response(webui_core.command_center_overview(date=date, quotes_only=quotes_only))


@_native_post("/api/command-center/recompute")
def command_center_recompute(request: Request) -> Response:
    return _json_response(webui_core.start_command_center_recompute(), status_code=410)


@_native_get("/api/market-pulse")
def market_pulse(request: Request) -> Response:
    """指数风向 + 板块机会与拐点(总览页两个分区;盘中 30s 一拍独立刷新)。"""
    as_of = (_query_value(request, "as_of") or "").strip() or None
    force = str(_query_value(request, "refresh", "") or "").lower() in {"1", "true", "yes"}
    return _json_response(webui_core.MARKET_PULSE_SERVICE.payload(as_of=as_of, force=force))


# ----------------------------- 模拟盘 paper trading -----------------------------

@_native_get("/api/trading-plans")
def trading_plans(request: Request) -> Response:
    try:
        payload = webui_core.TRADING_PLAN_SERVICE.overview(
            scope=_query_value(request, "scope", "watchlist"),
            code=_query_value(request, "code") or None,
            offset=webui_core._safe_int(_query_value(request, "offset"), 0, minimum=0) or 0,
            limit=webui_core._safe_int(_query_value(request, "limit"), 10, minimum=1, maximum=20) or 10,
        )
        return _json_response(payload)
    except ValueError as exc:
        return _json_response({"error": str(exc)}, status_code=400)
    except Exception as exc:
        return _json_response({"error": str(exc)}, status_code=500)


@_native_post("/api/trading-plans/lock")
def trading_plan_lock(request: Request) -> Response:
    try:
        payload, status = webui_core.TRADING_PLAN_SERVICE.lock_plan(_request_json(request))
        return _json_response(payload, status_code=status)
    except ValueError as exc:
        return _json_response({"error": str(exc)}, status_code=400)
    except Exception as exc:
        return _json_response({"error": str(exc)}, status_code=500)

@_native_get("/api/paper/account")
def paper_account(request: Request) -> Response:
    return _json_response(webui_core.PAPER_TRADING_SERVICE.account_summary())


@_native_get("/api/paper/positions")
def paper_positions(request: Request) -> Response:
    return _json_response({"positions": webui_core.PAPER_TRADING_SERVICE.positions()})


@_native_get("/api/paper/orders")
def paper_orders(request: Request) -> Response:
    status = (_query_value(request, "status") or "").strip() or None
    return _json_response({"orders": webui_core.PAPER_TRADING_SERVICE.orders(status=status)})


@_native_get("/api/paper/trades")
def paper_trades(request: Request) -> Response:
    limit = webui_core._safe_int(_query_value(request, "limit"), 200, minimum=1, maximum=2000)
    return _json_response({"trades": webui_core.PAPER_TRADING_SERVICE.trades(limit=limit)})


@_native_get("/api/paper/stats")
def paper_stats(request: Request) -> Response:
    return _json_response(webui_core.PAPER_TRADING_SERVICE.stats())


@_native_post("/api/paper/order")
def paper_place_order(request: Request) -> Response:
    body = _request_json(request) or {}
    ts_code = str(body.get("ts_code") or body.get("code") or "").strip()
    if not ts_code:
        return _json_response({"error": "ts_code required"}, status_code=400)
    order = webui_core.PAPER_TRADING_SERVICE.place_order(
        ts_code,
        str(body.get("side") or "buy"),
        str(body.get("price_type") or "market"),
        qty=body.get("qty"),
        amount=body.get("amount"),
        limit_price=body.get("limit_price"),
        name=str(body.get("name") or ""),
        signal_id=body.get("signal_id"),
    )
    return _json_response({"order": order, "account": webui_core.PAPER_TRADING_SERVICE.account_summary()})


@_native_post("/api/paper/signal")
def paper_record_signal(request: Request) -> Response:
    body = _request_json(request) or {}
    ts_code = str(body.get("ts_code") or body.get("code") or "").strip()
    signal_id = str(body.get("signal_id") or "").strip()
    if not ts_code or not signal_id:
        return _json_response({"error": "ts_code and signal_id required"}, status_code=400)
    try:
        signal = webui_core.PAPER_TRADING_SERVICE.record_signal(
            ts_code,
            signal_id=signal_id,
            emitted_at=body.get("emitted_at"),
            valid_until=body.get("valid_until"),
            model_version=body.get("model_version"),
            rule_version=body.get("rule_version"),
            prediction_id=body.get("prediction_id"),
            evidence=body.get("evidence"),
            source=str(body.get("source") or "internal"),
        )
    except ValueError as exc:
        return _json_response({"error": str(exc)}, status_code=400)
    return _json_response({"signal": signal})


@_native_post("/api/paper/reconcile-lot")
def paper_reconcile_lot(request: Request) -> Response:
    body = _request_json(request) or {}
    try:
        result = webui_core.PAPER_TRADING_SERVICE.reconcile_legacy_position(
            body.get("ts_code") or body.get("code"),
            acquired_date=body.get("acquired_date"),
            qty=body.get("qty"),
            evidence_note=body.get("evidence_note") or "",
        )
    except ValueError as exc:
        return _json_response({"error": str(exc)}, status_code=400)
    return _json_response({"lot": result})


@_native_post("/api/paper/history-buy")
def paper_history_buy(request: Request) -> Response:
    body = _request_json(request) or {}
    ts_code = str(body.get("ts_code") or body.get("code") or "").strip()
    if not ts_code:
        return _json_response({"error": "ts_code required"}, status_code=400)
    order = webui_core.PAPER_TRADING_SERVICE.import_historical_buy(
        ts_code,
        name=str(body.get("name") or ""),
        price=body.get("price"),
        qty=body.get("qty"),
        trade_date=body.get("trade_date"),
    )
    return _json_response({"order": order, "account": webui_core.PAPER_TRADING_SERVICE.account_summary()})


@_native_post("/api/paper/order/:order_id/cancel")
def paper_cancel_order(request: Request, order_id=None) -> Response:
    oid = webui_core._safe_int(_path_param(request, "order_id", order_id), 0, minimum=0)
    if not oid:
        return _json_response({"error": "invalid order id"}, status_code=400)
    order = webui_core.PAPER_TRADING_SERVICE.cancel_order(oid)
    if order is None:
        return _json_response({"error": "order not found"}, status_code=404)
    return _json_response({"order": order})


@_native_post("/api/paper/reset")
def paper_reset(request: Request) -> Response:
    body = _request_json(request) or {}
    initial = body.get("initial_cash")
    return _json_response(webui_core.PAPER_TRADING_SERVICE.reset(initial_cash=initial))


@_native_post("/api/paper/settle")
def paper_settle(request: Request) -> Response:
    """手动触发 EOD：撮合补算 pending 单 + 盯市 + 生成/复用当日复盘。"""
    body = _request_json(request) or {}
    date = str(body.get("date") or "").strip() or None
    try:
        result = webui_core.run_paper_eod(date=date)
    except Exception as exc:  # noqa: BLE001
        return _json_response({"error": str(exc)}, status_code=500)
    return _json_response(result)


@_native_get("/api/paper/reviews")
def paper_reviews(request: Request) -> Response:
    limit = webui_core._safe_int(_query_value(request, "limit"), 60, minimum=1, maximum=500)
    reviews = webui_core.PAPER_TRADING_SERVICE.list_reviews(str(webui_core.RESULTS_DIR), limit=limit)
    return _json_response({"reviews": reviews})


@_native_get("/api/paper/review/:date")
def paper_review_detail(request: Request, date=None) -> Response:
    day = _path_param(request, "date", date)
    content = webui_core.PAPER_TRADING_SERVICE.read_review(day, str(webui_core.RESULTS_DIR))
    if content is None:
        return _json_response({"error": "review not found"}, status_code=404)
    return _json_response({"date": day, "content": content})


# ----------------------------- 整库备份 data backup -----------------------------

@_native_get("/api/data/export")
def data_export(request: Request) -> Response:
    """整库导出:回传一致性 .db 快照供下载。"""
    try:
        path, name = webui_core.export_db_snapshot()
        data = Path(path).read_bytes()
    except Exception as exc:  # noqa: BLE001
        return _json_response({"error": f"导出失败:{exc}"}, status_code=500)
    return Response(
        status_code=200,
        headers=Headers({
            "Content-Type": "application/octet-stream",
            "Content-Disposition": f'attachment; filename="{name}"',
            "Cache-Control": "no-store",
        }),
        description=data,
    )


@_native_post("/api/data/import")
def data_import(request: Request) -> Response:
    """整库导入(multipart 上传 .db):大小限制 → 禁触发器校验 → 自动备份当前库 → 灌库 → migrate。"""
    files = getattr(request, "files", None) or {}
    if not files:
        return _json_response({"error": "未收到上传文件(需 multipart 上传 .db)"}, status_code=400)
    raw = next(iter(files.values()))
    if isinstance(raw, str):
        raw = raw.encode("latin-1", errors="ignore")
    if not raw:
        return _json_response({"error": "上传文件为空"}, status_code=400)
    max_bytes = 200 * 1024 * 1024  # 200 MiB hard limit
    if len(raw) > max_bytes:
        return _json_response({"error": "上传文件超过 200MB 安全上限"}, status_code=413)
    import sqlite3 as _sqlite3
    import tempfile
    with tempfile.NamedTemporaryFile(delete=False, suffix=".db", prefix="lumo_import_") as fh:
        fh.write(raw)
        tmp = Path(fh.name)
    try:
        # Reject uploaded SQLite files containing triggers to prevent arbitrary SQL execution on open
        check_conn = _sqlite3.connect(f"file:{tmp}?mode=ro", uri=True)
        try:
            trig_cnt = int(check_conn.execute(
                "SELECT COUNT(*) FROM sqlite_master WHERE type='trigger'"
            ).fetchone()[0] or 0)
        finally:
            check_conn.close()
        if trig_cnt > 0:
            return _json_response(
                {"error": f"安全拦截：上传数据库包含 {trig_cnt} 个 SQLite 触发器，禁止导入"},
                status_code=400,
            )
        result = webui_core.import_db_snapshot(str(tmp))
    except Exception as exc:  # noqa: BLE001
        return _json_response({"error": f"导入失败:{exc}"}, status_code=500)
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass
    return _json_response(result, status_code=200 if result.get("ok") else 400)


@_native_get("/api/pattern-search/status")
def pattern_search_status(request: Request) -> Response:
    return _json_response(webui_core.PATTERN_SEARCH_SERVICE.status())


@_native_post("/api/pattern-search/match")
def pattern_search_match(request: Request) -> Response:
    result, status_code = webui_core.PATTERN_SEARCH_SERVICE.match(_request_json(request))
    return _json_response(result, status_code=status_code)


@_native_get("/api/pattern-search/stocks")
def pattern_search_stocks(request: Request) -> Response:
    payload = webui_core.PATTERN_SEARCH_SERVICE.search_stocks(
        _query_value(request, "q"),
        limit=_query_value(request, "limit"),
    )
    return _json_response(payload)


@_native_get("/api/pattern-search/stock-curve/:stock_code")
def pattern_search_stock_curve(request: Request, stock_code=None) -> Response:
    result, status_code = webui_core.PATTERN_SEARCH_SERVICE.stock_curve(
        _path_param(request, "stock_code", stock_code)
    )
    return _json_response(result, status_code=status_code)


@_native_post("/api/pattern-search/refresh")
def pattern_search_refresh(request: Request) -> Response:
    params = webui_core.PATTERN_SEARCH_SERVICE.refresh_params(_request_json(request))
    job = webui_core.JOB_SERVICE.start("pattern_refresh", params, webui_core._run_pattern_refresh_job)
    return _json_response({"job_id": job["id"], "status": "queued", "job": webui_core._get_job_snapshot(job["id"])})


@_native_post("/api/pattern-search/backtest")
def pattern_search_backtest(request: Request) -> Response:
    params, error = webui_core.PATTERN_SEARCH_SERVICE.backtest_params(_request_json(request))
    if error:
        return _json_response({"error": error}, status_code=400)
    job = webui_core.JOB_SERVICE.start("pattern_backtest", params, webui_core._run_pattern_backtest_job)
    return _json_response({"job_id": job["id"], "status": "queued", "job": webui_core._get_job_snapshot(job["id"])})


@_native_post("/api/opportunity/pattern-backtest")
def opportunity_pattern_backtest(request: Request) -> Response:
    """机会挖掘形态回测:对某次 run 的 Top-N 股票做形态自回测打分(后台 job)。"""
    body = _request_json(request) or {}
    run_id = body.get("run_id")
    date = (str(body.get("date") or "").strip() or None)
    top_n = body.get("top_n") or 20
    return _json_response(webui_core.start_opportunity_pattern_backtest(run_id=run_id, date=date, top_n=top_n))


@_native_post("/api/pattern-search/save")
def pattern_search_save(request: Request) -> Response:
    result, status_code = webui_core.PATTERN_SEARCH_SERVICE.save_pattern(_request_json(request))
    return _json_response(result, status_code=status_code)


@_native_get("/api/pattern-search/saved")
def pattern_search_saved_list(request: Request) -> Response:
    payload = webui_core.PATTERN_SEARCH_SERVICE.list_saved_patterns(
        limit=_query_value(request, "limit"),
    )
    return _json_response(payload)


@_native_get("/api/pattern-search/saved/:pattern_id")
def pattern_search_saved_get(request: Request, pattern_id=None) -> Response:
    result, status_code = webui_core.PATTERN_SEARCH_SERVICE.get_saved_pattern(
        _path_param(request, "pattern_id", pattern_id)
    )
    return _json_response(result, status_code=status_code)


@_native_post("/api/pattern-search/saved/:pattern_id/delete")
def pattern_search_saved_delete(request: Request, pattern_id=None) -> Response:
    result, status_code = webui_core.PATTERN_SEARCH_SERVICE.delete_saved_pattern(
        _path_param(request, "pattern_id", pattern_id)
    )
    return _json_response(result, status_code=status_code)


@_native_get("/api/snapshot")
def get_snapshot(request: Request) -> Response:
    return _json_response(webui_core.market_state)


def _start_market_intelligence_refresh(*, manual: bool) -> dict[str, Any]:
    with _MARKET_INTELLIGENCE_REPAIR_LOCK:
        state = dict(_MARKET_INTELLIGENCE_REPAIR_STATE)
        if state.get("state") == "running":
            state["reused"] = True
            return state
        if state.get("state") == "failed" and not manual:
            # A cold page load must not create an automatic retry loop after a
            # terminal refresh failure. The user may explicitly retry from the
            # data-integrity repair dialog.
            return state

        job_id = secrets.token_hex(8)
        started_at = datetime.now(timezone.utc).isoformat()
        _MARKET_INTELLIGENCE_REPAIR_STATE.clear()
        _MARKET_INTELLIGENCE_REPAIR_STATE.update({
            "success": True, "job_id": job_id, "state": "running",
            "started_at": started_at, "message": "资讯与热点单次刷新已提交，正在后台处理。",
        })

        def _refresh_market_intelligence_once():
            try:
                payload = webui_core.MARKET_INTELLIGENCE_SERVICE.load(force_refresh=True)
                counts = {
                    "jinshi": len(payload.get("jinshi") or []),
                    "ths_news": len(payload.get("ths_news") or []),
                    "sina_news": len(payload.get("sina_news") or []),
                    "eastmoney_news": len(payload.get("eastmoney_news") or []),
                }
                with _MARKET_INTELLIGENCE_REPAIR_LOCK:
                    if _MARKET_INTELLIGENCE_REPAIR_STATE.get("job_id") == job_id:
                        _MARKET_INTELLIGENCE_REPAIR_STATE.update({
                            "success": True, "state": "completed",
                            "finished_at": datetime.now(timezone.utc).isoformat(),
                            "updated_at": payload.get("updated_at"), "row_counts": counts,
                            "error_count": len(payload.get("errors") or {}),
                            "message": "资讯与热点单次刷新完成，可重新检查缓存与来源回执。",
                        })
            except Exception as exc:  # noqa: BLE001 - repair task reports a terminal receipt
                webui_core.logger.exception("数据检查触发的资讯单次刷新失败")
                with _MARKET_INTELLIGENCE_REPAIR_LOCK:
                    if _MARKET_INTELLIGENCE_REPAIR_STATE.get("job_id") == job_id:
                        _MARKET_INTELLIGENCE_REPAIR_STATE.update({
                            "success": False, "state": "failed",
                            "finished_at": datetime.now(timezone.utc).isoformat(),
                            "error_code": type(exc).__name__,
                            "message": f"资讯与热点刷新失败（{type(exc).__name__}），可查看明细后手动再试。",
                        })

        threading.Thread(
            target=_refresh_market_intelligence_once,
            name=f"market-intelligence-repair-{job_id}", daemon=True,
        ).start()
        return dict(_MARKET_INTELLIGENCE_REPAIR_STATE)


def _empty_market_intelligence_payload() -> dict[str, Any]:
    return {
        "updated_at": None,
        "jinshi": [], "ths_news": [], "sina_news": [], "eastmoney_news": [],
        "eastmoney": {
            "industry_boards": [], "concept_boards": [], "money_boards": [],
            "hot_stocks": [], "top_gainers": [], "changes": [], "updated_at": None,
        },
        "errors": {},
    }


@_native_get("/api/market/hotspots")
def market_hotspots(request: Request) -> Response:
    """Return cached data immediately and warm a cold/stale cache in the background."""
    force_refresh = str(_query_value(request, "refresh", "") or "").lower() in {"1", "true", "yes"}
    service = webui_core.MARKET_INTELLIGENCE_SERVICE
    if force_refresh:
        state = _start_market_intelligence_refresh(manual=True)
        return _json_response({"success": state.get("success") is not False, **state}, status_code=202 if state.get("state") == "running" else 200)

    snapshot = service.cached_snapshot()
    payload = snapshot.get("payload") if isinstance(snapshot, dict) else None
    age = snapshot.get("age_seconds") if isinstance(snapshot, dict) else None
    ttl = snapshot.get("ttl_seconds") if isinstance(snapshot, dict) else None
    fresh = payload is not None and isinstance(age, (int, float)) and isinstance(ttl, (int, float)) and age < ttl
    if fresh:
        return _json_response(payload)

    state = _start_market_intelligence_refresh(manual=False)
    response_payload = dict(payload) if isinstance(payload, dict) else _empty_market_intelligence_payload()
    response_payload["refresh_state"] = {
        "state": state.get("state", "running"),
        "job_id": state.get("job_id"),
        "message": state.get("message") or "市场资讯正在后台刷新。",
    }
    return _json_response(response_payload)


@_native_get("/api/market/hotspots/refresh-status")
def market_hotspots_refresh_status(request: Request) -> Response:
    job_id = str(_query_value(request, "job_id", "") or "").strip()
    if not job_id:
        return _json_response({"success": False, "error": "缺少刷新任务编号"}, status_code=400)
    with _MARKET_INTELLIGENCE_REPAIR_LOCK:
        state = dict(_MARKET_INTELLIGENCE_REPAIR_STATE)
    if not state or state.get("job_id") != job_id:
        return _json_response({"success": False, "error": "刷新任务不存在或已被后续任务替换"}, status_code=404)
    return _json_response(state)


@_native_get("/api/market/board-stocks")
def market_board_stocks(request: Request) -> Response:
    """板块成分股（东财 ``fs=b:BKxxxx``,失败回退星轨链路: Tushare dc_member/缓存）——行情台/行业热力/画布板块芯片 → 成分股弹窗数据源。"""
    code = _query_value(request, "code", "") or ""
    name = _query_value(request, "name", "") or ""
    limit = webui_core._safe_int(_query_value(request, "limit"), 60, minimum=1, maximum=200) or 60
    return _json_response(webui_core.board_stocks_payload(code, name, limit=limit))


# ---------------- 星轨图谱(物理AI/AI产业链 同心轨道图) ----------------
@_native_get("/api/star-orbit")
def star_orbit_map(request: Request) -> Response:
    """读星轨全图 + 叠加板块实时涨跌。``?live=0`` 跳过联网只读结构。"""
    live = str(_query_value(request, "live", "1") or "1") not in ("0", "false", "no")
    return _json_response(star_orbit_service.get_orbit_map(live=live))


@_native_get("/api/star-orbit/board-search")
def star_orbit_board_search(request: Request) -> Response:
    """按关键词搜东财真实概念+行业板块,供「添加板块」选择(保证 BK 码真实)。"""
    kw = _query_value(request, "kw", "") or _query_value(request, "keyword", "") or ""
    limit = webui_core._safe_int(_query_value(request, "limit"), 30, minimum=1, maximum=100) or 30
    return _json_response({"results": star_orbit_service.search_boards(kw, limit=limit)})


@_native_get("/api/star-orbit/board-stocks")
def star_orbit_board_stocks(request: Request) -> Response:
    """星轨内板块实时成分股(点击板块钻取)。"""
    code = _query_value(request, "code", "") or ""
    name = _query_value(request, "name", "") or ""
    limit = webui_core._safe_int(_query_value(request, "limit"), 30, minimum=1, maximum=500) or 30
    return _json_response(star_orbit_service.board_constituents(code, name, limit=limit))


@_native_post("/api/star-orbit/ring")
def star_orbit_ring_add(request: Request) -> Response:
    body = _request_json(request)
    name = str(body.get("name") or "").strip()
    if not name:
        return _json_response({"ok": False, "error": "轨道环名称不能为空"}, status_code=400)
    rid = star_orbit_repo.add_ring(name, body.get("subtitle") or "", body.get("color") or "")
    return _json_response({"ok": True, "id": rid})


@_native_post("/api/star-orbit/ring/update")
def star_orbit_ring_update(request: Request) -> Response:
    body = _request_json(request)
    rid = webui_core._safe_int(body.get("id"), 0, minimum=1)
    if not rid:
        return _json_response({"ok": False, "error": "缺少 id"}, status_code=400)
    star_orbit_repo.update_ring(rid, name=body.get("name"), subtitle=body.get("subtitle"),
                                color=body.get("color"), sort_order=body.get("sort_order"))
    return _json_response({"ok": True})


@_native_post("/api/star-orbit/ring/delete")
def star_orbit_ring_delete(request: Request) -> Response:
    rid = webui_core._safe_int(_request_json(request).get("id"), 0, minimum=1)
    if not rid:
        return _json_response({"ok": False, "error": "缺少 id"}, status_code=400)
    star_orbit_repo.delete_ring(rid)
    return _json_response({"ok": True})


@_native_post("/api/star-orbit/board")
def star_orbit_board_add(request: Request) -> Response:
    body = _request_json(request)
    ring_id = webui_core._safe_int(body.get("ring_id"), 0, minimum=1)
    code = str(body.get("board_code") or "").strip()
    if not ring_id or not code:
        return _json_response({"ok": False, "error": "缺少 ring_id 或 board_code"}, status_code=400)
    bid = star_orbit_repo.add_board(ring_id, code, body.get("board_name") or code,
                                    body.get("board_type") or "concept", body.get("note") or "")
    return _json_response({"ok": True, "id": bid})


@_native_post("/api/star-orbit/board/delete")
def star_orbit_board_delete(request: Request) -> Response:
    bid = webui_core._safe_int(_request_json(request).get("id"), 0, minimum=1)
    if not bid:
        return _json_response({"ok": False, "error": "缺少 id"}, status_code=400)
    star_orbit_repo.delete_board(bid)
    return _json_response({"ok": True})


@_native_post("/api/star-orbit/board/move")
def star_orbit_board_move(request: Request) -> Response:
    body = _request_json(request)
    bid = webui_core._safe_int(body.get("id"), 0, minimum=1)
    ring_id = webui_core._safe_int(body.get("ring_id"), 0, minimum=1)
    if not bid or not ring_id:
        return _json_response({"ok": False, "error": "缺少 id 或 ring_id"}, status_code=400)
    star_orbit_repo.move_board(bid, ring_id)
    return _json_response({"ok": True})


@_native_post("/api/star-orbit/stock")
def star_orbit_stock_add(request: Request) -> Response:
    body = _request_json(request)
    board_id = webui_core._safe_int(body.get("board_id"), 0, minimum=1)
    code = str(body.get("stock_code") or "").strip()
    if not board_id or not code:
        return _json_response({"ok": False, "error": "缺少 board_id 或 stock_code"}, status_code=400)
    sid = star_orbit_repo.add_stock(board_id, code, body.get("stock_name") or "", body.get("note") or "")
    return _json_response({"ok": True, "id": sid})


@_native_post("/api/star-orbit/stock/delete")
def star_orbit_stock_delete(request: Request) -> Response:
    sid = webui_core._safe_int(_request_json(request).get("id"), 0, minimum=1)
    if not sid:
        return _json_response({"ok": False, "error": "缺少 id"}, status_code=400)
    star_orbit_repo.delete_stock(sid)
    return _json_response({"ok": True})


@_native_post("/api/star-orbit/reset")
def star_orbit_reset(request: Request) -> Response:
    """恢复默认种子(物理AI/AI产业链 A股映射)。"""
    star_orbit_repo.reset_to_seed()
    return _json_response({"ok": True})


# ---------------- 股指期货(行情 + 中金所前20席位多空持仓) ----------------
@_native_get("/api/futures/overview")
def futures_overview(request: Request) -> Response:
    """四大股指期货全合约行情 + 现货指数与基差。``?refresh=1`` 跳过 30s 缓存。"""
    force = str(_query_value(request, "refresh", "") or "").lower() in {"1", "true", "yes"}
    return _json_response(futures_service.overview(force=force))


@_native_get("/api/futures/positions")
def futures_positions(request: Request) -> Response:
    """中金所前20席位多空持仓排名(``?variety=IF&date=YYYY-MM-DD&refresh=1``)。

    无数据(节假日/盘中未发布)也返回 200 + ``ok:false``,由前端就地提示。
    """
    return _json_response(futures_service.position_rank(
        _query_value(request, "variety", "IF"),
        date=_query_value(request, "date", "") or "",
        force=str(_query_value(request, "refresh", "") or "").lower() in {"1", "true", "yes"},
    ))


@_native_get("/api/futures/position-trend")
def futures_position_trend(request: Request) -> Response:
    """近 N 交易日前20席位多/空/净持仓趋势(``?variety=IF&days=10``)。"""
    days = webui_core._safe_int(_query_value(request, "days"), 10, minimum=2, maximum=30) or 10
    return _json_response(futures_service.position_trend(
        _query_value(request, "variety", "IF"), days=days))


# ---------------- 量化交易分析(Quant Radar:活跃识别 + 五机制收割预警) ----------------
def _quant_kline_fetcher(code: str, limit: int) -> list:
    """给 quant_radar 注入日K:复用 STOCK_KLINE_SERVICE 的 60s TTL 与实时叠加。"""
    payload, _err = webui_core.STOCK_KLINE_SERVICE.get_payload(code, period="daily", limit=limit)
    return ((payload or {}).get("records")) or []


@_native_get("/api/quant-radar/overview")
def quant_radar_overview(request: Request) -> Response:
    """量化雷达总览:市场温度计/活跃股票榜/板块榜/高危预警/知识卡。``?refresh=1`` 跳过 60s 缓存。

    ``?date=YYYY-MM-DD`` 回看历史(kv 快照优先,按日榜单表重建兜底,纯本地不发网络);
    休市或盘后异动为空时自动回退最近快照(payload 标 ``fallback_date``),不会 404。
    """
    force = str(_query_value(request, "refresh", "") or "").lower() in {"1", "true", "yes"}
    date = (_query_value(request, "date", "") or "").strip()
    return _json_response(quant_radar_service.overview(force=force, date=date))


@_native_get("/api/quant-radar/day")
def quant_radar_day(request: Request) -> Response:
    """按日榜单搜索:``?date=YYYY-MM-DD&q=代码/名称/行业&min_activity=&limit=``。

    date 留空 = 最新有数据的交易日;数据源 quant_radar_stock_daily(当日全量评分行)。
    limit 缺省 0 = 返回全量(前端分页展示)。
    """
    date = (_query_value(request, "date", "") or "").strip()
    if not date:
        dates = quant_radar_repo.list_dates(limit=1)
        date = dates[0] if dates else ""
    q = (_query_value(request, "q", "") or "").strip()
    direction = (_query_value(request, "direction", "") or "").strip()
    min_activity = webui_core._safe_int(
        _query_value(request, "min_activity"), 0, minimum=0, maximum=100) or 0
    limit = webui_core._safe_int(_query_value(request, "limit"), 0, minimum=0, maximum=5000) or 0
    rows = (quant_radar_repo.get_day(date, limit=limit, q=q, min_activity=min_activity,
                                     direction=direction) if date else [])
    return _json_response({"ok": True, "date": date, "q": q, "direction": direction,
                           "count": len(rows), "rows": rows})


@_native_get("/api/quant-radar/dates")
def quant_radar_dates(request: Request) -> Response:
    """有按日榜单数据的日期列表(最新在前),供日期选择器。"""
    return _json_response({"ok": True, "dates": quant_radar_repo.list_dates()})


@_native_get("/api/quant-radar/stock/:stock_code")
def quant_radar_stock(request: Request, stock_code=None) -> Response:
    """个股量化行为深评:五机制评分 + 异动统计 + 量化席位 + 资金结构 + 行为预测。"""
    code = _safe_unquote_plus(stock_code or _query_value(request, "stock_code", "") or "").strip()
    payload = quant_radar_service.stock_analysis(code, kline_fetcher=_quant_kline_fetcher)
    return _json_response(payload, status_code=200 if payload.get("ok") else 400)


@_native_get("/api/quant-radar/accumulation")
def quant_radar_accumulation(request: Request) -> Response:
    """吸筹埋伏榜:主力持续净流入+量价背离的疑似吸筹股(``?window=20/40/60&date=&refresh=1``)。

    date 留空 = 最新交易日(实时增强);传历史日期走 kv 快照/本地 as-of 重算,不发网络。
    """
    window = webui_core._safe_int(_query_value(request, "window"), 40) or 40
    if window not in (20, 40, 60):  # 白名单,非法一律回退默认(不做 min/max 钳制)
        window = 40
    date = (_query_value(request, "date", "") or "").strip()
    force = str(_query_value(request, "refresh", "") or "").lower() in {"1", "true", "yes"}
    no_quant = str(_query_value(request, "no_quant", "") or "").lower() in {"1", "true", "yes"}
    return _json_response(quant_radar_service.accumulation_payload(
        window=window, date=date, force=force, no_quant=no_quant))


@_native_get("/api/screener/meta")
def screener_meta(request: Request) -> Response:
    """条件选股:各维度数据新鲜度(日期+覆盖数),供页面顶部提示条件可用性。"""
    return _json_response(stock_screener_service.meta())


@_native_post("/api/screener/run")
def screener_run(request: Request) -> Response:
    """条件选股:body 为条件 JSON(market/flow/radar/accum/dragon/opportunity/tech + sort/limit)。

    行情与技术条件仅使用同截止本地冻结数据。
    """
    try:
        cond = _request_json(request) or {}
    except Exception:
        cond = {}
    if not isinstance(cond, dict):
        cond = {}
    persist_query = cond.pop("persist_candidate_query", False) is True
    snapshot_user = None
    if persist_query:
        try:
            snapshot_user = {"id": "legacy", "username": "本机用户"}
        except C6AuthenticationError as exc:
            return _c6_auth_error(exc)
    from data_store.official_calendar import latest_completed_session
    from webui.services.market_intelligence import MARKET_CLOUD_MINIMUM_ROWS
    from zoneinfo import ZoneInfo

    as_of = latest_completed_session(datetime.now(ZoneInfo("Asia/Shanghai")))
    if not as_of:
        return _json_response({
            "ok": False, "status": "incomplete", "error": "official_calendar_unavailable",
            "market_snapshot": {"status": "unavailable", "as_of": None},
            "stocks": [],
        }, status_code=503)
    from data_store.local_market_scan import read_local_market_scan_snapshot
    scan_cutoff = datetime.now(timezone.utc).isoformat()
    cloud = read_local_market_scan_snapshot(as_of, scan_cutoff)
    scan_cutoff = cloud.get('observation_cutoff_at') or scan_cutoff
    market_rows = cloud.get("stocks") if isinstance(cloud.get("stocks"), list) else []
    row_validation = cloud.get("row_validation") if isinstance(cloud.get("row_validation"), dict) else {}
    if (cloud.get("error") or len(market_rows) < MARKET_CLOUD_MINIMUM_ROWS
            or cloud.get("trade_date") != as_of.replace("-", "")):
        return _json_response({
            "ok": False, "status": "incomplete",
            "error": cloud.get("error") or "market_snapshot_coverage_below_threshold",
            "message": "盘后行情快照未通过日期、重复代码和最低覆盖校验；本次条件筛股未运行，也未保存候选快照。",
            "market_snapshot": {
                "status": "incomplete", "as_of": as_of,
                "source": cloud.get("source"), "unique_rows": len(market_rows),
                "required_minimum_rows": MARKET_CLOUD_MINIMUM_ROWS,
                "row_validation": row_validation,
                "quote_status": cloud.get("quote_status"),
                "roster_status": (cloud.get("universe_coverage") or {}).get("status"),
                "roster_reason": (cloud.get("universe_coverage") or {}).get("reason_code"),
            },
            "stocks": [],
        }, status_code=503)
    target_coverage = webui_core._verify_market_snapshot_target_universe(
        market_rows, cloud.get("universe_coverage"), as_of,
    )
    unsupported = [key for key in ('flow', 'radar', 'accum', 'dragon', 'opportunity')
                   if isinstance(cond.get(key), dict)
                   and any(value not in (None, '', False, []) for value in cond[key].values())]
    if isinstance(cond.get('market'), dict) and cond['market'].get('turnover_min') is not None:
        unsupported.append('market.turnover_min')
    if cond.get('sort') not in (None, '', 'change_pct', 'rsi', 'quant_buy'):
        unsupported.append('sort:' + str(cond['sort']))
    if unsupported:
        return _json_response({
            'ok': False, 'status': 'incomplete', 'error': 'point_in_time_dimensions_unavailable',
            'message': '以下条件尚无同截止时间的本地证据，未运行或保存筛选。', 'dimensions': unsupported,
        }, status_code=409)
    screen_cond = {**cond, 'sort': cond.get('sort') or 'change_pct'}
    if persist_query and target_coverage.get("status") != "complete":
        return _json_response({
            "ok": False, "status": "incomplete",
            "error": "target_universe_coverage_unverified",
            "message": "目标日沪深主板非 ST 名单或行情覆盖未核验；本次可以做样本筛选，但不保存为完整股票池候选。",
            "market_snapshot": {
                "status": "coverage_unverified", "as_of": as_of,
                "source": cloud.get("source"), "unique_rows": len(market_rows),
                "required_minimum_rows": MARKET_CLOUD_MINIMUM_ROWS,
                "target_universe_coverage": target_coverage,
                "row_validation": row_validation,
            },
            "candidate_snapshot": {"status": "not_saved", "reason": "target_universe_coverage_unverified"},
            "stocks": [],
        }, status_code=409)

    def eod_kline_fetcher(code: str, limit: int) -> list:
        """Read only local, complete QFQ bars through the verified scan session."""
        try:
            import pandas as pd
            from datetime import date as _date, timedelta
            from data_store.daily_market_data_service import get_daily

            end_day = _date.fromisoformat(as_of)
            start_day = end_day - timedelta(days=max(365, int(limit) * 3))
            frame, metadata = get_daily(
                code, start_day.isoformat(), as_of, purpose="current_review",
                allow_fetch=False, as_of=as_of, required_adjustment_mode="qfq",
                allow_partial=True, observation_cutoff_at=scan_cutoff,
            )
            if (frame is None or frame.empty or len(frame) < int(limit)
                    or not isinstance(metadata, dict)
                    or metadata.get("coverage_status") != "complete"
                    or str(metadata.get("data_as_of") or "")[:10] != as_of):
                return []
            contract = metadata.get("adjustment_contract") or {}
            if (not isinstance(contract, dict) or contract.get("adjustment_mode") != "qfq"
                    or contract.get("basis_reference_status") != "known"
                    or contract.get("_basis_trust") not in {
                        "verified_qfq_contract", "verified_derived_qfq_contract"}):
                return []
            rows = []
            for item in frame.tail(int(limit)).to_dict("records"):
                stamp = pd.to_datetime(item.get("timestamps"), errors="coerce")
                if pd.isna(stamp) or stamp.strftime("%Y-%m-%d") > as_of:
                    return []
                rows.append({
                    "date": stamp.strftime("%Y-%m-%d"),
                    **{field: item.get(field) for field in
                       ("open", "high", "low", "close", "volume", "amount")},
                })
            return rows if rows and rows[-1]["date"] == as_of else []
        except Exception:  # noqa: BLE001 — missing local QFQ history stays unavailable
            return []

    payload = stock_screener_service.screen(
        screen_cond,
        market_rows_fn=lambda: market_rows,
        flow_window_fn=lambda _days: [], radar_rows_fn=lambda: [],
        kline_fetcher=eod_kline_fetcher,
        include_full_matches_for_snapshot=persist_query,
    )
    payload["market_snapshot"] = {
        "status": ("target_universe_verified" if target_coverage.get("status") == "complete"
                   else "sample_only_coverage_unverified"),
        "as_of": as_of,
        "observation_cutoff_at": scan_cutoff,
        "local_snapshot_id": cloud.get('snapshot_id'),
        "local_roster_snapshot_id": cloud.get('roster_snapshot_id'),
        "local_identity_snapshot_id": cloud.get('identity_snapshot_id'),
        "source": cloud.get("source"),
        "unique_rows": len(market_rows),
        "minimum_rows": MARKET_CLOUD_MINIMUM_ROWS,
        "target_universe_coverage": target_coverage,
        "row_validation": row_validation,
        "full_exchange_coverage_verified": target_coverage.get("status") == "complete",
    }
    full_matches = payload.pop("_c6_snapshot_members", None)
    if persist_query and payload.get("ok") is True and isinstance(full_matches, list):
        technical_active = any(
            isinstance(cond.get(key), dict) and any(
                value not in (None, "", False, []) for value in cond[key].values()
            ) for key in ("tech", "quant")
        )
        unevaluated_technical = [
            row for row in full_matches
            if isinstance(row, dict) and row.get("disposition") == "not_evaluated"
            and row.get("reason") in {
                "technical_data_unavailable", "technical_evaluation_cap",
                "technical_features_unavailable", "quant_features_unavailable",
            }
        ]
        if technical_active and unevaluated_technical:
            payload["candidate_snapshot"] = {
                "status": "failed", "error": "eod_technical_kline_incomplete",
                "not_evaluated_count": len(unevaluated_technical),
            }
            return _json_response(payload, status_code=409)
        completed_at_utc = datetime.now(timezone.utc).isoformat(timespec="seconds")
        snapshot_request = {
            "query": {
                "source": "webui.stock_screener.v1",
                "filters": cond,
                "completed_at_utc": completed_at_utc,
                    "result_scope": "complete_point_in_time_target_universe_decisions",
                "result_metadata": {
                    "base_count": payload.get("base_count"),
                    "total_matched": payload.get("total_matched"),
                    "returned_for_display": payload.get("returned"),
                    "display_limit": cond.get("limit"),
                    "filtered_out_from_base": max(0, int(payload.get("base_count") or 0)
                                                   - int(payload.get("total_matched") or 0)),
                    "decision_denominator_complete": len(full_matches) == int(payload.get("base_count") or 0),
                    "applied": payload.get("applied") or [],
                    "dates": payload.get("dates") or {},
                    "notes": payload.get("notes") or [],
                    "market_snapshot": payload.get("market_snapshot"),
                    "screener_updated_at": payload.get("updated_at"),
                    "point_in_time_status": "verified_target_universe_for_trade_date",
                },
            },
            "members": [row for row in full_matches if isinstance(row, dict)],
        }
        try:
            with user_scope(snapshot_user["id"], base_root=webui_core.USER_ROOT):
                saved = webui_core.C6_CANDIDATE_SNAPSHOT_SERVICE.save_query(snapshot_request)
            payload["candidate_snapshot"] = {
                "status": "saved",
                "query_id": saved["query_id"],
                "snapshot_sha256": saved["snapshot_sha256"],
                "denominator": saved["denominator"],
                "result_scope": "complete_screener_matches",
                "provenance_status": saved["provenance_status"],
            }
        except CandidateSnapshotError as exc:
            # The screen result may still be shown, but archive failure stays explicit.
            payload["candidate_snapshot"] = {"status": "failed", "error": exc.code}
        except Exception:  # noqa: BLE001 - keep query/archive outcome explicit to the page
            payload["candidate_snapshot"] = {"status": "failed", "error": "snapshot_persist_failed"}
    return _json_response(payload, status_code=200 if payload.get("ok") else 400)


@_native_get("/api/notifications/events")
def notification_events(request: Request) -> Response:
    """应用内系统事件（EOD 复盘 / 机会挖掘 / 自动跟单完成），通知条「系统」分类数据源。"""
    since = webui_core._safe_int(_query_value(request, "since"), 0, minimum=0) or 0
    limit = webui_core._safe_int(_query_value(request, "limit"), 50, minimum=1, maximum=200) or 50
    return _json_response(webui_core.NOTIFICATION_EVENTS.list(since_id=since, limit=limit))


@_native_get("/api/scoring-health")
def scoring_health(request: Request) -> Response:
    """评分算法健康度：最新可用回测 CSV 的分档胜率 / 降级占比 / 日期范围。"""
    try:
        start_date = (_query_value(request, "start_date") or "").strip() or None
        end_date = (_query_value(request, "end_date") or "").strip() or None
        window = str(_query_value(request, "window", "") or "").strip().lower()
        recent_month = window == "recent_month" or (not start_date and not end_date and not window)
        return _json_response(webui_core.SCORING_HEALTH_SERVICE.health(
            start_date=start_date,
            end_date=end_date,
            recent_month=recent_month,
        ))
    except Exception as exc:  # noqa: BLE001
        return _json_response({"available": False, "message": str(exc)}, status_code=500)


@_native_get("/api/opportunity-runs")
def opportunity_runs(request: Request) -> Response:
    """机会挖掘入库 run 列表（?date=YYYY-MM-DD 过滤单日；?days=1 返回按天聚合）。"""
    try:
        from data_store import opportunity_repo
        if str(_query_value(request, "days") or "").strip() in ("1", "true", "yes"):
            return _json_response({"days": opportunity_repo.runs_by_day(limit=60)})
        run_date = str(_query_value(request, "date") or "").strip() or None
        limit = webui_core._safe_int(_query_value(request, "limit"), 50, minimum=1, maximum=200) or 50
        return _json_response({"runs": opportunity_repo.list_runs(run_date=run_date, limit=limit)})
    except Exception as exc:  # noqa: BLE001
        return _json_response({"runs": [], "error": str(exc)}, status_code=500)


@_native_get("/api/opportunity-runs/:run_id/items")
def opportunity_run_items(request: Request, run_id=None) -> Response:
    """单次挖掘 run 的全量评分明细（按名次升序）。"""
    try:
        from data_store import opportunity_repo
        rid = webui_core._safe_int(_path_param(request, "run_id", run_id), 0, minimum=1)
        if not rid:
            return _json_response({"items": [], "error": "invalid run_id"}, status_code=400)
        return _json_response({"items": opportunity_repo.items_for_run(rid)})
    except Exception as exc:  # noqa: BLE001
        return _json_response({"items": [], "error": str(exc)}, status_code=500)


@_native_get("/api/opportunity/stock-scores/:stock_code")
def opportunity_stock_scores(request: Request, stock_code=None) -> Response:
    """投资机会挖掘·个股深度评分(懒加载):形态回测 + 多空评审团 + 资金榜单。

    按需现算(联网拉日K,约 5–15 秒),三块分值各自降级互不影响。
    """
    code = _path_param(request, "stock_code", stock_code)
    name = _query_value(request, "name", "")
    scope_error = _stock_universe_rejection_response(code, name)
    if scope_error:
        return scope_error
    window_days = webui_core._safe_int(_query_value(request, "window_days"), 30, minimum=5, maximum=120) or 30
    try:
        payload = webui_core._opportunity_stock_scores(code, name=name, window_days=window_days)
    except Exception as exc:  # noqa: BLE001
        return _json_response({"ok": False, "error": str(exc)}, status_code=500)
    status = 200 if payload.get("ok") else 400
    return _json_response(payload, status_code=status)


@_native_get("/api/hot-sector-snapshot")
def hot_sector_snapshot(request: Request) -> Response:
    """最新热门板块全量快照摘要（板块级，不展开全部成分股）。"""
    sid = webui_core._safe_int(_query_value(request, "snapshot_id"), None, minimum=1)
    payload = webui_core._load_hot_sector_snapshot_summary(sid)
    if not payload:
        return _json_response({"snapshot": None, "boards": [], "stats": {"boards": 0, "stocks": 0, "relations": 0}})
    return _json_response(payload)


@_native_get("/api/hot-sector-snapshots")
def hot_sector_snapshots(request: Request) -> Response:
    """历史热门板块快照列表（不展开成分股）。"""
    limit = webui_core._safe_int(_query_value(request, "limit"), 50, minimum=1, maximum=200) or 50
    return _json_response({"snapshots": webui_core.list_hot_sector_snapshots(limit)})


@_native_get("/api/opportunity-stock-pool")
def opportunity_stock_pool(request: Request) -> Response:
    """跨 run 聚合的股票池（入选次数/首末入选/重复入选日期/最佳分等）。

    ``since``/``until`` (YYYY-MM-DD, 闭区间) 限定统计的 run 日期区间;
    缺省不过滤(全部历史)。前端默认传最近一个月。

    「入选后涨幅」要按交易日取全市场开盘/收盘价,这里顺带触发一次**后台**补数
    (见 data_store.market_daily_fetch),不阻塞本次响应:缺的日期会在随后几次
    刷新里补齐,也可以直接跑 scripts/backfill_market_daily.py 一次补完。
    """
    try:
        from data_store import opportunity_repo
        from data_store.market_data_service import (
            ensure_market_daily_pool_dates_background,
            latest_market_daily_date,
        )
        limit = webui_core._safe_int(_query_value(request, "limit"), 300, minimum=1, maximum=2000) or 300
        since = str(_query_value(request, "since") or "").strip() or None
        until = str(_query_value(request, "until") or "").strip() or None
        try:
            ensure_market_daily_pool_dates_background(since)
        except Exception:  # noqa: BLE001 — 补数是锦上添花,不能影响榜单返回
            pass
        return _json_response({
            "stocks": opportunity_repo.stock_pool(limit=limit, since_date=since, until_date=until),
            "since": since,
            "until": until,
            "price_date": latest_market_daily_date(),
        })
    except Exception as exc:  # noqa: BLE001
        return _json_response({"stocks": [], "error": str(exc)}, status_code=500)


@_native_get("/api/hot-sector-pool")
def hot_sector_pool(request: Request) -> Response:
    """跨所有快照聚合的板块池（上榜次数/首末上榜/重复上榜日期/最佳名次等）。"""
    try:
        from data_store import hot_sector_repo
        limit = webui_core._safe_int(_query_value(request, "limit"), 200, minimum=1, maximum=2000) or 200
        return _json_response({"sectors": hot_sector_repo.sector_pool(limit=limit)})
    except Exception as exc:  # noqa: BLE001
        return _json_response({"sectors": [], "error": str(exc)}, status_code=500)


@_native_get("/api/hot-sector-snapshot/:snapshot_id/stocks")
def hot_sector_snapshot_stocks(request: Request, snapshot_id=None) -> Response:
    """热门板块成分股分页钻取（?board_code=BKxxxx&limit=200&offset=0）。"""
    sid = webui_core._safe_int(_path_param(request, "snapshot_id", snapshot_id), None, minimum=1)
    if not sid:
        return _json_response({"stocks": [], "relations": [], "error": "invalid snapshot_id"}, status_code=400)
    payload = webui_core.hot_sector_stocks_payload(
        sid,
        board_code=str(_query_value(request, "board_code") or "").strip() or None,
        limit=_query_value(request, "limit", 200),
        offset=_query_value(request, "offset", 0),
    )
    return _json_response(payload)


@_native_post("/api/hot-sector-snapshot/:snapshot_id/export")
def hot_sector_snapshot_export(request: Request, snapshot_id=None) -> Response:
    """导出热门板块快照为多 sheet Excel，并返回 analysis-reports 下载 URL。"""
    sid = webui_core._safe_int(_path_param(request, "snapshot_id", snapshot_id), None, minimum=1)
    if not sid:
        return _json_response({"error": "invalid snapshot_id"}, status_code=400)
    try:
        payload = webui_core.export_hot_sector_snapshot(sid)
    except Exception as exc:  # noqa: BLE001
        return _json_response({"error": str(exc)}, status_code=500)
    if not payload:
        return _json_response({"error": "snapshot not found"}, status_code=404)
    # WKWebView 不触发附件下载且 :7070 拿不到 Tauri IPC,改由本机后端在文件管理器里
    # 定位刚导出的文件(详见 webui_core.reveal_in_file_manager)。
    revealed = webui_core.reveal_in_file_manager(payload.get("path"))
    return _json_response({"success": True, "revealed": revealed, **payload})


@_native_post("/api/opportunity-canvas/export")
def opportunity_canvas_export(request: Request) -> Response:
    """导出当前投资机会画布为多 sheet Excel；没有热门板块快照也可用。"""
    fn = getattr(webui_core, "export_opportunity_canvas_excel", None)
    if not callable(fn):
        return _json_response({
            "success": False,
            "message": "全市场机会画布已下线，当前无可导出快照，请前往分析首页查看自选股研判。",
        })
    try:
        payload = fn()
    except Exception as exc:  # noqa: BLE001
        return _json_response({"success": False, "message": f"导出暂不可用：{exc}"})
    revealed = webui_core.reveal_in_file_manager(payload.get("path"))
    return _json_response({"success": True, "revealed": revealed, **payload})


@_native_get("/api/stock/financial-statements")
def stock_financial_statements(request: Request) -> Response:
    code = (_query_value(request, "code") or "").strip()
    if not code:
        return _json_response({"error": "missing_stock_code"}, status_code=400)
    scope_error = _stock_universe_rejection_response(code)
    if scope_error:
        return scope_error
    if str(_query_value(request, "force", "") or "").lower() in {"1", "true", "yes"}:
        return _json_response({"error": "use_post_for_refresh"}, status_code=405)
    return _json_response(webui_core.stock_financial_statements(code))


@_native_post("/api/stock/financial-statements/refresh")
def refresh_stock_financial_statements(request: Request) -> Response:
    code = (_query_value(request, "code") or "").strip()
    if not code:
        return _json_response({"error": "missing_stock_code"}, status_code=400)
    scope_error = _stock_universe_rejection_response(code)
    if scope_error:
        return scope_error
    return _json_response(webui_core.stock_financial_statements(code, force_refresh=True))


@_native_get("/api/status/pingan-terminal")
def get_pingan_terminal_bridge_status(request: Request) -> Response:
    from data_store.pingan_terminal_bridge_status import read_status
    return _json_response(read_status())


@_native_get("/api/system/research-health")
def get_system_research_health(request: Request) -> Response:
    """Return latest condition-aware research-logic watchdog snapshot (auto-run if stale)."""
    from analysis.research_health_watchdog import (
        read_cached_research_health,
        run_research_health_check,
    )

    cached = read_cached_research_health()
    if cached and cached.get("checked_at"):
        try:
            ts = datetime.fromisoformat(str(cached["checked_at"]).replace("Z", "+00:00"))
            age = (datetime.now(timezone.utc) - ts.astimezone(timezone.utc)).total_seconds()
            if 0 <= age <= 900:
                return _json_response(cached, headers={"Cache-Control": "no-store"})
        except Exception:
            pass
    try:
        report = run_research_health_check(trigger="api_refresh", persist=True)
        return _json_response(report, headers={"Cache-Control": "no-store"})
    except Exception as exc:  # noqa: BLE001
        return _json_response(
            {"success": False, "overall_status": "error", "error": f"{type(exc).__name__}: {exc}"},
            status_code=500,
        )


@_native_get("/api/formal-validation/status")
def get_formal_validation_status(request: Request) -> Response:
    """Read-only account-scoped status for the separately preregistered study."""
    try:
        from analysis.formal_validation_ledger import get_status
        from data_store.connection import readonly_db_path
        from webui.services.user_context import current_user_id

        account_id = str(current_user_id() or "legacy")
        return _json_response(
            get_status(readonly_db_path(), account_id=account_id),
            headers={"Cache-Control": "no-store"},
        )
    except Exception as exc:  # noqa: BLE001 — status visibility must not start or mutate a study
        return _json_response(
            {"registration_status": "unknown", "formal_writes_enabled": False,
             "error_type": type(exc).__name__},
            status_code=500, headers={"Cache-Control": "no-store"},
        )


@_native_post("/api/system/research-health/run")
def run_system_research_health_now(request: Request) -> Response:
    """Manually trigger an immediate full research-logic health inspection."""
    from analysis.research_health_watchdog import run_research_health_check

    try:
        report = run_research_health_check(trigger="manual", persist=True)
        return _json_response(report, headers={"Cache-Control": "no-store"})
    except Exception as exc:  # noqa: BLE001
        return _json_response(
            {"success": False, "overall_status": "error", "error": f"{type(exc).__name__}: {exc}"},
            status_code=500,
        )


@_native_get("/api/settings/eod-collector")
def get_eod_collector_settings(request: Request) -> Response:
    return _json_response(eod_collection_control.get_settings())


@_native_get("/api/settings/eod-collector/run-status")
def get_eod_collector_run_status(request: Request) -> Response:
    """Return a small status receipt for a manually started EOD process."""
    from data_store.eod_control_state import status_path
    from data_store.eod_run_lock import eod_run_lock

    status = eod_collection_control.get_settings()
    with eod_run_lock(status_path().with_suffix(".run.lock")) as idle:
        if not idle:
            status = {**status, "worker_state": "running"}
    return _json_response({key: status.get(key) for key in (
        "worker_state", "last_attempt_trade_date", "last_run_at", "last_result", "last_error",
    )})


@_native_post("/api/settings/eod-collector")
def save_eod_collector_settings(request: Request) -> Response:
    enabled = _request_json(request).get("enabled")
    if not isinstance(enabled, bool):
        return _json_response({"success": False, "error": "enabled 必须是布尔值"}, status_code=400)
    try:
        return _json_response({"success": True, **eod_collection_control.set_enabled(enabled)})
    except eod_collection_control.EODCollectorNotReady as exc:
        return _json_response({"success": False, "error": "collector_not_ready", "blockers": exc.reasons}, status_code=409)
    except (OSError, ValueError) as exc:
        return _json_response({"success": False, "error": str(exc)}, status_code=503)


@_native_post("/api/settings/eod-collector/roster")
def save_eod_collector_roster(request: Request) -> Response:
    stock_codes = _request_json(request).get("stock_codes")
    try:
        return _json_response({"success": True, **eod_collection_control.save_stock_codes(stock_codes)})
    except ValueError as exc:
        return _json_response({"success": False, "error": str(exc)}, status_code=400)
    except OSError as exc:
        return _json_response({"success": False, "error": str(exc)}, status_code=503)


@_native_post("/api/settings/eod-collector/run-now")
def run_eod_collector_now(request: Request) -> Response:
    import subprocess
    import threading
    from data_store.eod_control_state import status_path
    from data_store.eod_run_lock import eod_run_lock
    from data_store.official_calendar import latest_completed_session

    script_path = Path(__file__).resolve().parent.parent / "scripts" / "eod_collector_scheduler.py"
    if not script_path.exists():
        return _json_response({"success": False, "error": "采集脚本不存在"}, status_code=404)
    try:
        before = eod_collection_control.get_settings()
        if not before.get("enabled"):
            return _json_response(
                {"success": False, "error": "后台盘后采集配置已关闭，未启动补跑。"},
                status_code=409,
            )
        trade_date = latest_completed_session()
        if not trade_date:
            return _json_response(
                {"success": False, "error": "官方交易日历没有可补跑的已完成交易日。"},
                status_code=409,
            )
        trade_date_key = trade_date.replace("-", "")
        run_lock_path = status_path().with_suffix(".run.lock")
        request_lock_path = status_path().with_suffix(".manual-request.lock")

        def launch_manual_run() -> Response:
            log_path = status_path().with_name("eod_collector_manual.log")
            log_path.parent.mkdir(parents=True, exist_ok=True)
            with log_path.open("a", encoding="utf-8") as log_stream:
                log_stream.write(
                    f"\n--- manual EOD run for {trade_date_key} requested at "
                    f"{datetime.now(timezone.utc).isoformat()} ---\n"
                )
                log_stream.flush()
                process = subprocess.Popen(
                    [sys.executable, str(script_path), "--once", "--fresh-session", "--trade-date", trade_date_key],
                    cwd=str(script_path.parent.parent),
                    stdout=log_stream,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )

            try:
                return_code = process.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                # Reap the detached worker without keeping the launch request open.
                threading.Thread(
                    target=process.wait,
                    name=f"eod-manual-reaper-{process.pid}",
                    daemon=True,
                ).start()
                return _json_response({
                    "success": True,
                    "state": "running",
                    "process_id": process.pid,
                    "previous_last_run_at": before.get("last_run_at"),
                    "message": f"基准日 {trade_date} 补跑进程已启动（PID {process.pid}），尚未完成；完成状态会写回采集页面。",
                })

            if return_code == 0:
                return _json_response({
                    "success": True,
                    "state": "completed",
                    "message": f"基准日 {trade_date} 补跑进程已完成；请以页面显示的最近运行状态和写入行数为准。",
                })

            try:
                detail = log_path.read_text(encoding="utf-8", errors="replace")[-1600:].strip()
            except OSError:
                detail = ""
            message = f"基准日 {trade_date} 的补跑进程启动后退出，退出码 {return_code}。"
            if detail:
                message += f" 最近日志：{detail}"
            return _json_response(
                {"success": False, "error": message, "process_id": process.pid},
                status_code=409 if return_code == 2 else 500,
            )

        # The request lock closes the small gap between two HTTP clicks while
        # the child is starting. The worker lock also excludes scheduled runs.
        with eod_run_lock(request_lock_path) as launch_slot:
            if not launch_slot:
                return _json_response({
                    "success": True,
                    "state": "running",
                    "message": "补跑启动请求正在处理，本次没有重复启动采集进程。",
                })
            with eod_run_lock(run_lock_path) as run_idle:
                if not run_idle:
                    return _json_response({
                        "success": True,
                        "state": "running",
                        "previous_last_run_at": before.get("last_run_at"),
                        "message": "盘后采集任务已经运行中，本次没有重复启动。",
                    })
            return launch_manual_run()
    except Exception as exc:
        return _json_response({"success": False, "error": str(exc)}, status_code=500)


@_native_post("/api/settings/auto-follow")
def save_auto_follow_settings(request: Request) -> Response:
    """保存模拟盘自动跟单配置（开关 / 最低档位 / 单票金额 / 持有天数 / 买入方式）。"""
    return _json_response(webui_core.CONFIGURATION_SERVICE.save_auto_follow_settings(_request_json(request)))


def _watchlist_response(operation, *args, **kwargs) -> Response:
    try:
        result = operation(*args, **kwargs)
    except WatchlistStorageError as exc:
        return _json_response(
            {"error": str(exc), "error_code": "watchlist_storage_unavailable"}, status_code=503
        )
    if isinstance(result, tuple):
        payload, status_code = result
        return _json_response(payload, status_code=status_code)
    return _json_response(result)


@_native_get("/api/watchlist/samples")
def watchlist_sample_status(request: Request) -> Response:
    return _watchlist_samples_response(False)


@_native_get("/api/watchlist/auto-archive")
def watchlist_auto_archive_status(request: Request) -> Response:
    return _watchlist_auto_archive_response()


@_native_post("/api/watchlist/auto-archive")
def watchlist_auto_archive_update(request: Request) -> Response:
    body = _request_json(request)
    if not isinstance(body, dict) or type(body.get("enabled")) is not bool:
        return _json_response({"error": "enabled_must_be_boolean"}, status_code=400)
    return _watchlist_auto_archive_response(enabled=body["enabled"])


def _watchlist_auto_archive_response(*, enabled=None) -> Response:
    from webui.services.eod_portfolio_review import account_preference
    # Application login is removed. Use the dedicated local preference path;
    # legacy named-account preferences remain untouched.
    user_id = "local_default"
    try:
        return _json_response({"success": True, **account_preference(
            webui_core.USER_ROOT, user_id, enabled=enabled)})
    except (ValueError, OSError):
        return _json_response({"error": "auto_archive_storage_error"}, status_code=503)


@_native_post("/api/watchlist/samples")
def watchlist_samples(request: Request) -> Response:
    return _watchlist_samples_response(True)


def _watchlist_samples_response(run: bool) -> Response:
    import sqlite3
    from webui.services.eod_portfolio_review import dispatch
    from webui.services.user_context import current_user_id

    user_id = current_user_id() or "local_default"
    delays = (0.0,) if run else (0.0, 0.3, 0.8)
    last_exc: Exception | None = None
    for delay in delays:
        if delay > 0:
            monotonic_time.sleep(delay)
        try:
            result = dispatch(webui_core, run=run)
            with _WATCHLIST_SAMPLE_AUDIT_LOCK:
                _WATCHLIST_SAMPLE_AUDIT_CACHE[user_id] = (monotonic_time.monotonic(), result)
                if len(_WATCHLIST_SAMPLE_AUDIT_CACHE) > 128:
                    oldest = min(_WATCHLIST_SAMPLE_AUDIT_CACHE, key=lambda key: _WATCHLIST_SAMPLE_AUDIT_CACHE[key][0])
                    _WATCHLIST_SAMPLE_AUDIT_CACHE.pop(oldest, None)
            return _json_response(result)
        except (OSError, sqlite3.Error) as exc:
            last_exc = exc
            continue
        except Exception as exc:
            last_exc = exc
            break
    if not run:
        with _WATCHLIST_SAMPLE_AUDIT_LOCK:
            cached = _WATCHLIST_SAMPLE_AUDIT_CACHE.get(user_id)
        if cached and monotonic_time.monotonic() - cached[0] <= 300:
            return _json_response({**cached[1], "cached_fallback": True})
    import logging
    logging.exception("Watchlist samples unavailable", exc_info=last_exc)
    err_name = type(last_exc).__name__ if last_exc is not None else "RuntimeError"
    return _json_response({"error": "自选样本检查失败 · " + err_name}, status_code=503)


@_native_get("/api/watchlist")
def watchlist_list(request: Request) -> Response:
    return _watchlist_response(webui_core.WATCHLIST_SERVICE.list_with_quotes_responsive)


@_native_get("/api/watchlist/codes")
def watchlist_codes(request: Request) -> Response:
    """Return the local watchlist without waiting for remote quote sources."""
    def _local_codes():
        items = webui_core.WATCHLIST_SERVICE.list_items()
        return {
            "items": [
                {"code": item["code"], "name": item.get("name") or item["code"],
                 "added_at": item.get("added_at"), "pinned": bool(item.get("pinned"))}
                for item in items
            ],
            "count": len(items),
            "quotes_requested": False,
        }
    return _watchlist_response(_local_codes)


@_native_get("/api/watchlist/quick")
def watchlist_quick_quotes(request: Request) -> Response:
    """Return batched quotes for the quick-review selector without sector lookups."""
    return _watchlist_response(webui_core.WATCHLIST_SERVICE.list_with_quotes_quick)


@_native_get("/api/watchlist/alerts")
def watchlist_alerts_api(request: Request) -> Response:
    """自选股智能提醒:超跌反弹/超买/超卖/量化介入/主力出逃/收割预警/放量异动。

    数据面与条件选股共用(本地资金流/量化雷达/吸筹/量化席位 + STOCK_KLINE_SERVICE 日K)。
    """
    return _watchlist_response(lambda: stock_screener_service.watchlist_alerts(
        webui_core.WATCHLIST_SERVICE.list_items(), kline_fetcher=_quant_kline_fetcher))


@_native_post("/api/watchlist/add")
def watchlist_add(request: Request) -> Response:
    body = _request_json(request)
    return _watchlist_response(webui_core.WATCHLIST_SERVICE.add, body.get("code"), body.get("name"))


@_native_post("/api/watchlist/remove")
def watchlist_remove(request: Request) -> Response:
    body = _request_json(request)
    return _watchlist_response(webui_core.WATCHLIST_SERVICE.remove, body.get("code"))


@_native_post("/api/watchlist/pin")
def watchlist_pin(request: Request) -> Response:
    body = _request_json(request)
    return _watchlist_response(webui_core.WATCHLIST_SERVICE.pin,
        body.get("code"), body.get("pinned", True)
    )


@_native_post("/api/open-url")
def api_open_url(request: Request) -> Response:
    """桌面 App 外链代开:WKWebView 吞掉 target=_blank,由系统默认浏览器打开。"""
    body = _request_json(request)
    result, status_code = webui_core.open_external_url(body.get("url"))
    return _json_response(result, status_code=status_code)


@app.startup_handler
def startup() -> None:
    webui_core.mark_interrupted_jobs_on_boot()
    if _env_enabled("KRONOS_OFFLINE_TEST_MODE"):
        print("[startup] KRONOS_OFFLINE_TEST_MODE enabled; background data and scheduler tasks are disabled")
        return
    if _env_enabled("LUMO_EOD_PORTFOLIO_REVIEW"):
        from webui.services.eod_portfolio_review import start as start_eod_review
        start_eod_review(webui_core)
    if not _env_enabled("KRONOS_DISABLE_AUTO_LOAD_MODEL"):
        import threading

        def _auto_load_pinned_kronos() -> None:
            try:
                pinned_dir = webui_core.USER_ROOT / "models" / "c6-pinned" / "Kronos-mini"
                if not pinned_dir.exists():
                    return
                payload, status_code = load_c6_pinned_model_payload(
                    {"model_key": "kronos-mini", "device": "cpu"},
                    webui_core._model_runtime_context(),
                )
                print(f"[startup] Kronos-mini auto-load status={status_code}: {payload.get('message') or payload.get('error')}")
            except Exception as exc:  # noqa: BLE001 — non-fatal startup warm-up
                print(f"[startup] Kronos-mini auto-load skipped: {type(exc).__name__}: {exc}")

        threading.Thread(target=_auto_load_pinned_kronos, name="kronos-autoload", daemon=True).start()
    if not _env_enabled("KRONOS_OFFLINE_TEST_MODE"):
        webui_core.start_stock_push_scheduler()
        import threading

        def _warm_research_health_watchdog() -> None:
            try:
                from analysis.research_health_watchdog import run_research_health_check
                run_research_health_check(trigger="startup", persist=True)
            except Exception as exc:  # noqa: BLE001
                print(f"[startup] research_health_watchdog skipped: {type(exc).__name__}: {exc}")

        threading.Thread(
            target=_warm_research_health_watchdog,
            name="research-health-warmup",
            daemon=True,
        ).start()
    if _env_enabled("KRONOS_DISABLE_BACKGROUND_SCHEDULERS"):
        print("[startup] KRONOS_DISABLE_BACKGROUND_SCHEDULERS enabled; other legacy pollers paused, stock-push scheduler remains page-controllable")
        return
    if license_service.license_required():
        license_service.warm_in_background()
    webui_core.start_market_monitor()
    webui_core.start_pattern_autorefresh()
    webui_core.start_paper_eod()
    quant_radar_service.start_autosave()
    webui_core.start_sector_refresh()


def configure_server_from_env() -> None:
    # processes 必须保持 1：任务注册表/自选/形态库等都是进程内共享状态。
    # workers 是单进程内并发执行 handler 的线程数——本服务 handler 全是同步函数，
    # workers=1 时任意一个慢请求(如 Sina K线超时8s)会让 /desktop/* 页面 HTML 一起排队，
    # 表现为点左侧菜单整页卡顿。handler 以 I/O 等待为主，多线程即可解除串行。
    app.config.processes = _env_int("ROBYN_PROCESSES", 1)
    app.config.workers = _env_int("ROBYN_WORKERS", 8)
    app.config.log_level = os.environ.get("ROBYN_LOG_LEVEL", app.config.log_level)


def get_route_manifest() -> list[dict[str, Any]]:
    """Return the registered Robyn route manifest for tests and diagnostics."""
    return [
        {"method": str(route.route_type).split(".")[-1], "route": route.route}
        for route in app.router.get_routes()
    ]


def get_native_route_manifest() -> list[dict[str, str]]:
    """Return routes implemented by native Robyn handlers."""
    return [
        {"method": method, "route": route}
        for method, route in sorted(NATIVE_ROUTE_KEYS)
    ]


def run_server() -> None:
    host, port, _debug = webui_core.get_server_config()
    configure_server_from_env()
    _ensure_port_available(host, port)
    # 桌面外壳非正常死亡时没人来杀我们(后端在独立进程组),靠守望线程自了。
    start_parent_watchdog()
    app.start(host=host, port=port, _check_port=False)


def _ensure_port_available(host: str, port: int) -> None:
    """Fail fast with a clear message instead of Robyn's interactive port prompt.

    Robyn's default _check_port=True loops on input() when the port is busy,
    which hangs Tauri-spawned backends (no tty attached). We probe with a
    fresh socket (no SO_REUSEADDR) and exit non-zero so the host process
    can recover.
    """
    import socket

    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        probe.bind((host, port))
    except OSError as exc:
        msg = (
            f"❌ Port {port} on {host} is already in use ({exc}). "
            "Kill the stale Kronos backend or set KRONOS_PORT to a free port."
        )
        print(msg, file=sys.stderr, flush=True)
        sys.exit(1)
    finally:
        probe.close()


if __name__ == "__main__":
    print("Starting Kronos Web UI with Robyn...")
    print(json.dumps({"routes": get_route_manifest()[:5], "server": "robyn"}, ensure_ascii=False))
    run_server()
