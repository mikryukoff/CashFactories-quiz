"""Validate an existing content-addressed image without network access."""

import asyncio
import hashlib
import re
from pathlib import Path

from backend.app.infrastructure.clients.http import WikimediaError
from backend.app.infrastructure.files.wikimedia_media import validate_image


def _verify_image(root: Path, filename: str, metadata: dict[str, object]) -> None:
    if not re.fullmatch(r"[a-f0-9]{64}\.(jpg|png|webp)", filename):
        raise WikimediaError("Invalid stored image path")
    try:
        base = root.resolve()
        path = (base / filename).resolve()
    except (OSError, RuntimeError) as exc:
        raise WikimediaError("Invalid stored image path") from exc
    if not path.is_relative_to(base):
        raise WikimediaError("Invalid stored image path")
    nested = metadata.get("image")
    image = nested if isinstance(nested, dict) else metadata
    mime, width, height = image.get("mime"), image.get("width"), image.get("height")
    digest, suffix = filename.split(".")
    if (
        not isinstance(mime, str)
        or type(width) is not int
        or type(height) is not int
        or width <= 0
        or height <= 0
        or image.get("sha256") != digest
    ):
        raise WikimediaError("Invalid stored image metadata")
    try:
        with path.open("rb") as file:
            data = file.read(5_000_001)
    except OSError as exc:
        raise WikimediaError("Stored image is unavailable") from exc
    if len(data) > 5_000_000 or hashlib.sha256(data).hexdigest() != digest:
        raise WikimediaError("Stored image checksum or size mismatch")
    extension, actual_width, actual_height = validate_image(data, mime, (width, height))
    if (extension, actual_width, actual_height) != (suffix, width, height):
        raise WikimediaError("Stored image metadata mismatch")


async def verify_stored_image(
    root: Path, filename: str, metadata: dict[str, object]
) -> None:
    await asyncio.to_thread(_verify_image, root, filename, metadata)
