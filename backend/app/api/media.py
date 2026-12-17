import re

from starlette.exceptions import HTTPException
from starlette.responses import Response
from starlette.staticfiles import StaticFiles
from starlette.types import Scope


class PublicMediaFiles(StaticFiles):
    """Only immutable, verified raster files are publicly served."""

    async def get_response(self, path: str, scope: Scope) -> Response:
        if not re.fullmatch(r"[a-f0-9]{64}\.(jpg|png|webp)", path):
            raise HTTPException(status_code=404)
        response = await super().get_response(path, scope)
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response
