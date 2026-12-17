from datetime import date
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from backend.app.infrastructure.clients.http import WikimediaError, WikimediaHTTP
from backend.app.infrastructure.clients.pageviews import PageviewsClient


@pytest.mark.parametrize("code", [429, 500, 503, None])
async def test_retry(code: int | None) -> None:
    calls = 0

    async def respond(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        assert "QuizFactory" in request.headers["user-agent"]
        if calls == 1:
            if code is None:
                raise httpx.ReadTimeout("timeout", request=request)
            return httpx.Response(code, headers={"Retry-After": "1"})
        return httpx.Response(200, json={"ok": True})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        with patch(
            "backend.app.infrastructure.clients.http.asyncio.sleep",
            new_callable=AsyncMock,
        ) as sleep:
            assert await WikimediaHTTP(client).json("https://wikimedia.org/api") == {
                "ok": True
            }
            sleep.assert_awaited_once_with(1)
    assert calls == 2


@pytest.mark.parametrize(
    "body,mime",
    [
        (b"not json", "application/json"),
        (b"[]", "application/json"),
        (b"{}", "text/html"),
    ],
)
async def test_invalid_json(body: bytes, mime: str) -> None:
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                200, content=body, headers={"content-type": mime}
            )
        )
    ) as client:
        with pytest.raises(WikimediaError):
            await WikimediaHTTP(client).json("https://wikimedia.org/api")


async def test_bounded_response_and_retry_after() -> None:
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(200, content=b"1234")
        )
    ) as client:
        with pytest.raises(WikimediaError, match="too large"):
            await WikimediaHTTP(client).get("https://wikimedia.org/api", max_bytes=3)
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(429, headers={"retry-after": "300"})
        )
    ) as client:
        with pytest.raises(WikimediaError):
            await WikimediaHTTP(client).json("https://wikimedia.org/api")


async def test_previous_available_day() -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/17"):
            return httpx.Response(404)
        return httpx.Response(
            200,
            json={
                "items": [
                    {
                        "year": "2026",
                        "month": "12",
                        "day": "16",
                        "articles": [{"article": "Example", "views": 10, "rank": 1}],
                    }
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        day, ranking = await PageviewsClient(WikimediaHTTP(client)).latest(
            date(2026, 12, 18)
        )
        assert day == date(2026, 12, 16) and ranking.articles[0].views == 10
