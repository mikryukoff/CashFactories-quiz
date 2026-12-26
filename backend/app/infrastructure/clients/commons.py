from pydantic import ValidationError

from backend.app.infrastructure.clients.dto import ImageInfo
from backend.app.infrastructure.clients.http import WikimediaError, WikimediaHTTP


class CommonsClient:
    def __init__(self, http: WikimediaHTTP) -> None:
        self.http = http

    async def image(self, filename: str) -> ImageInfo | None:
        data = await self.http.json(
            "https://commons.wikimedia.org/w/api.php",
            {
                "action": "query",
                "format": "json",
                "formatversion": "2",
                "titles": "File:" + filename,
                "prop": "imageinfo|info",
                "iiprop": "url|mime|thumbmime|size|extmetadata|sha1",
                "iiurlwidth": "500",
                "iilimit": "1",
            },
        )
        try:
            page = data["query"]["pages"][0]
            if "missing" in page or not page.get("imageinfo"):
                return None
            return ImageInfo.model_validate(
                {
                    **page["imageinfo"][0],
                    "pageid": page.get("pageid"),
                    "lastrevid": page.get("lastrevid"),
                }
            )
        except (ValidationError, KeyError, IndexError, TypeError) as exc:
            raise WikimediaError("Invalid Commons image information") from exc
