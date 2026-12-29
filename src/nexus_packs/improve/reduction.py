"""A closed data format for filtering flat rows and returning one integer."""

from __future__ import annotations

from nexus_packs.errors import NexusError
from nexus_packs.validation import size

_PROGRAM = "Invalid reduction program."
_INPUT = "Invalid reduction input."
_NUMERIC = ("sum", "min", "max")
_LIMIT = 1_000_000_000


def _key(name) -> bool:
    return (
        type(name) is str
        and 1 <= len(name) <= 32
        and name.isascii()
        and name[0].isalpha()
        and name.replace("_", "a").isalnum()
    )


def _scalar(value) -> bool:
    if type(value) is str:
        return len(value) <= 128 and not any("\ud800" <= ch <= "\udfff" for ch in value)
    return value is None or type(value) is bool or (type(value) is int and abs(value) <= _LIMIT)


def validate_program(program: dict) -> None:
    if type(program) is not dict or program.get("reduce") not in (
        *_NUMERIC,
        "count",
        "count_distinct",
    ):
        raise NexusError(_PROGRAM)
    keys = {"where", "reduce"}
    if program["reduce"] != "count":
        keys.add("field")
        if not _key(program.get("field")):
            raise NexusError(_PROGRAM)
    where = program.get("where")
    if program.keys() != keys or type(where) is not list or len(where) > 4:
        raise NexusError(_PROGRAM)
    seen = set()
    for condition in where:
        if (
            type(condition) is not dict
            or condition.keys() != {"field", "equals"}
            or not _key(condition["field"])
            or condition["field"] in seen
            or not _scalar(condition["equals"])
        ):
            raise NexusError(_PROGRAM)
        seen.add(condition["field"])


def input_schema(program: dict) -> dict:
    validate_program(program)
    number = {"type": "integer", "minimum": -_LIMIT, "maximum": _LIMIT}
    scalar = {
        "anyOf": [
            number,
            {"type": ["boolean", "null"]},
            {"type": "string", "maxLength": 128, "not": {"pattern": r"[\uD800-\uDFFF]"}},
        ]
    }
    filters = {item["field"]: {"const": item["equals"]} for item in program["where"]}
    fields = dict.fromkeys(filters, scalar)
    if "field" in program:
        fields[program["field"]] = number if program["reduce"] in _NUMERIC else scalar
    row = {
        "type": "object",
        "maxProperties": 32,
        "propertyNames": {
            "maxLength": 32,
            "pattern": "^[A-Za-z]",
            "not": {"pattern": "[^A-Za-z0-9_]"},
        },
        "properties": fields,
        "required": list(fields),
        "additionalProperties": scalar,
    }
    rows = {"type": "array", "maxItems": 1000, "items": row}
    if program["reduce"] in ("min", "max"):
        rows["contains"] = {"properties": filters}
    return {
        "type": "object",
        "properties": {"rows": rows},
        "required": ["rows"],
        "additionalProperties": False,
    }


def evaluate(program: dict, arguments: dict) -> dict:
    validate_program(program)
    if type(arguments) is not dict or arguments.keys() != {"rows"}:
        raise NexusError(_INPUT)
    rows = arguments["rows"]
    if type(rows) is not list or len(rows) > 1000:
        raise NexusError(_INPUT)
    op, field = program["reduce"], program.get("field")
    filters = {item["field"]: item["equals"] for item in program["where"]}
    values = []
    for row in rows:
        if (
            type(row) is not dict
            or len(row) > 32
            or not filters.keys() <= row.keys()
            or (field and field not in row)
            or any(not _key(key) or not _scalar(value) for key, value in row.items())
            or (op in _NUMERIC and type(row[field]) is not int)
        ):
            raise NexusError(_INPUT)
        if all(type(row[k]) is type(v) and row[k] == v for k, v in filters.items()):
            values.append(row[field] if field else 1)
    try:
        size(arguments)
    except NexusError:
        raise NexusError(_INPUT) from None
    if op == "count":
        value = len(values)
    elif op == "count_distinct":
        value = len({(type(v), v) for v in values})
    elif op == "sum":
        value = sum(values)
    elif values:
        value = min(values) if op == "min" else max(values)
    else:
        raise NexusError(_INPUT)
    return {"value": value}
