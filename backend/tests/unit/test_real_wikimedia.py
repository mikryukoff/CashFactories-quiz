from copy import deepcopy

import httpx
import pytest

from backend.app.domain.models.facts import extract_facts
from backend.app.domain.wikimedia_evidence import citation, life_date
from backend.app.infrastructure.clients.http import (
    WikimediaError,
    WikimediaHTTP,
    collection_budget,
)
from backend.app.infrastructure.clients.wikidata import WikidataClient
from backend.tests.unit.test_wikidata_facts import statement


def test_biography_date_position() -> None:
    lead = "Example (3 January 1879 – 20 April 1950) was a writer."
    assert life_date(lead, "P569", "1879-01-03")
    assert life_date(lead, "P570", "1950-04-20")
    assert life_date(lead, "P569", "1950-04-20") is False
    assert life_date("Example (около 1 января 1900)", "P569", "1900-01-01") is None


def test_reference_provenance() -> None:
    def ref(key: str, value: object) -> dict:
        return {
            key: [
                {
                    "property": key,
                    "snaktype": "value",
                    "datavalue": {
                        "value": value,
                        "type": "string"
                        if isinstance(value, str)
                        else "wikibase-entityid",
                    },
                }
            ]
        }

    origin = ref("P248", {"id": "Q36578"})
    assert citation({"snaks": origin})
    assert not citation({"snaks": ref("P143", {"id": "Q36578"})})
    assert not citation({"snaks": ref("P248", {"id": "Q1"})})
    assert not citation({"snaks": ref("P854", "https://example.org/unverified")})
    assert not citation(
        {"snaks": {**origin, **ref("P1065", "https://example.org/unverified")}}
    )
    assert not citation({"snaks": {**origin, **ref("P813", "yesterday")}})


def test_role_preserves_statement_and_rejects_unknown_context() -> None:
    raw = statement()
    raw["id"] = "q1$abc"
    raw["mainsnak"]["property"] = "P161"
    role = deepcopy(raw["mainsnak"])
    role.update(
        property="P453", datavalue={"type": "wikibase-entityid", "value": {"id": "Q3"}}
    )
    raw["qualifiers"] = {"P453": [role]}
    labels = {"Q2": "Actor", "P161": "cast", "Q3": "Character"}
    facts, _ = extract_facts("Q1", {"P161": [raw]}, labels)
    assert facts[0].statement_id == "q1$abc"
    assert facts[0].qualifiers["P453"]["display"] == "Character"
    raw["qualifiers"]["P291"] = [role]
    assert not extract_facts("Q1", {"P161": [raw]}, labels)[0]


async def test_redirect_batches_and_budget() -> None:
    def reply(request: httpx.Request) -> httpx.Response:
        args = request.url.params
        assert "aliases" in args["props"] and args["redirects"] == "yes"
        ids = args["ids"].split("|")
        assert len(ids) <= 40
        items = {key: {"id": key} for key in ids}
        if "Q1" in items:
            del items["Q1"]
            items["Q99"] = {"id": "Q99", "aliases": {"en": [{"value": "Other"}]}}
        return httpx.Response(
            200, json={"entities": items, "redirects": [{"from": "Q1", "to": "Q99"}]}
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as client:
        wd = WikidataClient(WikimediaHTTP(client))
        with collection_budget() as budget:
            found = await wd.entities([f"Q{i}" for i in range(1, 42)])
            assert found["Q1"].id == "Q99" and found["Q1"].aliases["en"]
            assert budget.requests == 2 and budget.size > 0
            budget.max_requests = 2
            with pytest.raises(WikimediaError, match="budget"):
                await wd.entities(["Q42"])
