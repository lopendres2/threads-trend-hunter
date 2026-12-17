"""Desktop OAuth helper: localhost callback + manual callback parsing."""

from __future__ import annotations

import queue
import secrets
import threading
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from .threads_api import ThreadsAPI, redact_secrets

DEFAULT_SCOPES = [
    "threads_basic",
    "threads_content_publish",
    "threads_manage_insights",
    "threads_keyword_search",
]

DEFAULT_REDIRECT_PORT = 8765
DEFAULT_REDIRECT_PATH = "/callback"
DEFAULT_REDIRECT_URI = (
    f"http://127.0.0.1:{DEFAULT_REDIRECT_PORT}{DEFAULT_REDIRECT_PATH}"
)


def normalize_redirect_uri(value: str) -> str:
    """Return one canonical redirect URI or reject ambiguous variants.

    Authorize URL and token exchange must use byte-for-byte identical values;
    a trailing slash is rejected instead of being silently accepted as equal.
    """
    uri = (value or "").strip()
    if not uri:
        raise ValueError("Redirect URI не указан.")
    parsed = urlparse(uri)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("Redirect URI должен быть абсолютным http(s) URL.")
    if parsed.fragment:
        raise ValueError("Redirect URI не должен содержать fragment.")
    if uri.endswith("/"):
        raise ValueError(
            "Redirect URI не должен заканчиваться на «/»: укажите точное "
            "значение из настроек приложения Meta."
        )
    return uri


@dataclass(slots=True)
class OAuthCallback:
    code: str = ""
    state: str = ""
    error: str = ""
    error_description: str = ""


class OAuthError(RuntimeError):
    """Base class for safe, user-facing OAuth flow errors."""


class OAuthTimeout(OAuthError):
    """The user did not complete authorization in time."""


class OAuthCancelled(OAuthError):
    """The dialog was closed while waiting for the callback."""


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


class OAuthStateGuard:
    """Single-use CSRF state plus one-time authorization codes.

    The pending state is consumed only after an exact match.  A malformed or
    mismatched callback leaves it intact so the user can paste the correct
    redirect URL, while a matched callback can never be replayed.  Codes are
    claimed before the network exchange starts, so the same authorization code
    is never exchanged twice.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._state = ""
        self._used_codes: set[str] = set()

    def issue(self) -> str:
        state = secrets.token_urlsafe(24)
        with self._lock:
            self._state = state
        return state

    def peek(self) -> str:
        with self._lock:
            return self._state

    def reset(self, *, clear_codes: bool = True) -> None:
        with self._lock:
            self._state = ""
            if clear_codes:
                self._used_codes.clear()

    def consume(self, callback: OAuthCallback) -> str:
        """Validate the single-use state and return the one-time code."""
        with self._lock:
            validate_state(callback, self._state)
            # Consume immediately: a matching callback cannot be replayed even
            # if the subsequent token exchange fails.
            self._state = ""
        if callback.error:
            raise OAuthError(
                redact_secrets(callback.error_description or callback.error)
            )
        code = (callback.code or "").strip()
        if not code:
            raise OAuthError("Meta не вернула код авторизации.")
        with self._lock:
            if code in self._used_codes:
                raise OAuthError(
                    "Этот код авторизации уже использован. Начните вход заново."
                )
            self._used_codes.add(code)
        return code


class LocalOAuthServer:
    """Minimal one-shot HTTP server for the OAuth redirect URI.

    The user must add the exact redirect URI shown by the app to the Meta app's
    valid OAuth redirect URIs.  Nothing is sent anywhere except to localhost and
    Meta's documented token endpoint.

    ``wait()`` is polled with a short interval so ``cancel()`` (dialog close)
    unblocks it promptly without a long join.  Only the first callback is
    delivered; repeated redirects are acknowledged but ignored.
    """

    def __init__(
        self,
        port: int = DEFAULT_REDIRECT_PORT,
        path: str = DEFAULT_REDIRECT_PATH,
        *,
        state: str | None = None,
        timeout: float = 180.0,
    ) -> None:
        self.port = port
        self.path = path
        self.timeout = timeout
        self._queue: queue.Queue[OAuthCallback] = queue.Queue(maxsize=1)
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._cancel = threading.Event()
        self._deliver_lock = threading.Lock()
        self._delivered = False
        self.state = state or secrets.token_urlsafe(24)

    @property
    def redirect_uri(self) -> str:
        if self.port == DEFAULT_REDIRECT_PORT and self.path == DEFAULT_REDIRECT_PATH:
            return DEFAULT_REDIRECT_URI
        return f"http://127.0.0.1:{self.port}{self.path}"

    @property
    def cancelled(self) -> bool:
        return self._cancel.is_set()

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
                outer._deliver(callback)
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

        server = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        self._server = server
        self._thread = threading.Thread(
            target=lambda: server.serve_forever(poll_interval=0.1),
            name="oauth-callback",
            daemon=True,
        )
        self._thread.start()

    def _deliver(self, callback: OAuthCallback) -> bool:
        """Enqueue the first callback only; never block a handler thread."""
        with self._deliver_lock:
            if self._delivered or self._cancel.is_set():
                return False
            self._delivered = True
        try:
            self._queue.put_nowait(callback)
        except queue.Full:
            return False
        return True

    def wait(self, timeout: float | None = None) -> OAuthCallback:
        """Wait for the callback, honouring cancel and raising typed errors."""
        limit = self.timeout if timeout is None else timeout
        deadline = time.monotonic() + max(0.0, float(limit))
        while True:
            if self._cancel.is_set():
                raise OAuthCancelled("Ожидание входа отменено.")
            try:
                return self._queue.get_nowait()
            except queue.Empty:
                pass
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise OAuthTimeout(
                    "Время ожидания входа истекло. Начните вход заново."
                )
            try:
                return self._queue.get(timeout=min(0.2, remaining))
            except queue.Empty:
                continue

    def cancel(self) -> None:
        self._cancel.set()
        self.stop()

    def stop(self, *, join_timeout: float = 1.0) -> None:
        # Closing the listener also ends any pending wait() promptly.
        self._cancel.set()
        server, thread = self._server, self._thread
        self._server = None
        self._thread = None
        if server is not None:
            try:
                server.shutdown()
            except Exception:  # noqa: BLE001 - shutdown must never mask close
                pass
            try:
                server.server_close()
            except Exception:  # noqa: BLE001
                pass
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=join_timeout)

    def authorize_url(self, client_id: str, scopes: list[str] | None = None) -> str:
        return ThreadsAPI.build_authorize_url(
            client_id=client_id,
            redirect_uri=self.redirect_uri,
            scopes=scopes or DEFAULT_SCOPES,
            state=self.state,
        )
