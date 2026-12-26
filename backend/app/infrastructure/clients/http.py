import asyncio
import json
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

import httpx

USER_AGENT = (
    "QuizFactory/0.1 (https://github.com/mikryukoff/CashFactories-quiz; test project)"
)
API_HOSTS = {
    "wikimedia.org",
    "ru.wikipedia.org",
    "en.wikipedia.org",
    "www.wikidata.org",
    "commons.wikimedia.org",
}
MEDIA_HOSTS = {"upload.wikimedia.org", "thumb.wikimedia.org"}


class WikimediaError(Exception):
    """Safe upstream error, without payload or credentials."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


def safe_url(url: str, hosts: set[str]) -> httpx.URL:
    try:
        parsed = httpx.URL(url)
    except httpx.InvalidURL as exc:
        raise WikimediaError("Invalid URL") from exc
    if (
        parsed.scheme != "https"
        or parsed.host not in hosts
        or parsed.port not in (443, None)
        or parsed.userinfo
        or parsed.fragment
    ):
        raise WikimediaError("Disallowed Wikimedia URL")
    return parsed


def retry_delay(value: str | None, attempt: int) -> float:
    if value:
        try:
            seconds = (
                float(value)
                if value.isdecimal()
                else (parsedate_to_datetime(value) - datetime.now(UTC)).total_seconds()
            )
            return max(0.0, seconds)
        except (ValueError, TypeError, OverflowError):
            pass
    return float(2**attempt)


@dataclass(slots=True)
class RequestBudget:
    requests: int = 0
    size: int = 0
    max_requests: int = 48
    max_bytes: int = 36_000_000

    def charge(self, *, requests: int = 0, size: int = 0) -> None:
        if (
            self.requests + requests > self.max_requests
            or self.size + size > self.max_bytes
        ):
            raise WikimediaError("Wikimedia collection budget exceeded")
        self.requests += requests
        self.size += size


_collection: ContextVar[RequestBudget | None] = ContextVar(
    "wikimedia_collection", default=None
)


@contextmanager
def collection_budget() -> Iterator[RequestBudget]:
    # One counter for nested services, including retries and media redirects.
    budget = _collection.get() or RequestBudget()
    token = _collection.set(budget)
    try:
        yield budget
    finally:
        _collection.reset(token)


class WikimediaHTTP:
    def __init__(self, client: httpx.AsyncClient, *, concurrency: int = 4) -> None:
        self.client = client
        self._limit = asyncio.Semaphore(concurrency)

    async def get(
        self,
        url: str,
        *,
        params: dict[str, str] | None = None,
        media: bool = False,
        max_bytes: int = 8_000_000,
    ) -> tuple[bytes, str]:
        hosts = MEDIA_HOSTS if media else API_HOSTS
        target = safe_url(url, hosts)
        for attempt in range(3):
            delay = None
            try:
                async with self._limit, asyncio.timeout(30):
                    current = target
                    for redirect in range(4):
                        budget = _collection.get()
                        if budget:
                            budget.charge(requests=1)
                        async with self.client.stream(
                            "GET",
                            current,
                            params=params if redirect == 0 else None,
                            follow_redirects=False,
                            headers={
                                "User-Agent": USER_AGENT,
                                "Accept": "image/*" if media else "application/json",
                            },
                        ) as response:
                            if response.status_code in (301, 302, 303, 307, 308):
                                if (
                                    not media
                                    or redirect == 3
                                    or not response.headers.get("location")
                                ):
                                    raise WikimediaError("Unexpected redirect")
                                current = safe_url(
                                    str(current.join(response.headers["location"])),
                                    hosts,
                                )
                                continue
                            if (
                                response.status_code == 429
                                or 500 <= response.status_code <= 599
                            ):
                                delay = retry_delay(
                                    response.headers.get("retry-after"), attempt
                                )
                                break
                            if response.status_code != 200:
                                raise WikimediaError(
                                    "Wikimedia HTTP error", response.status_code
                                )
                            length = response.headers.get("content-length")
                            if (
                                length
                                and length.isdecimal()
                                and int(length) > max_bytes
                            ):
                                raise WikimediaError("Response too large")
                            data = bytearray()
                            async for chunk in response.aiter_bytes():
                                if len(data) + len(chunk) > max_bytes:
                                    raise WikimediaError("Response too large")
                                if budget:
                                    budget.charge(size=len(chunk))
                                data.extend(chunk)
                            return bytes(data), response.headers.get(
                                "content-type", ""
                            ).split(";")[0].lower()
            except (httpx.TransportError, TimeoutError):
                delay = retry_delay(None, attempt)
            if delay is None or attempt == 2 or delay > 10:
                raise WikimediaError("Wikimedia temporarily unavailable")
            await asyncio.sleep(delay)
        raise WikimediaError("Wikimedia temporarily unavailable")

    async def json(self, url: str, params: dict[str, str] | None = None) -> dict:
        body, mime = await self.get(url, params=params)
        if mime != "application/json":
            raise WikimediaError("Unexpected JSON content type")
        try:
            data = json.loads(body)
        except (ValueError, UnicodeError) as exc:
            raise WikimediaError("Invalid Wikimedia JSON") from exc
        if not isinstance(data, dict) or "error" in data:
            raise WikimediaError("Invalid Wikimedia response")
        return data


def create_http_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        timeout=httpx.Timeout(12, connect=5),
        limits=httpx.Limits(max_connections=4, max_keepalive_connections=4),
    )
