from copy import deepcopy

import pytest

from backend.app.application.services.source_service import text_limit
from backend.app.domain.models.facts import extract_facts, value_display


def statement() -> dict:
    return {
        "id": "Q1$abc",
        "rank": "normal",
        "mainsnak": {
            "property": "P17",
            "snaktype": "value",
            "datatype": "wikibase-item",
            "datavalue": {"type": "wikibase-entityid", "value": {"id": "Q2"}},
        },
        "references": [{"snaks": {"P248": [{"snaktype": "value"}]}}],
    }


def test_fact_identity_and_reference() -> None:
    facts, rejected = extract_facts(
        "Q1", {"P17": [statement()]}, {"P17": "country", "Q2": "country name"}
    )
    assert not rejected
    assert facts[0].statement_id == "Q1$abc"
    assert facts[0].related_ids == ("Q2",)
    assert facts[0].references


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"qualifiers": {"P585": [{}]}}, "qualified_statement"),
        ({"rank": "deprecated"}, "non_best_rank"),
        ({"references": []}, "no_reference"),
        ({"id": "Q9$abc"}, "missing_or_invalid_value"),
    ],
)
def test_rejected_claims(change: dict, reason: str) -> None:
    raw = statement()
    raw.update(change)
    facts, rejected = extract_facts(
        "Q1", {"P17": [raw]}, {"P17": "country", "Q2": "Country"}
    )
    assert not facts and rejected[reason] == 1


def test_rank_and_reference_selection() -> None:
    normal = statement()
    preferred = deepcopy(normal)
    preferred["rank"] = "preferred"
    preferred["id"] = "Q1$def"
    facts, rejected = extract_facts(
        "Q1", {"P17": [normal, preferred]}, {"P17": "country", "Q2": "Country"}
    )
    assert [f.statement_id for f in facts] == ["Q1$def"]
    assert rejected["non_best_rank"] == 1


def test_dates_and_quantities() -> None:
    value = {
        "time": "+1997-00-00T00:00:00Z",
        "precision": 9,
        "calendarmodel": "http://www.wikidata.org/entity/Q1985727",
        "timezone": 0,
        "before": 0,
        "after": 0,
    }
    assert value_display("time", value, {})[0] == "1997"
    with pytest.raises(ValueError):
        value_display(
            "time",
            {**value, "calendarmodel": "http://www.wikidata.org/entity/Q1985786"},
            {},
        )
    assert (
        value_display(
            "quantity",
            {"amount": "+12", "unit": "http://www.wikidata.org/entity/Q11573"},
            {"Q11573": "m"},
        )[0]
        == "12 m"
    )
    with pytest.raises(ValueError):
        value_display(
            "quantity", {"amount": "+12", "unit": "1", "lowerBound": "+11"}, {}
        )


def test_utf8_text_limit() -> None:
    assert len(text_limit("я" * 40000).encode("utf-8")) == 60000
