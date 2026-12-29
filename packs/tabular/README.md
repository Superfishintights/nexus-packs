# Tabular

Select columns or count groups in a small table. Pass CSV text or a list of flat JSON records.
The pack works in memory on Python 3.11 or later. It has no runtime dependencies and opens no
files or network connections.

## Try it

Run `python -m pip install .` from this directory in an active virtual environment.
Save the following example as `example.py` and run `python example.py`.

```python
import asyncio

from nexus_pack_tabular import invoke


async def main():
    data = "team,state,id\nA,open,1\nA,closed,2\nB,open,3"
    selected = await invoke("project", {"data": data, "columns": ["team", "state"]})
    result = await invoke("group_counts", {"data": selected["rows"], "by": ["team"]})
    print(result)


asyncio.run(main())
```

The result contains the total number of input rows and one count per distinct team.

```json
{"groups": [{"key": {"team": "A"}, "count": 2}, {"key": {"team": "B"}, "count": 1}], "row_count": 3}
```

With Nexus Packs installed in the same environment, review the package before running
`nexus-packs install native:tabular --trust`. Native code runs with the host process's permissions.
Grant access to `tabular.project` and `tabular.group_counts` separately.

## Input rules

- Use comma-separated CSV with a header. Quote fields that contain commas or newlines.
  CSV values stay as strings. A leading UTF-8 byte order mark is optional.
- For JSON, supply an array of objects with the same keys. Cells can contain text, finite
  numbers, booleans or null. An empty array gives an empty result.
- Supply one or more exact, unique column names in `columns` or `by`. Names are case-sensitive,
  must contain a non-space character and can be up to 128 characters long.
- Groups appear in the order of their first row. The number `1` and `1.0` share a group.
  The string `"1"` and the boolean `true` each have their own group.
- The table can contain up to 1,000 rows and 64 columns. The data limit is 128 KiB of UTF-8
  CSV or compact JSON. The compact JSON result limit is 512 KiB. The pack rejects oversized
  tables and results in full.
- The pack treats formulas and expressions as text. Consider how other applications will
  handle those strings before you export them to a spreadsheet.

To run the tests from this directory, use `python -m pip install ".[test]"` and
`python -m pytest tests`.
