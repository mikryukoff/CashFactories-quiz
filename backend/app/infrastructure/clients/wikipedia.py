from pydantic import ValidationError

from backend.app.infrastructure.clients.dto import Entity, Page
from backend.app.infrastructure.clients.http import WikimediaError, WikimediaHTTP


class WikipediaClient:
    def __init__(self, http: WikimediaHTTP) -> None:
        self.http = http

    async def introductions(
        self, entities: list[Entity], language: str
    ) -> dict[str, Page]:
        if language not in ("ru", "en"):
            raise WikimediaError("Unsupported edition")
        titles = {
            e.id: t
            for e in entities
            if isinstance(t := e.sitelinks.get(language + "wiki", {}).get("title"), str)
            and "|" not in t
        }
        result = {}
        for start in range(0, len(titles), 10):
            data = await self.http.json(
                f"https://{language}.wikipedia.org/w/api.php",
                {
                    "action": "query",
                    "format": "json",
                    "formatversion": "2",
                    "prop": "info|pageprops|extracts",
                    "inprop": "url",
                    "explaintext": "1",
                    "exintro": "1",
                    "exlimit": "10",
                    "titles": "|".join(list(titles.values())[start : start + 10]),
                },
            )
            try:
                for item in data["query"]["pages"]:
                    if "missing" in item:
                        continue
                    page = Page.model_validate(item)
                    key = page.pageprops.get("wikibase_item")
                    if (
                        page.ns == 0
                        and isinstance(key, str)
                        and page.lastrevid > 0
                        and titles.get(key) == page.title
                    ):
                        result[key] = page
            except (ValidationError, KeyError, TypeError) as exc:
                raise WikimediaError("Invalid article introduction") from exc
        return result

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
