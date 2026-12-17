import re

from pydantic import ValidationError

from backend.app.infrastructure.clients.dto import Entity
from backend.app.infrastructure.clients.http import WikimediaError, WikimediaHTTP


class WikidataClient:
    def __init__(self, http: WikimediaHTTP) -> None:
        self.http = http

    async def entities(
        self, ids: list[str], *, claims: bool = False
    ) -> dict[str, Entity]:
        if not all(re.fullmatch(r"[QP][1-9][0-9]*", item) for item in ids):
            raise WikimediaError("Invalid Wikidata identifier")
        result = {}
        for start in range(0, len(ids), 40):
            data = await self.http.json(
                "https://www.wikidata.org/w/api.php",
                {
                    "action": "wbgetentities",
                    "format": "json",
                    "ids": "|".join(ids[start : start + 40]),
                    "languages": "ru|en",
                    "props": "labels|descriptions|claims|info" if claims else "labels",
                },
            )
            try:
                for item, raw in data["entities"].items():
                    if "missing" not in raw:
                        entity = Entity.model_validate(raw)
                        if item != entity.id:
                            raise WikimediaError("Unexpected entity identifier")
                        result[item] = entity
            except (ValidationError, KeyError, AttributeError, TypeError) as exc:
                raise WikimediaError("Invalid Wikidata entities") from exc
        return result
