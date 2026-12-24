"""Shared connection pool for stateless outbound model calls."""

import httpx

_client: httpx.AsyncClient | None = None


async def _omit_cookies(request: httpx.Request) -> None:
    request.headers.pop("cookie", None)


def get_http_client() -> httpx.AsyncClient:
    global _client
    if _client is None or _client.is_closed:
        _client = httpx.AsyncClient(event_hooks={"request": [_omit_cookies]})
    return _client


async def close_http_client() -> None:
    global _client
    client, _client = _client, None
    if client is not None:
        await client.aclose()
