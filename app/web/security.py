"""Authenticate and bound admin bodies before Starlette's form parser runs."""
from collections import deque
from tempfile import SpooledTemporaryFile
import threading
import time

from fastapi import HTTPException
from starlette.requests import Request
from starlette.responses import PlainTextResponse

from app.web.ui import _esc, _page


def _guard_error(request: Request, detail: str, status_code: int, headers: dict | None = None):
    hdrs = {
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Options": "DENY",
        "Referrer-Policy": "same-origin",
        **(headers or {}),
    }
    accept = request.headers.get("accept", "")
    if "text/html" in accept.lower():
        titles = {
            400: "Bad request",
            401: "Unauthorized",
            413: "Request too large",
            429: "Too many attempts",
            503: "Admin unavailable",
        }
        title = titles.get(status_code, f"Error {status_code}")
        body = f'<div class="card empty"><p class="err" role="alert">{_esc(detail)}</p></div>'
        resp = _page(title, body, request.url.path, show_nav=False, status=status_code)
        for k, v in hdrs.items():
            resp.headers[k] = v
        return resp
    return PlainTextResponse(detail, status_code=status_code, headers=hdrs)


# File allowance plus multipart fields/headers. Other forms get a smaller budget.
FORM_LIMIT = 256 * 1024
BODY_LIMITS = {
    "/achievements": 4 * 1024 * 1024 + FORM_LIMIT,
    "/achievements/catalog/import": 512 * 1024 + FORM_LIMIT,
    "/announcements": 10 * 1024 * 1024 + FORM_LIMIT,
}
AUTH_RATE_WINDOW = 300.0
AUTH_RATE_MAX_FAILURES = 20
_AUTH_RATE_MAX_KEYS = 1024


class AdminRequestGuard:
    def __init__(
        self,
        app,
        authenticate,
        security,
        *,
        max_auth_failures: int = AUTH_RATE_MAX_FAILURES,
        auth_window_seconds: float = AUTH_RATE_WINDOW,
    ):
        self.app = app
        self.authenticate = authenticate
        self.security = security
        self.max_auth_failures = max_auth_failures
        self.auth_window_seconds = auth_window_seconds
        self._auth_failures: dict[str, deque[float]] = {}
        self._auth_lock = threading.Lock()

    def _client_key(self, scope) -> str:
        client = scope.get("client")
        if client and client[0]:
            return str(client[0])
        return "unknown"

    def _retry_after(self, key: str, now: float) -> int:
        cutoff = now - self.auth_window_seconds
        with self._auth_lock:
            bucket = self._auth_failures.get(key)
            if not bucket:
                return 0
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if not bucket:
                del self._auth_failures[key]
                return 0
            if len(bucket) >= self.max_auth_failures:
                return max(1, int(self.auth_window_seconds - (now - bucket[0])) + 1)
            return 0

    def _record_auth_failure(self, key: str, now: float) -> None:
        cutoff = now - self.auth_window_seconds
        with self._auth_lock:
            bucket = self._auth_failures.get(key)
            if bucket is None:
                if len(self._auth_failures) >= _AUTH_RATE_MAX_KEYS:
                    self._auth_failures.pop(next(iter(self._auth_failures)))
                bucket = deque()
                self._auth_failures[key] = bucket
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            bucket.append(now)

    def _clear_auth_failures(self, key: str) -> None:
        with self._auth_lock:
            self._auth_failures.pop(key, None)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"] in {
            "/health", "/favicon.svg", "/docs", "/redoc", "/openapi.json"
        }:
            await self.app(scope, receive, send)
            return
        request = Request(scope)
        client_key = self._client_key(scope)
        has_auth_header = bool(request.headers.get("authorization"))
        try:
            # Disabled-admin status takes precedence even over malformed Basic auth.
            try:
                self.authenticate(None)
            except HTTPException as exc:
                if exc.status_code != 401:
                    raise
            if has_auth_header:
                retry_after = self._retry_after(client_key, time.monotonic())
                if retry_after > 0:
                    await _guard_error(
                        request,
                        "Too many failed authentication attempts. Try again later.",
                        429,
                        headers={"Retry-After": str(retry_after)},
                    )(scope, receive, send)
                    return
            self.authenticate(await self.security(request))
            if has_auth_header:
                self._clear_auth_failures(client_key)
        except HTTPException as exc:
            if exc.status_code == 401 and has_auth_header:
                self._record_auth_failure(client_key, time.monotonic())
            await _guard_error(
                request,
                str(exc.detail),
                exc.status_code,
                headers=dict(exc.headers or {}),
            )(scope, receive, send)
            return
        path = scope["path"].rstrip("/")
        limit = BODY_LIMITS.get(path, FORM_LIMIT)
        if path.startswith("/achievements/") and len(path.split("/")) == 3:
            limit = BODY_LIMITS["/achievements"]
        declared = request.headers.get("content-length")
        if declared is not None:
            try:
                length = int(declared)
                if length < 0:
                    raise ValueError
            except ValueError:
                await _guard_error(request, "Invalid Content-Length", 400)(scope, receive, send)
                return
            if length > limit:
                await _guard_error(request, "Request body too large", 413)(scope, receive, send)
                return
        # Buffer only within the bounded budget, before dispatch. This also avoids
        # multipart parser error handling turning a streaming-limit failure into 400.
        with SpooledTemporaryFile(max_size=FORM_LIMIT) as body:
            total = 0
            while True:
                message = await receive()
                if message["type"] == "http.disconnect":
                    return
                chunk = message.get("body", b"")
                total += len(chunk)
                if total > limit:
                    await _guard_error(request, "Request body too large", 413)(scope, receive, send)
                    return
                body.write(chunk)
                if not message.get("more_body", False):
                    break
            body.seek(0)
            remaining = total
            replayed = False

            async def bounded_receive():
                nonlocal remaining, replayed
                if replayed:
                    return await receive()
                chunk = body.read(min(64 * 1024, remaining))
                remaining -= len(chunk)
                replayed = remaining == 0
                return {"type": "http.request", "body": chunk, "more_body": remaining > 0}

            await self.app(scope, bounded_receive, send)
