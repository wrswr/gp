"""Knowledge-graph workflow mounted inside the primary Web application."""
from __future__ import annotations
from functools import lru_cache
from pathlib import Path
from typing import Mapping

MAX_REQUEST_BYTES = 32 * 1024 * 1024

@lru_cache(maxsize=4)
def _application(root: str, token: str, semantic: bool):
    from research.knowledge_graph.run_lab_server import create_research_http_app
    base = Path(root).resolve()
    # Keep runtime records outside the source package.  The repository contains
    # the research implementation; immutable records, indexes and SQLite belong
    # to the deployable runtime data volume so source cleanup cannot erase them.
    runtime_root = base / "runtime"
    return create_research_http_app(
        token=token, research_root=runtime_root / "research" / "knowledge_graph",
        allowed_root=runtime_root / "research", enable_local_semantic_index=semantic,
    )

def dispatch(*, root: str | Path, token: str, semantic: bool, method: str,
             path: str, query: list[tuple[str, str]], headers: Mapping[str, str],
             body: bytes) -> tuple[int, dict[str, str], bytes]:
    """Execute the real WSGI API in-process; no HTTP hop or test client."""
    if len(body) > MAX_REQUEST_BYTES:
        return 413, {"Content-Type": "application/json"}, b'{"error":"request_too_large"}'
    if not token or len(token) < 32:
        return 503, {"Content-Type": "application/json"}, b'{"error":"knowledge_access_token_not_configured"}'
    from io import BytesIO
    from urllib.parse import urlencode
    from wsgiref.util import setup_testing_defaults
    app = _application(str(Path(root).resolve()), token, semantic)
    environ = {}
    setup_testing_defaults(environ)
    environ.update(REQUEST_METHOD=method, PATH_INFO=path, QUERY_STRING=urlencode(query),
                   CONTENT_LENGTH=str(len(body)))
    environ["wsgi.input"] = BytesIO(body)
    for key, value in headers.items():
        normalized = key.upper().replace("-", "_")
        if normalized in {"CONTENT_TYPE", "CONTENT_LENGTH"}:
            environ[normalized] = value
        else:
            environ["HTTP_" + normalized] = value
    captured = {}
    def start_response(status, response_headers, exc_info=None):
        if exc_info is not None:
            raise exc_info[1].with_traceback(exc_info[2])
        captured["status"] = int(status.split(" ", 1)[0])
        captured["headers"] = dict(response_headers)
    iterable = app.wsgi_app(environ, start_response)
    try:
        response_body = b"".join(iterable)
    finally:
        close = getattr(iterable, "close", None)
        if callable(close):
            close()
    return captured["status"], captured["headers"], response_body
