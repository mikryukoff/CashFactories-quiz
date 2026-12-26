"""Pure rules for accepting Wikimedia material."""

import re

# Direct Wikidata instance-of classes. Unknown classes remain in "other".
CATEGORY_CLASSES = {
    "cinema": {"Q11424", "Q5398426", "Q24856"},
    "geography": {"Q515", "Q6256", "Q82794", "Q486972", "Q8502", "Q4022"},
    "history": {"Q198", "Q178561", "Q1190554"},
    "science": {"Q16521", "Q11344", "Q8054", "Q7187", "Q11173", "Q12136"},
    "culture": {"Q571", "Q3305213", "Q482994", "Q7366", "Q8261"},
    "person": {"Q5"},
}
EXCLUDED_CLASSES = {"Q4167410", "Q13406463", "Q11266439", "Q15138389"}
FACT_PROPERTIES = {
    "P69",
    "P108",
    "P166",
    "P101",
    "P800",
    "P186",
    "P195",
    "P272",
    "P1431",
    "P2047",
    "P22",
    "P25",
    "P26",
    "P40",
    "P3373",
    "P184",
    "P185",
    "P344",
    "P1040",
    "P1066",
    "P802",
    "P31",
    "P17",
    "P19",
    "P20",
    "P27",
    "P36",
    "P50",
    "P57",
    "P58",
    "P106",
    "P131",
    "P136",
    "P170",
    "P171",
    "P175",
    "P279",
    "P364",
    "P495",
    "P569",
    "P570",
    "P571",
    "P577",
    "P123",
    "P225",
    "P276",
    "P176",
    "P144",
    "P840",
    "P161",
    "P86",
    "P162",
    "P179",
    "P155",
    "P156",
    "P178",
    "P400",
    "P641",
    "P159",
    "P463",
    "P97",
    "P1001",
    "P1082",
    "P2044",
    "P2046",
    "P2048",
    "P2049",
}


def eligible_title(title: str) -> bool:
    normalized = title.replace("_", " ").strip().casefold()
    return bool(normalized) and not (
        normalized in {"заглавная страница", "main page"}
        or normalized.startswith(
            (
                "список ",
                "списки ",
                "категория:",
                "служебная:",
                "википедия:",
                "шаблон:",
                "файл:",
                "обсуждение:",
                "портал:",
            )
        )
    )


def instance_ids(claims: dict) -> set[str]:
    result = set()
    for statement in claims.get("P31", []):
        if not isinstance(statement, dict) or statement.get("rank") == "deprecated":
            continue
        value = statement.get("mainsnak", {}).get("datavalue", {}).get("value")
        if isinstance(value, dict) and isinstance(value.get("id"), str):
            result.add(value["id"])
    return result


def classify(claims: dict) -> str:
    classes = instance_ids(claims)
    for category, ids in CATEGORY_CLASSES.items():
        if classes & ids:
            return category
    return "other"


def eligible_page(title: str, namespace: int, extract: str, props: dict) -> bool:
    return (
        namespace == 0
        and eligible_title(title)
        and len(extract.strip()) >= 200
        and "disambiguation" not in props
        and isinstance(props.get("wikibase_item"), str)
        and bool(re.fullmatch(r"Q[1-9][0-9]*", props["wikibase_item"]))
    )


def eligible_entity(claims: dict) -> bool:
    return (
        not instance_ids(claims) & EXCLUDED_CLASSES
        and len(FACT_PROPERTIES & claims.keys()) >= 3
    )
