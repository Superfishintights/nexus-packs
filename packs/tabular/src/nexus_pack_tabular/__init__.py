"""Validate and summarise a bounded table without files, queries or expressions."""

import csv
import io
import json
import math

_MAX_ROWS = 1_000
_MAX_COLUMNS = 64
_MAX_NAME = 128
_MAX_DATA = 128 * 1024
_MAX_RESULT = 512 * 1024
_SELECTORS = {"project": "columns", "group_counts": "by"}


def describe() -> dict:
    """Return a new pack manifest on every call."""
    column = {"type": "string", "minLength": 1, "maxLength": _MAX_NAME}
    selection = {
        "type": "array",
        "items": column,
        "minItems": 1,
        "maxItems": _MAX_COLUMNS,
        "uniqueItems": True,
    }
    row = {
        "type": "object",
        "minProperties": 1,
        "maxProperties": _MAX_COLUMNS,
        "propertyNames": column,
        "additionalProperties": {"type": ["string", "number", "boolean", "null"]},
    }
    data = {
        "description": "CSV text with a header, or uniform flat JSON records. Up to 128 KiB.",
        "type": ["string", "array"],
        "minLength": 1,
        "maxLength": _MAX_DATA,
        "items": row,
        "maxItems": _MAX_ROWS,
    }
    group = {
        "type": "object",
        "properties": {"key": row, "count": {"type": "integer", "minimum": 1}},
        "additionalProperties": False,
        "required": ["key", "count"],
    }
    tools = []
    for name, description, result, item in (
        ("project", "Select columns by exact name in the requested order.", "rows", row),
        ("group_counts", "Count rows for each distinct key in first-seen order.", "groups", group),
    ):
        selector = _SELECTORS[name]
        tools.append(
            {
                "name": name,
                "description": description,
                "input_schema": {
                    "type": "object",
                    "properties": {"data": data, selector: selection},
                    "additionalProperties": False,
                    "required": ["data", selector],
                },
                "output_schema": {
                    "type": "object",
                    "properties": {
                        result: {"type": "array", "items": item, "maxItems": _MAX_ROWS},
                        "row_count": {"type": "integer", "minimum": 0, "maximum": _MAX_ROWS},
                    },
                    "additionalProperties": False,
                    "required": [result, "row_count"],
                },
                "effect": "read",
                "target": {"name": name},
            }
        )
    return {
        "format": 1,
        "name": "tabular",
        "version": "1.0.0",
        "description": "Select columns and count groups in CSV text or flat JSON records.",
        "source": {"kind": "native", "provider": "tabular"},
        "tools": tools,
    }


def _check_names(names: list) -> None:
    if type(names) is not list or not 1 <= len(names) <= _MAX_COLUMNS:
        raise ValueError("Expected 1 to 64 column names")
    for name in names:
        if type(name) is not str or len(name) > _MAX_NAME or not name.strip():
            raise ValueError("Column names must be nonblank strings of at most 128 characters")
        name.encode("utf-8")
    if len(set(names)) != len(names):
        raise ValueError("Column names must be unique")


def _read_csv(text: str) -> tuple[list, list]:
    if len(text) > _MAX_DATA or len(text.encode("utf-8")) > _MAX_DATA:
        raise ValueError("CSV text exceeds 128 KiB")
    reader = csv.reader(io.StringIO(text.removeprefix("\ufeff"), newline=""), strict=True)
    rows = []
    try:
        header = next(reader, [])
        _check_names(header)
        for fields in reader:
            if len(rows) >= _MAX_ROWS:
                raise ValueError("Expected at most 1000 data rows")
            if len(fields) != len(header):
                raise ValueError(f"Wrong field count on CSV line {reader.line_num}")
            rows.append(dict(zip(header, fields)))
    except csv.Error as exc:
        raise ValueError(f"Malformed CSV on line {reader.line_num}") from exc
    return header, rows


def _check_size(value: object, limit: int, error: str) -> None:
    # Stream encoded pieces so a repeated CSV header cannot create a huge JSON string.
    encoder = json.JSONEncoder(ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    for part in encoder.iterencode(value):
        limit -= len(part.encode("utf-8"))
        if limit < 0:
            raise ValueError(error)


def _read_json(rows: list) -> tuple[list, list]:
    if type(rows) is not list or len(rows) > _MAX_ROWS:
        raise ValueError("Expected CSV text or an array of at most 1000 records")
    header = []
    for index, row in enumerate(rows):
        if type(row) is not dict or not 1 <= len(row) <= _MAX_COLUMNS:
            raise ValueError("Each record must be an object with 1 to 64 columns")
        if index == 0:
            header = list(row)
            _check_names(header)
        elif row.keys() != rows[0].keys():
            raise ValueError("All records must have the same columns")
        for value in row.values():
            if value is None or type(value) in (bool, int):
                continue
            if type(value) is float and math.isfinite(value):
                continue
            if type(value) is str and len(value) <= _MAX_DATA:
                continue
            raise ValueError("Cells must be finite JSON scalars within the data limit")
    _check_size(rows, _MAX_DATA, "JSON records exceed 128 KiB")
    return header, rows


def _group_counts(rows: list, columns: list) -> list:
    counts = {}
    for row in rows:
        # Python compares True and 1 as equal. Keep JSON booleans separate from numbers.
        key = tuple((type(row[c]) is bool, row[c]) for c in columns)
        counts[key] = counts.get(key, 0) + 1
    return [
        {"key": {c: value for c, (_, value) in zip(columns, key)}, "count": count}
        for key, count in counts.items()
    ]


async def invoke(name: str, arguments: dict) -> dict:
    """Run a named operation and reject malformed or oversized tables in full."""
    if type(name) is not str or name not in _SELECTORS:
        raise ValueError("Unknown tabular operation")
    selector = _SELECTORS[name]
    if type(arguments) is not dict or arguments.keys() != {"data", selector}:
        raise ValueError(f"Expected exactly data and {selector}")
    columns = arguments[selector]
    _check_names(columns)
    data = arguments["data"]
    header, rows = _read_csv(data) if type(data) is str else _read_json(data)
    if header and not set(columns).issubset(header):
        raise ValueError("Selected columns must exist in the input")
    if name == "project":
        result = {"rows": [{c: row[c] for c in columns} for row in rows]}
    else:
        result = {"groups": _group_counts(rows, columns)}
    result["row_count"] = len(rows)
    _check_size(result, _MAX_RESULT, "Result exceeds 512 KiB. Request less data.")
    return result
