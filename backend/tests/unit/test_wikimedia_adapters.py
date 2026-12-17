from unittest.mock import AsyncMock

import httpx
import pytest

from backend.app.application.services.media_service import MediaService
from backend.app.application.services.source_service import (
    SourceService,
)
from backend.app.domain.enums import SourceType
from backend.app.infrastructure.clients.commons import CommonsClient
from backend.app.infrastructure.clients.dto import Entity, ImageInfo, Page
from backend.app.infrastructure.clients.http import WikimediaError, WikimediaHTTP
from backend.app.infrastructure.clients.wikidata import WikidataClient
from backend.app.infrastructure.clients.wikipedia import WikipediaClient


def page_data() -> dict:
    return dict(
        pageid=42,
        ns=0,
        title="Example",
        fullurl="https://ru.wikipedia.org/wiki/Example",
        lastrevid=100,
        extract="Article text",
        pageprops={"wikibase_item": "Q1"},
    )


def image_data() -> dict:
    return dict(
        url="https://upload.wikimedia.org/a.jpg",
        descriptionurl="https://commons.wikimedia.org/wiki/File:A.jpg",
        mime="image/jpeg",
        width=100,
        height=100,
        sha1="abc",
        thumburl="https://thumb.wikimedia.org/a.jpg",
        thumbmime="image/jpeg",
        thumbwidth=100,
        thumbheight=100,
        extmetadata={
            "Artist": {"value": "Author"},
            "LicenseShortName": {"value": "CC BY 4.0"},
            "LicenseUrl": {"value": "https://creativecommons.org/licenses/by/4.0/"},
        },
    )


async def test_adapter_contracts() -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.host == "ru.wikipedia.org":
            assert request.url.params["redirects"] == "1"
            return httpx.Response(200, json={"query": {"pages": [page_data()]}})
        if request.url.host == "www.wikidata.org":
            return httpx.Response(
                200,
                json={
                    "entities": {
                        "Q1": {"id": "Q1", "labels": {"ru": {"value": "Example"}}}
                    }
                },
            )
        return httpx.Response(
            200, json={"query": {"pages": [{"imageinfo": [image_data()]}]}}
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        h = WikimediaHTTP(client)
        assert (await WikipediaClient(h).page("Alias")).pageid == 42
        assert (await WikidataClient(h).entities(["Q1"]))["Q1"].id == "Q1"
        assert (
            await CommonsClient(h).image("A.jpg")
        ).thumburl == "https://thumb.wikimedia.org/a.jpg"


@pytest.mark.parametrize("adapter", ["page", "entity", "image"])
async def test_invalid_external_dto(adapter: str) -> None:
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json={"wrong": True})
        )
    ) as client:
        h = WikimediaHTTP(client)
        with pytest.raises(WikimediaError):
            if adapter == "page":
                await WikipediaClient(h).page("A")
            elif adapter == "entity":
                await WikidataClient(h).entities(["Q1"])
            else:
                await CommonsClient(h).image("A.jpg")


async def test_material_collection_and_image_relation() -> None:
    root = Entity(
        id="Q1",
        labels={"ru": {"value": "Root"}},
        claims={
            "P17": [
                {
                    "id": "Q1$abc",
                    "rank": "normal",
                    "mainsnak": {
                        "snaktype": "value",
                        "property": "P17",
                        "datatype": "wikibase-item",
                        "datavalue": {
                            "type": "wikibase-entityid",
                            "value": {"id": "Q2"},
                        },
                    },
                    "references": [{"snaks": {"P248": [{}]}}],
                }
            ],
            "P18": [
                {
                    "id": "Q1$img",
                    "rank": "normal",
                    "mainsnak": {
                        "snaktype": "value",
                        "property": "P18",
                        "datatype": "commonsMedia",
                        "datavalue": {"type": "string", "value": "A.jpg"},
                    },
                }
            ],
        },
    )
    entity = Entity(id="Q2", labels={"ru": {"value": "Country"}})
    wikidata = AsyncMock()

    async def entities(ids: list[str], *, claims: bool = False) -> dict[str, Entity]:
        labels = {
            "Q2": entity,
            "P17": Entity(id="P17", labels={"ru": {"value": "country"}}),
        }
        return {k: labels[k] for k in ids if k in labels}

    wikidata.entities.side_effect = entities
    report = await SourceService(wikidata).collect(
        Page.model_validate(page_data()), root
    )
    assert [m.type for m in report.materials] == [SourceType.ARTICLE, SourceType.FACT]
    assert report.materials[1].metadata["subject_id"] == "Q1"
    assert report.materials[1].metadata["related_entity_ids"] == ["Q2"]
    commons = AsyncMock()
    commons.image.return_value = ImageInfo.model_validate(image_data())
    store = AsyncMock()
    store.download.return_value = ("a" * 64 + ".jpg", "image/jpeg", 100, 100)
    await MediaService(commons, store).add_images(report, root.id)
    assert report.materials[-1].type == SourceType.IMAGE
    assert report.materials[-1].metadata["entity_id"] == "Q1"
    assert report.assessment()["images"] == 1
    assert report.assessment()["generation_5x5"] == "not evaluated until I03"
    assert report.rejected["entity_without_usable_image"] == 1
