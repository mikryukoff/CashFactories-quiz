import pytest

from backend.app.domain.models.materials import classify, eligible_page, eligible_title


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Заглавная_страница", False),
        ("Служебная:Поиск", False),
        ("Список фильмов", False),
        ("Звёздные войны: Новая надежда", True),
        ("Москва", True),
    ],
)
def test_title_filter(title: str, expected: bool) -> None:
    assert eligible_title(title) is expected


def test_page_rules() -> None:
    assert eligible_page("Москва", 0, "a" * 250, {"wikibase_item": "Q649"})
    assert not eligible_page("Example", 1, "a" * 250, {"wikibase_item": "Q649"})
    assert not eligible_page(
        "Example", 0, "a" * 250, {"wikibase_item": "Q649", "disambiguation": ""}
    )
    assert (
        classify(
            {
                "P31": [
                    {
                        "rank": "normal",
                        "mainsnak": {"datavalue": {"value": {"id": "Q11424"}}},
                    }
                ]
            }
        )
        == "cinema"
    )
