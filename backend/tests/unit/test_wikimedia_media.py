from io import BytesIO

import httpx
import pytest
from PIL import Image

from backend.app.infrastructure.clients.dto import ImageInfo
from backend.app.infrastructure.clients.http import WikimediaError, WikimediaHTTP
from backend.app.infrastructure.files.wikimedia_media import (
    WikimediaMediaStore,
    attribution,
)


def image_info(**changes: object) -> ImageInfo:
    data = dict(
        url="https://upload.wikimedia.org/a.jpg",
        descriptionurl="https://commons.wikimedia.org/wiki/File:A.jpg",
        mime="image/jpeg",
        width=100,
        height=100,
        sha1="abc",
        extmetadata={
            "Artist": {"value": "<a>Author</a>"},
            "LicenseShortName": {"value": "CC BY-SA 4.0"},
            "LicenseUrl": {"value": "https://creativecommons.org/licenses/by-sa/4.0/"},
        },
    )
    data.update(changes)
    return ImageInfo.model_validate(data)


def test_attribution() -> None:
    license_name, author, url, credit = attribution(image_info())
    assert license_name == "CC BY-SA 4.0" and author == "Author"
    assert url == "https://creativecommons.org/licenses/by-sa/4.0/"
    assert "Author" in credit and "<a>" not in credit
    with pytest.raises(WikimediaError):
        attribution(image_info(extmetadata={"Artist": {"value": "Author"}}))


@pytest.mark.parametrize(
    "url",
    [
        "http://upload.wikimedia.org/a.jpg",
        "https://upload.wikimedia.org.evil.test/a",
        "https://upload.wikimedia.org@evil.test/a",
        "https://127.0.0.1/a",
        "https://upload.wikimedia.org:8443/a",
    ],
)
async def test_reject_unsafe_media_url(url: str, tmp_path) -> None:
    def fail(request: httpx.Request) -> httpx.Response:
        pytest.fail("Unexpected network request")

    async with httpx.AsyncClient(transport=httpx.MockTransport(fail)) as client:
        with pytest.raises(WikimediaError):
            await WikimediaMediaStore(WikimediaHTTP(client), tmp_path).download(
                image_info(url=url)
            )


async def test_reject_redirect(tmp_path) -> None:
    calls = 0

    def respond(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(302, headers={"Location": "https://127.0.0.1/secret"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(WikimediaError):
            await WikimediaMediaStore(WikimediaHTTP(client), tmp_path).download(
                image_info()
            )
    assert calls == 1


@pytest.mark.parametrize(
    ("mime", "body"),
    [
        ("text/html", b"<html>invalid"),
        ("image/jpeg", b"fake"),
        ("image/jpeg", b"x" * 5_000_001),
    ],
    ids=["wrong-mime", "fake-image", "oversized"],
)
async def test_reject_wrong_media(mime: str, body: bytes, tmp_path) -> None:
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                200, headers={"content-type": mime}, content=body
            )
        )
    ) as client:
        with pytest.raises(WikimediaError):
            await WikimediaMediaStore(WikimediaHTTP(client), tmp_path).download(
                image_info()
            )
    assert not list(tmp_path.iterdir())


async def test_download_image(tmp_path) -> None:
    buffer = BytesIO()
    Image.new("RGB", (100, 100)).save(buffer, format="JPEG")
    content = buffer.getvalue()
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                200, headers={"content-type": "image/jpeg"}, content=content
            )
        )
    ) as client:
        store = WikimediaMediaStore(WikimediaHTTP(client), tmp_path)
        name, mime, width, height = await store.download(image_info())
        assert name.endswith(".jpg") and mime == "image/jpeg"
        assert (width, height) == (100, 100)
        assert (tmp_path / name).read_bytes() == content
        assert (await store.download(image_info()))[0] == name
