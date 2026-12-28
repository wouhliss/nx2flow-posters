"""Test doubles for the HTTP client."""

from __future__ import annotations

from typing import Any, Callable

from nx2flow_posters.http import NetworkError, Response


class FakeHttp:
    """Routes exact URLs to Response objects, bytes, exceptions or callables."""

    def __init__(self, routes: dict[str, Any] | None = None, *, default: Any = None) -> None:
        self.routes: dict[str, Any] = dict(routes or {})
        self.default = default
        self.calls: list[tuple[str, dict[str, str]]] = []

    def get(self, url: str, *, headers: dict[str, str] | None = None, max_bytes: int | None = None) -> Response:
        self.calls.append((url, dict(headers or {})))
        handler = self.routes.get(url, self.default)
        if handler is None:
            return Response(status=404, url=url)
        if callable(handler):
            handler = handler(url, headers or {})
        if isinstance(handler, Exception):
            raise handler
        if isinstance(handler, Response):
            return handler
        if isinstance(handler, (bytes, bytearray)):
            return Response(status=200, body=bytes(handler), url=url)
        if isinstance(handler, str):
            return Response(status=200, body=handler.encode("utf-8"), url=url)
        raise AssertionError(f"unsupported fake handler for {url}: {handler!r}")

    def get_json(self, url: str, *, headers: dict[str, str] | None = None, max_bytes: int | None = None) -> Any:
        import json

        response = self.get(url, headers=headers, max_bytes=max_bytes)
        if not response.ok:
            raise NetworkError(f"HTTP {response.status} from {url}")
        return json.loads(response.body.decode("utf-8"))


def route(mapping: dict[str, Any]) -> Callable[[str, dict[str, str]], Any]:
    def handler(url: str, headers: dict[str, str]) -> Any:
        return mapping.get(url)

    return handler
