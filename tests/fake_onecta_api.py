"""A fake Daikin Onecta cloud API served over real HTTP for client tests."""

import json
from collections import defaultdict, deque
from dataclasses import dataclass, field
from typing import Any

from aiohttp import web

_NO_PAYLOAD = object()


@dataclass(frozen=True, slots=True)
class RecordedRequest:
    """A request received by the fake API."""

    method: str
    path: str
    headers: dict[str, str]
    json: Any


@dataclass(slots=True)
class _CannedResponse:
    status: int
    body: str | None
    headers: dict[str, str]


@dataclass
class FakeOnectaApi:
    """Answer each registered request once, in registration order."""

    base_url: str = ""
    requests: list[RecordedRequest] = field(default_factory=list)
    _responses: defaultdict[tuple[str, str], deque[_CannedResponse]] = field(default_factory=lambda: defaultdict(deque))

    def add(
        self,
        method: str,
        path: str,
        *,
        status: int = 200,
        payload: Any = _NO_PAYLOAD,
        body: str | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        """Register a response; ``payload`` is sent as JSON, ``body`` as text."""
        if payload is not _NO_PAYLOAD:
            body = json.dumps(payload)
        self._responses[(method, path)].append(_CannedResponse(status, body, dict(headers or {})))

    def get(self, path: str, **kwargs: Any) -> None:
        """Register a GET response."""
        self.add("GET", path, **kwargs)

    def post(self, path: str, **kwargs: Any) -> None:
        """Register a POST response."""
        self.add("POST", path, **kwargs)

    def put(self, path: str, **kwargs: Any) -> None:
        """Register a PUT response."""
        self.add("PUT", path, **kwargs)

    def patch(self, path: str, **kwargs: Any) -> None:
        """Register a PATCH response."""
        self.add("PATCH", path, **kwargs)

    def requests_for(self, method: str, path: str) -> list[RecordedRequest]:
        """Return the received requests for a method and path."""
        return [request for request in self.requests if (request.method, request.path) == (method, path)]

    async def handle(self, request: web.Request) -> web.Response:
        """Record the request and return the next registered response."""
        text = await request.text()
        self.requests.append(
            RecordedRequest(
                method=request.method,
                path=request.path,
                headers=dict(request.headers),
                json=json.loads(text) if text else None,
            )
        )
        responses = self._responses.get((request.method, request.path))
        if not responses:
            return web.Response(status=404, text=f"No response registered for {request.method} {request.path}")
        response = responses.popleft()
        return web.Response(status=response.status, text=response.body, headers=response.headers)
