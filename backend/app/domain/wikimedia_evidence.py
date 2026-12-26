"""Conservative checks for named sources, biography dates and family links."""

import re
from datetime import date

from backend.app.domain.models.facts import QID, best_statements, value_display

# Named catalogues, biographies and genealogical works. No arbitrary URL
# is fetched. An attribution still requires a separate content match.
CATALOGUES = set(
    """Q75653886 Q21401824 Q36578 Q29861311 Q746368 Q136450325
Q19938912 Q19847326 Q237227 Q5375741 Q1234408 Q17565097 Q98769076 Q107343683
Q83365652 Q23833686 Q3407324 Q31964 Q15706812 Q1202222 Q1789619 Q15525082
Q1956766""".split()
)
MONTHS = """января февраля марта апреля мая июня июля
августа сентября октября ноября декабря""".split()
EN = """January February March April May June July
August September October November December""".split()
_WEB = re.compile(r"https://(?:[a-z0-9-]+\.)+[a-z]{2,}/[^\s@]+", re.I)


def citation(ref: dict) -> bool:
    """Check provenance only. P143, retrieval and archive are not sources."""
    origin = False
    try:
        for key, items in ref["snaks"].items():
            if key not in {"P248", "P143", "P854", "P813", "P1065"}:
                continue
            if not isinstance(items, list) or not items:
                return False
            for item in items:
                if item["property"] != key or item["snaktype"] != "value":
                    return False
                dv = item["datavalue"]
                v = dv["value"]
                if key in {"P248", "P143"}:
                    if dv["type"] != "wikibase-entityid" or not QID.fullmatch(v["id"]):
                        return False
                    origin |= key == "P248" and v["id"] in CATALOGUES
                elif key == "P813":
                    if dv["type"] != "time" or v["precision"] != 11:
                        return False
                    value_display("time", v, {})
                else:
                    if dv["type"] != "string" or not _WEB.fullmatch(v):
                        return False
                    if key == "P1065" and not v.startswith(
                        (
                            "https://web.archive.org/",
                            "https://archive.",
                            "https://arquivo.pt/",
                        )
                    ):
                        return False
                    if key == "P854" and re.match(
                        r"https://(?:www\.)?(?:data\.matricula-online\.eu/de/(?:deutschland|oesterreich)/.+|bbc\.(?:co\.uk|com)|britannica\.com|royal\.uk|whitehouse\.gov|nytimes\.com|theguardian\.com|reaganlibrary\.gov|reaganfoundation\.org|congress\.gov)/",
                        v,
                        re.I,
                    ):
                        origin = True
    except (KeyError, ValueError, TypeError, AttributeError, OverflowError):
        return False
    return origin


def targets(claims: dict, p: str) -> dict[str, dict]:
    raw = claims.get(p, [])
    result = {}
    for s in best_statements(raw if isinstance(raw, list) else []):
        try:
            snak = s["mainsnak"]
            key = snak["datavalue"]["value"]["id"]
            if (
                snak["property"] == p
                and snak["snaktype"] == "value"
                and snak["datatype"] == "wikibase-item"
                and QID.fullmatch(key)
            ):
                result[key] = s
        except (KeyError, TypeError):
            continue
    return result


def subject_category(claims: dict) -> str:
    occupations = targets(claims, "P106")
    for kind, ids in (
        ("history", {"Q116"}),
        ("politics", {"Q82955"}),
        ("science", {"Q520549", "Q18805", "Q169470", "Q593644", "Q901"}),
        ("cinema", {"Q2526255", "Q10800557", "Q33999"}),
        ("culture", {"Q36834", "Q36180", "Q639669"}),
    ):
        if ids & occupations.keys():
            return kind
    return "person"


def life_date(text: str, prop: str, iso: str) -> bool | None:
    """True/False for an explicit match/conflict, None if no clear date."""
    if len(iso) != 10 or prop not in ("P569", "P570"):
        return None
    d = date.fromisoformat(iso)
    lead = text[:650].split("\n")[0]
    if "(" not in lead:
        return None
    lead = lead.split("(", 1)[1].replace("[…]", "").replace("\u00a0", " ")
    months = "|".join(MONTHS + EN)
    matches = list(
        re.finditer(
            rf"\b(?:\d{{1,2}} (?:{months})|(?:{months}) \d{{1,2}},?) \d{{4}}\b", lead
        )
    )
    if not matches or re.search(
        r"\b(?:около|circa|ок\.|possibly|или|or)\b", lead[: matches[0].end() + 5]
    ):
        return None
    index = int(prop == "P570")
    if index and (
        len(matches) < 2
        or not re.search("[–—-]", lead[matches[0].end() : matches[1].start()])
    ):
        return None
    month = EN[d.month - 1]
    return matches[index][0] in (
        f"{d.day} {MONTHS[d.month - 1]} {d.year}",
        f"{d.day} {month} {d.year}",
        f"{month} {d.day}, {d.year}",
        f"{month} {d.day} {d.year}",
    )
