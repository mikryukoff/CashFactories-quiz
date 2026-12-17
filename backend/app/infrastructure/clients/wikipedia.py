from pydantic import ValidationError

from backend.app.infrastructure.clients.dto import Page
from backend.app.infrastructure.clients.http import WikimediaError, WikimediaHTTP


class WikipediaClient:
    def __init__(self, http: WikimediaHTTP) -> None:
        self.http = http

    async def page(self, title: str) -> Page | None:
        data = await self.http.json(
            "https://ru.wikipedia.org/w/api.php",
            {
                "action": "query",
                "format": "json",
                "formatversion": "2",
                "redirects": "1",
                "titles": title,
                "prop": "info|pageprops|extracts",
                "inprop": "url",
                "explaintext": "1",
            },
        )
        try:
            page = data["query"]["pages"][0]
            if "missing" in page or "invalid" in page:
                return None
            return Page.model_validate(page)
        except (ValidationError, KeyError, IndexError, TypeError) as exc:
            raise WikimediaError("Invalid Wikipedia page") from exc
