import hashlib
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image, PngImagePlugin

from backend.app.infrastructure.clients.http import WikimediaError
from backend.app.infrastructure.files.stored_media import gameplay_image


@pytest.mark.parametrize(
    ("format_name", "extension", "mime"),
    [
        ("PNG", "png", "image/png"),
        ("JPEG", "jpg", "image/jpeg"),
        ("WEBP", "webp", "image/webp"),
    ],
)
async def test_gameplay_image_strips_metadata(
    tmp_path: Path, format_name: str, extension: str, mime: str
) -> None:
    marker = "hidden correct answer"
    image = Image.new("RGB", (17, 11), (80, 130, 70))
    exif = Image.Exif()
    exif[270] = marker
    params: dict = {"exif": exif}
    if format_name == "PNG":
        png_info = PngImagePlugin.PngInfo()
        png_info.add_text("Description", marker)
        png_info.add_itxt("XML:com.adobe.xmp", marker)
        params["pnginfo"] = png_info
    if format_name == "WEBP":
        params["xmp"] = marker.encode()
    stream = BytesIO()
    image.save(stream, format=format_name, **params)
    data = stream.getvalue()
    if format_name == "JPEG":
        # APP13 (IPTC/Photoshop) and APP1 (XMP) can carry readable answers
        # independently of EXIF.
        iptc = b"Photoshop 3.0\0" + marker.encode()
        xmp = b"http://ns.adobe.com/xap/1.0/\0" + marker.encode()
        data = (
            data[:2]
            + b"\xff\xed"
            + (len(iptc) + 2).to_bytes(2, "big")
            + iptc
            + b"\xff\xe1"
            + (len(xmp) + 2).to_bytes(2, "big")
            + xmp
            + data[2:]
        )
    assert marker.encode() in data
    digest = hashlib.sha256(data).hexdigest()
    filename = f"{digest}.{extension}"
    (tmp_path / filename).write_bytes(data)
    result = await gameplay_image(
        tmp_path, filename, {"sha256": digest, "mime": mime, "width": 17, "height": 11}
    )
    assert marker.encode() not in result
    with Image.open(BytesIO(result)) as clean, Image.open(BytesIO(data)) as original:
        assert clean.format == "PNG" and not clean.info and not clean.getexif()
        assert clean.convert("RGBA").tobytes() == original.convert("RGBA").tobytes()
    assert (tmp_path / filename).read_bytes() == data


async def test_gameplay_media_rejects_traversal(tmp_path: Path) -> None:
    with pytest.raises(WikimediaError, match="Invalid stored image path"):
        await gameplay_image(tmp_path, "../secret.png", {})
