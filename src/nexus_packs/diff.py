"""Bounded, reviewable differences between saved and proposed tool contracts."""

from __future__ import annotations

from .packs import changes
from .validation import encode


def _fields(old, new, path=""):
    if old == new and type(old) is type(new):
        return
    if isinstance(old, dict) and isinstance(new, dict):
        for key in sorted(old.keys() | new.keys()):
            child = path + "/" + key.replace("~", "~0").replace("/", "~1")
            if key not in old:
                yield {"field": child[:512], "action": "added"}
            elif key not in new:
                yield {"field": child[:512], "action": "removed"}
            else:
                yield from _fields(old[key], new[key], child)
    else:
        result = {"field": path[:512], "action": "changed"}
        for label, value in (("before", old), ("after", new)):
            # No source arguments or credential values. Never expand a large schema here.
            if (
                isinstance(value, (int, float, bool))
                or path.endswith(("/type", "/method", "/required"))
            ) and len(encode(value)) <= 256:
                result[label] = value
        yield result


def details(old: dict, new: dict, *, limit=100) -> dict:
    delta = changes(old, new)
    by_name = [{tool["name"]: tool for tool in doc["tools"]} for doc in (old, new)]
    fields = []
    changed_source = sorted(
        k
        for k in old["source"].keys() | new["source"].keys()
        if old["source"].get(k) != new["source"].get(k)
    )
    for name in delta["changed"]:
        for field in _fields(by_name[0][name], by_name[1][name]):
            if len(fields) == limit:
                return {"source_fields": changed_source, "fields": fields, "truncated": True}
            fields.append({"operation": name, **field})
    return {"source_fields": changed_source, "fields": fields, "truncated": False}
