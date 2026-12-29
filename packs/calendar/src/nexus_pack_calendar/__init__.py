"""Intersect explicit free windows on a UTC timeline, then localise the result."""

import re
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from importlib.resources import files
from zoneinfo import ZoneInfo

_MAX_CALENDARS = 32
_MAX_PER_CALENDAR = 128
_MAX_WINDOWS = 1_024
_MAX_MINUTES = 525_600
_INSTANT = (
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T(?:[01][0-9]|2[0-3]):[0-5][0-9]"
    r"(?::[0-5][0-9])?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])"
)
_Window = tuple[datetime, datetime]


def describe() -> dict:
    """Return a new pack manifest on every call."""
    instant = {
        "type": "string",
        "description": "An instant such as 2026-06-01T09:00Z or 2026-06-01T10:00:00+01:00.",
        "pattern": f"^{_INSTANT}$",
        "maxLength": 25,
    }
    free = {
        "type": "object",
        "properties": {"start": instant, "end": instant},
        "required": ["start", "end"],
        "additionalProperties": False,
    }
    zone = {"type": "string", "minLength": 1, "maxLength": 128}
    overlap = {
        "type": "object",
        "properties": {
            "start": {"type": "string"},
            "end": {"type": "string"},
            "duration_seconds": {"type": "integer", "minimum": 60},
        },
        "required": ["start", "end", "duration_seconds"],
        "additionalProperties": False,
    }
    return {
        "format": 1,
        "name": "calendar",
        "version": "1.0.0",
        "description": "Find shared free time across calendars with explicit time offsets.",
        "source": {"kind": "native", "provider": "calendar"},
        "tools": [
            {
                "name": "find_overlaps",
                "description": "Find all shared free intervals long enough for a meeting.",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "calendars": {
                            "type": "array",
                            "description": "One array of free windows per calendar. At most 1024 windows in total.",
                            "minItems": 1,
                            "maxItems": _MAX_CALENDARS,
                            "items": {
                                "type": "array",
                                "maxItems": _MAX_PER_CALENDAR,
                                "items": free,
                            },
                        },
                        "min_minutes": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": _MAX_MINUTES,
                            "default": 1,
                        },
                        "timezone": {
                            **zone,
                            "description": "IANA time zone for the output, such as Europe/London.",
                            "default": "UTC",
                        },
                    },
                    "required": ["calendars"],
                    "additionalProperties": False,
                },
                "output_schema": {
                    "type": "object",
                    "properties": {
                        "timezone": zone,
                        "windows": {"type": "array", "items": overlap, "maxItems": _MAX_WINDOWS},
                    },
                    "required": ["timezone", "windows"],
                    "additionalProperties": False,
                },
                "effect": "read",
                "target": {"name": "find_overlaps"},
            }
        ],
    }


@lru_cache(maxsize=32)
def _zone(name: str) -> ZoneInfo:
    # Resolve only names listed by the installed database, independent of the host's zone.
    database = files("tzdata")
    if name not in database.joinpath("zones").read_text(encoding="utf-8").splitlines():
        raise ValueError("Unknown IANA time zone")
    with database.joinpath("zoneinfo", *name.split("/")).open("rb") as stream:
        return ZoneInfo.from_file(stream, key=name)


def _instant(value: str) -> datetime:
    if type(value) is not str or not re.fullmatch(_INSTANT, value):
        raise ValueError("Use YYYY-MM-DDTHH:MM[:SS] with Z or an explicit offset such as +01:00")
    try:
        return datetime.fromisoformat(value).astimezone(UTC)
    except (ValueError, OverflowError) as exc:
        raise ValueError("Invalid date or time outside the supported range") from exc


def _merge(windows: list) -> list[_Window]:
    intervals = []
    for window in windows:
        if type(window) is not dict or window.keys() != {"start", "end"}:
            raise ValueError("A free window must contain exactly start and end")
        start, end = _instant(window["start"]), _instant(window["end"])
        if end <= start:
            raise ValueError("A free window must end after it starts")
        intervals.append((start, end))

    merged = []
    for start, end in sorted(intervals):
        if merged and start <= merged[-1][1]:
            previous_start, previous_end = merged[-1]
            merged[-1] = (previous_start, max(previous_end, end))
        else:
            merged.append((start, end))
    return merged


def _intersect(left: list[_Window], right: list[_Window]) -> list[_Window]:
    """Intersect sorted, disjoint intervals in a single pass."""
    result = []
    i = j = 0
    while i < len(left) and j < len(right):
        start = max(left[i][0], right[j][0])
        end = min(left[i][1], right[j][1])
        if start < end:
            result.append((start, end))
        if left[i][1] <= right[j][1]:
            i += 1
        else:
            j += 1
    return result


async def invoke(name: str, arguments: dict) -> dict:
    """Find maximal intervals where every supplied calendar is free."""
    if type(name) is not str or name != "find_overlaps":
        raise ValueError("Unknown calendar operation")
    if type(arguments) is not dict or arguments.keys() - {"calendars", "min_minutes", "timezone"}:
        raise ValueError("Expected calendars and optional min_minutes and timezone")
    calendars = arguments.get("calendars")
    if type(calendars) is not list or not 1 <= len(calendars) <= _MAX_CALENDARS:
        raise ValueError("Expected 1 to 32 calendars")
    minutes = arguments.get("min_minutes", 1)
    if type(minutes) is not int or not 1 <= minutes <= _MAX_MINUTES:
        raise ValueError("min_minutes must be an integer from 1 to 525600")
    timezone = arguments.get("timezone", "UTC")
    if type(timezone) is not str or not 1 <= len(timezone) <= 128:
        raise ValueError("Expected an IANA time zone name")
    zone = _zone(timezone)

    common = None
    count = 0
    for windows in calendars:
        if type(windows) is not list or len(windows) > _MAX_PER_CALENDAR:
            raise ValueError("Each calendar must contain at most 128 free windows")
        count += len(windows)
        if count > _MAX_WINDOWS:
            raise ValueError("Expected at most 1024 free windows in total")
        merged = _merge(windows)
        common = merged if common is None else _intersect(common, merged)

    result = []
    minimum = timedelta(minutes=minutes)
    for start, end in common:
        if end - start >= minimum:
            try:
                result.append(
                    {
                        "start": start.astimezone(zone).isoformat(),
                        "end": end.astimezone(zone).isoformat(),
                        "duration_seconds": int((end - start).total_seconds()),
                    }
                )
            except OverflowError as exc:
                raise ValueError("Local result outside the supported date range") from exc
    return {"timezone": timezone, "windows": result}
