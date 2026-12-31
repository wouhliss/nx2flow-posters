"""Small dependency-free HTTP client with retries and hard size limits."""

from __future__ import annotations

import json
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable

from . import APP_NAME, __version__
from .certificates import https_context

DEFAULT_USER_AGENT = f"{APP_NAME}/{__version__} (offline art helper for nx2-flow)"
DEFAULT_MAX_BYTES = 96 * 1024 * 1024  # Enough for cover scans and the GameTDB list.
TRANSIENT_STATUS = {408, 425, 429, 500, 502, 503, 504}


class NetworkError(Exception):
    """A request could not be completed after retries."""


@dataclass
class Response:
    status: int
    body: bytes = b""
    headers: dict[str, str] = field(default_factory=dict)
    url: str = ""

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300

    def text(self, encoding: str = "utf-8") -> str:
        return self.body.decode(encoding, errors="replace")

    def json(self) -> Any:
        return json.loads(self.body.decode("utf-8", errors="replace"))


class HttpClient:
    """Minimal GET client.

    Tests can replace ``get`` with a fake; production code only calls ``get`` and
    ``get_json``. Transient failures (timeouts, connection errors, 429 and 5xx)
    are retried with a short, bounded backoff.
    """

    def __init__(
        self,
        *,
        user_agent: str = DEFAULT_USER_AGENT,
        timeout: float = 30.0,
        retries: int = 3,
        backoff: float = 0.8,
        sleep: Callable[[float], None] = time.sleep,
        max_bytes: int = DEFAULT_MAX_BYTES,
    ) -> None:
        self.user_agent = user_agent
        self.timeout = timeout
        self.retries = max(1, retries)
        self.backoff = backoff
        self._sleep = sleep
        self.max_bytes = max_bytes
        self._context = https_context()

    def _once(self, url: str, headers: dict[str, str] | None, max_bytes: int) -> Response:
        request_headers = {"User-Agent": self.user_agent, "Accept": "*/*"}
        if headers:
            request_headers.update(headers)
        req = urllib.request.Request(url, headers=request_headers, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout, context=self._context) as raw:
                data = raw.read(max_bytes + 1)
                if len(data) > max_bytes:
                    raise NetworkError(f"response from {url} is larger than {max_bytes} bytes")
                return Response(
                    status=getattr(raw, "status", 200),
                    body=data,
                    headers={k.lower(): v for k, v in raw.headers.items()},
                    url=raw.geturl(),
                )
        except urllib.error.HTTPError as exc:
            try:
                body = exc.read(min(max_bytes, 256 * 1024))
            except Exception:
                body = b""
            hdrs = {k.lower(): v for k, v in (exc.headers.items() if exc.headers else [])}
            return Response(status=exc.code, body=body, headers=hdrs, url=url)
        except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError, OSError) as exc:
            raise NetworkError(f"could not reach {url}: {exc}") from exc

    def get(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        max_bytes: int | None = None,
    ) -> Response:
        """GET ``url``, retrying transient errors. Returns the final HTTP response."""
        limit = self.max_bytes if max_bytes is None else max_bytes
        last_error: str = ""
        for attempt in range(self.retries):
            if attempt:
                self._sleep(self.backoff * (2 ** (attempt - 1)))
            try:
                response = self._once(url, headers, limit)
            except NetworkError as exc:
                last_error = str(exc)
                continue
            if response.status not in TRANSIENT_STATUS:
                return response
            last_error = f"HTTP {response.status} from {url}"
            retry_after = response.headers.get("retry-after", "")
            if attempt + 1 < self.retries and retry_after.isdigit():
                # Honour a short Retry-After, but never stall a batch for minutes.
                self._sleep(min(float(retry_after), 5.0))
        raise NetworkError(last_error or f"could not reach {url}")

    def get_json(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        max_bytes: int | None = None,
    ) -> Any:
        """GET JSON, raising NetworkError for connection or HTTP errors."""
        response = self.get(url, headers=headers, max_bytes=max_bytes)
        if not response.ok:
            detail = _short_detail(response)
            raise NetworkError(f"HTTP {response.status} from {url}{detail}")
        try:
            return response.json()
        except (ValueError, UnicodeError) as exc:
            raise NetworkError(f"invalid JSON from {url}: {exc}") from exc


def _short_detail(response: Response) -> str:
    if not response.body:
        return ""
    text = " ".join(response.text().split())
    if not text:
        return ""
    return f": {text[:160]}"


def quote(value: str) -> str:
    """Percent-encode a path segment (slashes included)."""
    return urllib.parse.quote(value, safe="")
