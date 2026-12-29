import asyncio
import json
from datetime import UTC, datetime, timedelta
from importlib.metadata import entry_points
from random import Random

import nexus_pack_calendar as pack
import pytest


def find(calendars, **options):
    return asyncio.run(pack.invoke("find_overlaps", {"calendars": calendars, **options}))


def free(start="2026-06-01T09:00Z", end="2026-06-01T11:00Z"):
    return {"start": start, "end": end}


def test_entry_point_and_manifest():
    (provider,) = entry_points(group="nexus_packs.providers", name="calendar")
    assert provider.load() is pack
    manifest = pack.describe()
    assert json.loads(json.dumps(manifest)) == manifest
    assert manifest["source"] == {"kind": "native", "provider": "calendar"}
    assert manifest["version"] == provider.dist.version == "1.0.0"
    (tool,) = manifest["tools"]
    assert tool["effect"] == "read"
    assert tool["name"] == "find_overlaps"
    assert tool["target"] == {"name": "find_overlaps"}
    manifest["tools"].clear()
    assert len(pack.describe()["tools"]) == 1


def test_normalise_before_intersection_and_minimum_duration():
    calendars = [
        [free("2026-06-01T09:30Z"), free(end="2026-06-01T09:30Z"), free("2026-06-01T10:00Z")],
        [free("2026-06-01T14:45+05:30", "2026-06-01T16:00+05:30")],
        [free("2026-06-01T05:00-04:00", "2026-06-01T06:15-04:00")],
    ]
    assert find(calendars, min_minutes=60, timezone="Europe/London") == {
        "timezone": "Europe/London",
        "windows": [
            {
                "start": "2026-06-01T10:15:00+01:00",
                "end": "2026-06-01T11:15:00+01:00",
                "duration_seconds": 3600,
            }
        ],
    }
    assert find(calendars, min_minutes=61)["windows"] == []


def test_dst_spring_forward_uses_elapsed_time():
    calendars = [[free("2026-03-29T00:30Z", "2026-03-29T01:30Z")]]
    result = find(calendars, timezone="Europe/London")
    assert result["windows"] == [
        {
            "start": "2026-03-29T00:30:00+00:00",
            "end": "2026-03-29T02:30:00+01:00",
            "duration_seconds": 3600,
        }
    ]
    assert find(calendars, min_minutes=61)["windows"] == []


def test_dst_fall_back_preserves_both_occurrences():
    calendars = [[free("2026-10-25T01:30+01:00", "2026-10-25T01:30+00:00")]]
    result = find(calendars, timezone="Europe/London")
    assert result["windows"] == [
        {
            "start": "2026-10-25T01:30:00+01:00",
            "end": "2026-10-25T01:30:00+00:00",
            "duration_seconds": 3600,
        }
    ]


def test_empty_or_touching_and_subminute_windows():
    assert find([[], [free()]]) == {"timezone": "UTC", "windows": []}
    assert find([[free()], [free("2026-06-01T11:00Z", "2026-06-01T12:00Z")]])["windows"] == []
    assert find([[free(end="2026-06-01T09:00:59Z")]])["windows"] == []
    assert find([[free(end="2026-06-01T09:01:01Z")]])["windows"][0]["duration_seconds"] == 61


@pytest.mark.parametrize(
    "arguments",
    [
        None,
        {},
        {"calendars": {}},
        {"calendars": []},
        {"calendars": [None]},
        {"calendars": [[]] * 33},
        {"calendars": [[free()] * 129]},
        {"calendars": [[free()] * 128] * 8 + [[free()]]},
        {"calendars": [[], [{"start": "2026-06-01T09:00Z"}]]},
        {"calendars": [[{**free(), "id": 1}]]},
        {"calendars": [[]], "extra": False},
        {"calendars": [[]], "min_minutes": 0},
        {"calendars": [[]], "min_minutes": 525601},
        {"calendars": [[]], "min_minutes": 1.5},
        {"calendars": [[]], "min_minutes": True},
        {"calendars": [[]], "timezone": 1},
        {"calendars": [[]], "timezone": "Mars/Olympus"},
        {"calendars": [[]], "timezone": "../UTC"},
        {"calendars": [[]], "timezone": "/UTC"},
        {"calendars": [[free("9999-12-31T22:00Z", "9999-12-31T23:00Z")]], "timezone": "Asia/Tokyo"},
    ],
)
def test_strict_arguments(arguments):
    with pytest.raises(ValueError):
        asyncio.run(pack.invoke("find_overlaps", arguments))


@pytest.mark.parametrize(
    "start",
    [
        None,
        123,
        "2026-03-29T01:30",
        "2026-06-01",
        "2026-06-01 09:00Z",
        "2026-02-30T09:00Z",
        "2026-06-01T12:00Z",
        "2026-06-01T11:00Z",
        "2026-06-01T09:00+00:60",
        "2026-06-01T09:00:60Z",
        "0001-01-01T00:00+01:00",
    ],
)
def test_bad_or_ambiguous_windows(start):
    with pytest.raises(ValueError):
        find([[free(start)]])


def test_unsupported_operation():
    with pytest.raises(ValueError):
        asyncio.run(pack.invoke("book", {"calendars": [[free()]]}))


def test_against_minute_by_minute_reference():
    """Compare the interval algorithm with a simple set of free minutes."""
    rng = Random(17)
    epoch = datetime(2026, 1, 1, tzinfo=UTC)

    def stamp(minutes):
        return (epoch + timedelta(minutes=minutes)).isoformat()

    for _ in range(100):
        calendars = []
        expected = set(range(180))
        for _ in range(rng.randint(1, 5)):
            windows = []
            available = set()
            for _ in range(rng.randint(1, 12)):
                start = rng.randrange(180)
                end = min(180, start + rng.randint(1, 60))
                windows.append(free(stamp(start), stamp(end)))
                available.update(range(start, end))
            calendars.append(windows)
            expected &= available
        actual = set()
        previous_end = -1
        for window in find(calendars)["windows"]:
            start = int((datetime.fromisoformat(window["start"]) - epoch).total_seconds() // 60)
            end = int((datetime.fromisoformat(window["end"]) - epoch).total_seconds() // 60)
            assert previous_end < start < end
            assert window["duration_seconds"] == (end - start) * 60
            previous_end = end
            actual.update(range(start, end))
        assert actual == expected


def test_inclusive_calendar_limits_and_input_immutability():
    window = free()
    calendars = [[window] * 32] * 32
    result = find(calendars)
    assert result["windows"] == [
        {
            "start": "2026-06-01T09:00:00+00:00",
            "end": "2026-06-01T11:00:00+00:00",
            "duration_seconds": 7200,
        }
    ]
    assert window == free()
