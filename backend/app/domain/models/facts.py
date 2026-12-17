"""Conservative extraction of unqualified Wikidata statements."""

import re
from collections import Counter
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation

from backend.app.domain.models.materials import FACT_PROPERTIES

QID = re.compile(r"Q[1-9][0-9]*")
TIME_PROPERTIES = {"P569", "P570", "P571", "P577"}
QUANTITY_PROPERTIES = {"P1082", "P2044", "P2046", "P2048", "P2049"}


def property_datatype(prop: str) -> str:
    if prop in TIME_PROPERTIES:
        return "time"
    if prop in QUANTITY_PROPERTIES:
        return "quantity"
    return "string" if prop == "P225" else "wikibase-item"


@dataclass(frozen=True, slots=True)
class Fact:
    property_id: str
    statement_id: str
    rank: str
    datatype: str
    value: object
    value_display: str
    references: list[dict]
    related_ids: tuple[str, ...]


def best_statements(statements: list) -> list[dict]:
    valid = [
        s
        for s in statements
        if isinstance(s, dict) and s.get("rank") in {"normal", "preferred"}
    ]
    preferred = [s for s in valid if s["rank"] == "preferred"]
    return preferred or valid


def value_display(
    datatype: str, value: object, labels: dict[str, str]
) -> tuple[str, tuple[str, ...]]:
    if datatype == "wikibase-item" and isinstance(value, dict):
        item = value.get("id")
        if isinstance(item, str) and QID.fullmatch(item) and labels.get(item):
            return labels[item], (item,)
    if datatype == "time" and isinstance(value, dict):
        raw = value.get("time", "")
        match = (
            re.fullmatch(r"\+(\d{4})-(\d{2})-(\d{2})T00:00:00Z", raw)
            if isinstance(raw, str)
            else None
        )
        precision = value.get("precision")
        if (
            match
            and precision in (9, 10, 11)
            and value.get("calendarmodel") == "http://www.wikidata.org/entity/Q1985727"
            and all(value.get(k) == 0 for k in ("timezone", "before", "after"))
        ):
            year, month, day = map(int, match.groups())
            date(year, month if precision >= 10 else 1, day if precision == 11 else 1)
            return raw[1 : 5 if precision == 9 else 8 if precision == 10 else 11], ()
    if datatype == "quantity" and isinstance(value, dict):
        try:
            amount = Decimal(value["amount"])
            if not amount.is_finite() or any(
                Decimal(value[k]) != amount
                for k in ("lowerBound", "upperBound")
                if k in value
            ):
                raise ValueError("uncertain quantity")
            unit = value["unit"]
            if unit == "1":
                return str(amount), ()
            match = re.fullmatch(
                r"https?://www.wikidata.org/entity/(Q[1-9][0-9]*)", unit
            )
            if match and labels.get(match[1]):
                return f"{amount} {labels[match[1]]}", (match[1],)
        except (KeyError, TypeError, InvalidOperation):
            pass
    if (
        datatype == "string"
        and isinstance(value, str)
        and value.strip()
        and len(value) <= 300
    ):
        return value.strip(), ()
    raise ValueError("unsupported or ambiguous value")


def needed_labels(claims: dict) -> set[str]:
    ids = set()
    for property_id in FACT_PROPERTIES & claims.keys():
        ids.add(property_id)
        statements = claims[property_id]
        if not isinstance(statements, list):
            continue
        for statement in best_statements(statements):
            snak = statement.get("mainsnak")
            if not isinstance(snak, dict):
                continue
            dv = snak.get("datavalue")
            value = dv.get("value") if isinstance(dv, dict) else None
            if isinstance(value, dict):
                identifier = (
                    value.get("id") or str(value.get("unit", "")).rsplit("/", 1)[-1]
                )
                if isinstance(identifier, str) and QID.fullmatch(identifier):
                    ids.add(identifier)
    return ids


def extract_facts(
    subject_id: str, claims: dict, labels: dict[str, str]
) -> tuple[list[Fact], dict[str, int]]:
    rejected: Counter[str] = Counter()
    facts = []
    seen = set()
    for prop, statements in sorted(claims.items()):
        if not isinstance(statements, list):
            rejected["malformed"] += 1
            continue
        if prop not in FACT_PROPERTIES:
            rejected["property_not_supported"] += len(statements)
            continue
        best = best_statements(statements)
        rejected["non_best_rank"] += len(statements) - len(best)
        for statement in best:
            if statement.get("qualifiers"):
                rejected["qualified_statement"] += 1
                continue
            snak = statement.get("mainsnak")
            sid = statement.get("id")
            if (
                not isinstance(snak, dict)
                or snak.get("snaktype") != "value"
                or snak.get("property") != prop
                or not isinstance(sid, str)
                or not sid.startswith(subject_id + "$")
            ):
                rejected["missing_or_invalid_value"] += 1
                continue
            datatype = snak.get("datatype")
            if datatype != property_datatype(prop):
                rejected["property_datatype_mismatch"] += 1
                continue
            dv = snak.get("datavalue")
            if not isinstance(dv, dict) or not labels.get(prop):
                rejected["missing_label_or_value"] += 1
                continue
            value = dv.get("value")
            expected_type = {
                "wikibase-item": "wikibase-entityid",
                "time": "time",
                "quantity": "quantity",
                "string": "string",
            }
            if not isinstance(datatype, str) or expected_type.get(datatype) != dv.get(
                "type"
            ):
                rejected["unsupported_datatype"] += 1
                continue
            if datatype == "string" and prop != "P225":
                rejected["unsupported_string"] += 1
                continue
            refs = statement.get("references")
            if (
                not isinstance(refs, list)
                or not refs
                or not all(isinstance(r, dict) and r.get("snaks") for r in refs)
            ):
                rejected["no_reference"] += 1
                continue
            try:
                display, related = value_display(datatype, value, labels)
            except (ValueError, TypeError, OverflowError):
                rejected["ambiguous_or_unsupported_value"] += 1
                continue
            key = (prop, display, related)
            if key in seen:
                rejected["duplicate"] += 1
                continue
            seen.add(key)
            facts.append(
                Fact(
                    prop,
                    sid,
                    statement["rank"],
                    datatype,
                    value,
                    display,
                    refs,
                    related,
                )
            )
    return facts, {reason: count for reason, count in rejected.items() if count}
