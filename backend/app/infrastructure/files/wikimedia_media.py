import asyncio
import hashlib
import tempfile
import threading
from html.parser import HTMLParser
from io import BytesIO
from pathlib import Path

import httpx
from PIL import Image

from backend.app.domain.models.generation_materials import MaterialImage
from backend.app.infrastructure.clients.dto import ImageInfo
from backend.app.infrastructure.clients.http import (
    MEDIA_HOSTS,
    WikimediaError,
    WikimediaHTTP,
    safe_url,
)


class PlainText(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def plain(value: object) -> str:
    if not isinstance(value, str):
        return ""
    parser = PlainText()
    parser.feed(value)
    return " ".join(" ".join(parser.parts).split())


def attribution(info: ImageInfo) -> tuple[str, str, str | None, str]:
    def meta(key: str) -> str:
        entry = info.extmetadata.get(key)
        return plain(entry.get("value")) if isinstance(entry, dict) else ""

    license_name = meta("LicenseShortName")
    author = meta("Artist")
    if not author or len(author) > 600 or len(license_name) > 255:
        raise WikimediaError("Missing usable image attribution")
    url = meta("LicenseUrl") or None
    if url:
        try:
            parsed = httpx.URL(url)
        except httpx.InvalidURL as exc:
            raise WikimediaError("Invalid image license URL") from exc
        if (
            parsed.host != "creativecommons.org"
            or parsed.userinfo
            or parsed.scheme not in {"http", "https"}
            or parsed.port not in {None, 443, 80}
        ):
            raise WikimediaError("Unsupported image license URL")
        url = str(parsed.copy_with(scheme="https"))
    allowed = {
        f"CC {kind} {version}": f"/licenses/{path}/{version}"
        for kind, path in [("BY", "by"), ("BY-SA", "by-sa")]
        for version in ("2.0", "2.5", "3.0", "4.0")
    }
    if license_name in allowed:
        if not url or httpx.URL(url).path.rstrip("/") != allowed[license_name]:
            raise WikimediaError("Image license URL does not match")
    elif license_name == "CC0":
        if not url or httpx.URL(url).path.rstrip("/") != "/publicdomain/zero/1.0":
            raise WikimediaError("Image license URL does not match")
    elif license_name == "Public domain":
        if meta("Copyrighted").lower() != "false":
            raise WikimediaError("Unconfirmed public domain status")
        if url and not httpx.URL(url).path.startswith("/publicdomain/"):
            raise WikimediaError("Image license URL does not match")
    else:
        raise WikimediaError("Unsupported Commons license")
    attribution_text = meta("Attribution") or author
    return (
        license_name,
        author,
        url,
        f"{attribution_text} — {license_name}; {info.descriptionurl}",
    )


def file_extension(data: bytes, mime: str) -> str:
    if (
        mime == "image/jpeg"
        and data.startswith(b"\xff\xd8\xff")
        and data.endswith(b"\xff\xd9")
    ):
        return "jpg"
    if (
        mime == "image/png"
        and data.startswith(b"\x89PNG\r\n\x1a\n")
        and data.endswith(b"IEND\xaeB\x60\x82")
    ):
        return "png"
    if (
        mime == "image/webp"
        and data.startswith(b"RIFF")
        and data[8:12] == b"WEBP"
        and int.from_bytes(data[4:8], "little") + 8 == len(data)
    ):
        return "webp"
    raise WikimediaError("Unrecognized image signature or MIME")


def validate_image(
    data: bytes, mime: str, size: tuple[int, int]
) -> tuple[str, int, int]:
    extension = file_extension(data, mime)
    try:
        with Image.open(BytesIO(data)) as image:
            if (
                image.width * image.height > 10_000_000
                or getattr(image, "is_animated", False)
                or Image.MIME.get(image.format or "") != mime
            ):
                raise WikimediaError("Unexpected image dimensions or format")
            width, height = image.size
            # Wikimedia can serve a standard thumbnail width different from
            # the requested metadata size; the decoded aspect must still agree.
            expected_width, expected_height = size
            if abs(width * expected_height - height * expected_width) > 2 * max(
                width, height, expected_width, expected_height
            ):
                raise WikimediaError("Image aspect ratio differs from metadata")
            image.verify()
        with Image.open(BytesIO(data)) as image:
            image.load()
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise WikimediaError("Invalid image data") from exc
    return extension, width, height


_media_lock = threading.Lock()


def _save(root: Path, data: bytes, filename: str) -> None:
    # Windows may deny replacement while another thread reads the same digest.
    with _media_lock:
        _save_locked(root, data, filename)


def _save_locked(root: Path, data: bytes, filename: str) -> None:
    root.mkdir(parents=True, exist_ok=True)
    target = root / filename
    if target.is_file():
        if hashlib.sha256(target.read_bytes()).hexdigest() == filename.split(".")[0]:
            return
        raise WikimediaError("Existing media checksum mismatch")
    with tempfile.NamedTemporaryFile(dir=root, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(data)
        except OSError:
            temporary.unlink(missing_ok=True)
            raise
    try:
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


async def store_material_image(root: Path, image: MaterialImage, data: bytes) -> str:
    """Store verified provider bytes using the existing immutable media cache."""
    digest = hashlib.sha256(data).hexdigest()
    if len(data) > 5_000_000 or digest != image.sha256.lower():
        raise WikimediaError("Material image checksum or size mismatch")
    extension, width, height = await asyncio.to_thread(
        validate_image, data, image.mime, (image.width, image.height)
    )
    if (width, height) != (image.width, image.height):
        raise WikimediaError("Material image dimensions mismatch")
    filename = f"{digest}.{extension}"
    try:
        await asyncio.to_thread(_save, root, data, filename)
    except OSError as exc:
        raise WikimediaError("Could not save material image") from exc
    return filename


class WikimediaMediaStore:
    def __init__(self, http: WikimediaHTTP, root: Path) -> None:
        self.http = http
        self.root = root

    async def download(self, info: ImageInfo) -> tuple[str, str, int, int]:
        url = info.thumburl or info.url
        safe_url(url, MEDIA_HOSTS)
        mime = info.thumbmime or info.mime
        if mime not in {"image/jpeg", "image/png", "image/webp"}:
            raise WikimediaError("Unsupported image MIME")
        data, actual = await self.http.get(url, media=True, max_bytes=5_000_000)
        if actual != mime:
            raise WikimediaError("Image MIME differs from metadata")
        extension, width, height = await asyncio.to_thread(
            validate_image,
            data,
            actual,
            (info.thumbwidth or info.width, info.thumbheight or info.height),
        )
        filename = hashlib.sha256(data).hexdigest() + "." + extension
        try:
            await asyncio.to_thread(_save, self.root, data, filename)
        except OSError as exc:
            raise WikimediaError("Could not save image") from exc
        return filename, actual, width, height
