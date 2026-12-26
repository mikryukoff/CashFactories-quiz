"""Explicit raw-to-semantic property rules for generation materials."""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

type ValueKind = Literal["entity", "date", "quantity", "text"]


@dataclass(frozen=True, slots=True)
class PropertyRule:
    semantic_id: str
    subject_types: tuple[str, ...]
    value_kind: ValueKind
    target_types: tuple[str, ...] = ()
    case_insensitive_text: bool = False
    source_labels: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class QualifierRule:
    semantic_id: str
    parent_properties: tuple[str, ...]
    value_kind: ValueKind
    case_insensitive_text: bool = False


@dataclass(frozen=True, slots=True)
class PropertyMapping:
    properties: Mapping[str, PropertyRule | tuple[PropertyRule, ...]]
    qualifiers: Mapping[str, QualifierRule]

    def resolve(
        self, property_id: str, subject_type: str, property_label: str | None = None
    ) -> PropertyRule | None:
        entry = self.properties.get(property_id)
        variants = (entry,) if isinstance(entry, PropertyRule) else entry or ()
        matches = [
            rule
            for rule in variants
            if subject_type in rule.subject_types
            and (not rule.source_labels or property_label in rule.source_labels)
        ]
        return matches[0] if len(matches) == 1 else None


_BIOGRAPHY: dict[str, PropertyRule | tuple[PropertyRule, ...]] = {
    "birth": PropertyRule("birth_date", ("person",), "date"),
    "death": PropertyRule("death_date", ("person",), "date"),
    "birthplace": PropertyRule("birthplace", ("person",), "entity", ("city",)),
    "deathplace": PropertyRule("deathplace", ("person",), "entity", ("city",)),
    "mentor": PropertyRule("mentor", ("person",), "entity", ("person",)),
    "education": PropertyRule("education", ("person",), "entity", ("organization",)),
    "profession": PropertyRule("occupation", ("person",), "text", (), True),
    "membership": PropertyRule("membership", ("person",), "entity", ("organization",)),
    "first-expedition": PropertyRule("first_expedition", ("person",), "date"),
    "expeditions": PropertyRule("expedition_count", ("person",), "quantity"),
    "home": PropertyRule("workshop_city", ("person",), "entity", ("city",)),
    "journal": PropertyRule("journal_title", ("person",), "text"),
    "created-instrument": PropertyRule(
        "created_instrument", ("person",), "entity", ("instrument",)
    ),
    "created": PropertyRule("creation_date", ("instrument",), "date"),
    "material": (
        PropertyRule(
            "body_material", ("instrument",), "text", (), True, ("материал корпуса",)
        ),
        PropertyRule(
            "base_material", ("instrument",), "text", (), True, ("материал основы",)
        ),
        PropertyRule(
            "tube_material", ("instrument",), "text", (), True, ("материал трубы",)
        ),
    ),
    "diameter": PropertyRule("diameter", ("instrument",), "quantity"),
    "mass": PropertyRule("mass", ("instrument",), "quantity"),
    "location": (
        PropertyRule("storage_location", ("instrument",), "entity", ("organization",)),
        PropertyRule("location", ("organization",), "entity", ("city",)),
    ),
    "purpose": PropertyRule("purpose", ("instrument",), "text", (), True),
    "region": PropertyRule("creation_city", ("instrument",), "entity", ("city",)),
    "width": PropertyRule("width", ("instrument",), "quantity"),
    "height": PropertyRule("height", ("instrument",), "quantity"),
    "markers": PropertyRule("marker_count", ("instrument",), "quantity"),
    "length": PropertyRule("length", ("instrument",), "quantity"),
    "magnification": PropertyRule("magnification", ("instrument",), "quantity"),
    "founded": PropertyRule("foundation_date", ("organization",), "date"),
}

_CULTURE: dict[str, PropertyRule | tuple[PropertyRule, ...]] = {
    "creator": PropertyRule("creator", ("artwork",), "entity", ("person",)),
    "created": PropertyRule("completion_date", ("artwork",), "date"),
    "genre": PropertyRule("genre", ("artwork",), "text", (), True),
    "medium": PropertyRule("material", ("artwork",), "text", (), True),
    "height": PropertyRule("height", ("artwork",), "quantity"),
    "width": PropertyRule("width", ("artwork",), "quantity"),
    "collection": PropertyRule("collection", ("artwork",), "entity", ("museum",)),
    "origin-city": PropertyRule("creation_city", ("artwork",), "entity", ("city",)),
    "series": PropertyRule("series_title", ("artwork",), "text"),
    "palette": PropertyRule("palette", ("artwork",), "text", (), True),
    "acquired": PropertyRule("acquisition_date", ("artwork",), "date"),
    "companion": PropertyRule("companion_work", ("artwork",), "entity", ("artwork",)),
    "motifs": PropertyRule("motif_count", ("artwork",), "quantity"),
    "birth": _BIOGRAPHY["birth"],
    "birthplace": _BIOGRAPHY["birthplace"],
    "mentor": _BIOGRAPHY["mentor"],
    "profession": _BIOGRAPHY["profession"],
    "exhibitions": PropertyRule("exhibition_count", ("person",), "quantity"),
    "location": PropertyRule("location", ("museum",), "entity", ("city",)),
    "founded": PropertyRule("opening_date", ("museum",), "date"),
}

_CINEMA: dict[str, PropertyRule | tuple[PropertyRule, ...]] = {
    "director": PropertyRule("director", ("film",), "entity", ("person",)),
    "writer": PropertyRule("screenwriter", ("film",), "entity", ("person",)),
    "composer": PropertyRule("composer", ("film",), "entity", ("person",)),
    "producer": PropertyRule("producer", ("film",), "entity", ("person",)),
    "cast": PropertyRule("cast", ("film",), "entity", ("person",)),
    "release": PropertyRule("release_date", ("film",), "date"),
    "duration": PropertyRule("duration", ("film",), "quantity"),
    "genre": PropertyRule("genre", ("film",), "text", (), True),
    "filming-city": PropertyRule("filming_city", ("film",), "entity", ("city",)),
    "studio": PropertyRule("studio", ("film",), "entity", ("organization",)),
    "previous": PropertyRule("previous_work", ("film",), "entity", ("film",)),
    "next": PropertyRule("next_work", ("film",), "entity", ("film",)),
    "budget": PropertyRule("budget", ("film",), "quantity"),
    "scenes": PropertyRule("scene_count", ("film",), "quantity"),
    "prop": PropertyRule("film_prop", ("film",), "entity", ("prop",)),
    "maker": PropertyRule("creator", ("prop",), "entity", ("organization",)),
    "material": PropertyRule("material", ("prop",), "text", (), True),
    "height": PropertyRule("height", ("prop",), "quantity"),
    "width": PropertyRule("width", ("prop",), "quantity"),
    "length": PropertyRule("length", ("prop",), "quantity"),
    "mass": PropertyRule("mass", ("prop",), "quantity"),
    "scene": PropertyRule("first_scene", ("prop",), "quantity"),
    "collection": PropertyRule(
        "storage_location", ("prop",), "entity", ("organization",)
    ),
    "birth": _BIOGRAPHY["birth"],
    "birthplace": _BIOGRAPHY["birthplace"],
    "location": PropertyRule("location", ("organization",), "entity", ("city",)),
}

WIKIDATA_MAPPING = PropertyMapping(
    {
        "P569": _BIOGRAPHY["birth"],
        "P570": _BIOGRAPHY["death"],
        "P19": _BIOGRAPHY["birthplace"],
        "P20": _BIOGRAPHY["deathplace"],
        "P22": PropertyRule("father", ("person",), "entity", ("person",)),
        "P25": PropertyRule("mother", ("person",), "entity", ("person",)),
        "P26": PropertyRule("spouse", ("person",), "entity", ("person",)),
        "P3373": PropertyRule("sibling", ("person",), "entity", ("person",)),
        "P57": _CINEMA["director"],
        "P58": _CINEMA["writer"],
        "P86": _CINEMA["composer"],
        "P170": _CULTURE["creator"],
        "P195": _CULTURE["collection"],
        "P2047": _CINEMA["duration"],
        "P272": _CINEMA["studio"],
        "P2048": _CULTURE["height"],
        "P2049": _CULTURE["width"],
        "P69": _BIOGRAPHY["education"],
        "P463": _BIOGRAPHY["membership"],
        "P161": _CINEMA["cast"],
        "P577": _CINEMA["release"],
    },
    {
        "P580": QualifierRule(
            "start_date", ("spouse", "membership", "education", "collection"), "date"
        ),
        "P582": QualifierRule(
            "end_date", ("spouse", "membership", "education", "collection"), "date"
        ),
        "P453": QualifierRule("character_role", ("cast",), "text"),
        "P291": QualifierRule("release_place", ("release_date",), "entity"),
    },
)

# Negative fixtures deliberately reuse the biography vocabulary under their
# own explicitly enumerated dataset identifiers.
_BIOGRAPHY_DATASETS = (
    "biography",
    "insufficient-facts",
    "no-images",
    "insufficient-alternatives",
    "duplicate-claims",
    "multiple-values",
    "conflicting-values",
    "missing-evidence",
    "revision-mismatch",
    "ambiguous-aliases",
    "image-entity-mismatch",
)


def fixture_property_mapping(dataset_id: str) -> PropertyMapping:
    """Build exact source identifiers only for known fixture datasets."""
    if dataset_id in {f"synthetic:{slug}" for slug in _BIOGRAPHY_DATASETS}:
        properties = _BIOGRAPHY
        qualifiers = {"from": QualifierRule("start_date", ("membership",), "date")}
    elif dataset_id == "synthetic:culture":
        properties = _CULTURE
        qualifiers = {}
    elif dataset_id == "synthetic:cinema":
        properties = _CINEMA
        qualifiers = {"role": QualifierRule("character_role", ("cast",), "text")}
    else:
        return PropertyMapping({}, {})
    return PropertyMapping(
        {f"{dataset_id}/property/{key}": rule for key, rule in properties.items()},
        {f"{dataset_id}/property/{key}": rule for key, rule in qualifiers.items()},
    )
