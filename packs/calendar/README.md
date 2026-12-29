# Calendar

Find the times when every calendar is free. Provide the free windows as data.
The pack works offline with Python 3.11 or later and the installed `tzdata` time zone database.
It has no calendar account access and cannot book meetings.

## Try it

Run `python -m pip install .` from this directory in an active virtual environment.
Save this example as `example.py` and run `python example.py`.

```python
import asyncio

from nexus_pack_calendar import invoke

request = {
    "calendars": [
        [{"start": "2026-06-01T09:00Z", "end": "2026-06-01T11:00Z"}],
        [{"start": "2026-06-01T10:00Z", "end": "2026-06-01T12:00Z"}],
    ],
    "min_minutes": 30,
    "timezone": "Europe/London",
}
print(asyncio.run(invoke("find_overlaps", request)))
```

The calendars share one hour. The result gives each time in London with its UTC offset.

```json
{
  "timezone": "Europe/London",
  "windows": [
    {"start": "2026-06-01T11:00:00+01:00", "end": "2026-06-01T12:00:00+01:00", "duration_seconds": 3600}
  ]
}
```

With Nexus Packs installed in the same environment, review the package before running
`nexus-packs install native:calendar --trust`. Native code runs with the host process's permissions.
Grant access to `calendar.find_overlaps` separately.

## Input rules

- Supply one list of free windows per calendar. An empty list means that calendar has no
  free time. Supply 1 to 32 calendars, up to 128 windows each and up to 1,024 windows in total.
- Each window has exactly `start` and `end`. Use `YYYY-MM-DDTHH:MM` with optional whole
  seconds and a required offset such as `Z` or `-04:00`. The end must be after the start.
- The pack merges adjacent or overlapping windows within each calendar. Windows from
  different calendars that only touch have no shared time.
- Set `min_minutes` to a whole number from 1 to 525600. The default is 1. The pack returns
  each complete shared interval that meets the minimum, sorted from earliest to latest.
- `timezone` sets the output zone. Use an IANA name such as `Asia/Tokyo`. The default is
  `UTC`. The pack compares instants in UTC before applying local clock changes.
  For example, `2026-10-25T01:30+01:00` and `2026-10-25T01:30+00:00` in London are an
  hour apart even though both clocks show 01:30.

To run the tests from this directory, use `python -m pip install ".[test]"` and
`python -m pytest tests`.
