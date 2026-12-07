"""Desktop OAuth helper: localhost callback + manual callback parsing."""

from __future__ import annotations

import queue
import secrets
import threading
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from .threads_api import ThreadsAPI

DEFAULT_SCOPES = [
    "threads_basic",
    "threads_content_publish",
    "threads_manage_insights",
    "threads_keyword_search",
]


@dataclass(slots=True)
class OAuthCallback:
    code: str = ""
    state: str = ""
    error: str = ""
    error_description: str = ""


def parse_callback_url(url: str) -> OAuthCallback:
    parsed = urlparse(url.strip())
    query = parse_qs(parsed.query)
    code = (query.get("code") or [""])[0].rstrip("#_")
    return OAuthCallback(
        code=code,
        state=(query.get("state") or [""])[0],
        error=(query.get("error") or [""])[0],
        error_description=(query.get("error_description") or [""])[0],
    )


def validate_state(callback: OAuthCallback, expected_state: str) -> None:
    """Reject OAuth callbacks without an exact, non-empty state match."""
    if not expected_state:
        raise RuntimeError("OAuth state не сформирован. Начните вход заново.")
    if not callback.state or callback.state != expected_state:
        raise RuntimeError("Проверка state не пройдена. Попробуйте войти заново.")


class LocalOAuthServer:
    """Minimal one-shot HTTP server for the OAuth redirect URI.

    The user must add the exact redirect URI shown by the app to the Meta app's
    valid OAuth redirect URIs.  Nothing is sent anywhere except to localhost and
    Meta's documented token endpoint.
    """

    def __init__(self, port: int = 8765, path: str = "/callback") -> None:
        self.port = port
        self.path = path
        self._queue: queue.Queue[OAuthCallback] = queue.Queue(maxsize=1)
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.state = secrets.token_urlsafe(24)

    @property
    def redirect_uri(self) -> str:
        return f"http://127.0.0.1:{self.port}{self.path}"

    def start(self) -> None:
        if self._server is not None:
            return
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                if urlparse(self.path).path != outer.path:
                    self.send_error(404)
                    return
                callback = parse_callback_url(f"http://localhost{self.path}")
                outer._queue.put(callback)
                html = (
                    "<html><head><meta charset='utf-8'><title>Threads Trend Hunter</title>"
                    "<style>body{font-family:system-ui;background:#11100f;color:#f4f1ea;"
                    "display:grid;place-items:center;height:100vh;margin:0}div{text-align:center}"
                    "h1{color:#e07a5f}</style></head><body><div><h1>Готово</h1>"
                    "<p>Можно закрыть эту вкладку и вернуться в приложение.</p></div></body></html>"
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html)))
                self.end_headers()
                self.wfile.write(html)

            def log_message(self, *_args) -> None:  # noqa: ANN002
                return

        self._server = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        self._thread = threading.Thread(
            target=self._server.serve_forever, name="oauth-callback", daemon=True
        )
        self._thread.start()

    def wait(self, timeout: float = 180.0) -> OAuthCallback:
        return self._queue.get(timeout=timeout)

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=2)
            self._thread = None

    def authorize_url(self, client_id: str, scopes: list[str] | None = None) -> str:
        return ThreadsAPI.build_authorize_url(
            client_id=client_id,
            redirect_uri=self.redirect_uri,
            scopes=scopes or DEFAULT_SCOPES,
            state=self.state,
        )
