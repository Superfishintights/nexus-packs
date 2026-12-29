import asyncio
import json
from importlib.metadata import entry_points

import nexus_pack_tabular as pack
import pytest


def call(name, **arguments):
    return asyncio.run(pack.invoke(name, arguments))


def test_entry_point_and_manifest():
    (provider,) = entry_points(group="nexus_packs.providers", name="tabular")
    assert provider.load() is pack
    manifest = pack.describe()
    assert json.loads(json.dumps(manifest)) == manifest
    assert manifest["source"] == {"kind": "native", "provider": "tabular"}
    assert manifest["version"] == provider.dist.version == "1.0.0"
    assert {t["name"] for t in manifest["tools"]} == {"project", "group_counts"}
    for tool in manifest["tools"]:
        assert tool["effect"] == "read"
        assert tool["target"] == {"name": tool["name"]}
    manifest["tools"].clear()
    assert len(pack.describe()["tools"]) == 2


def test_csv_bom_crlf_and_multiline_quotes():
    data = '\ufeffid,state,note\r\n001,open,"first, line\r\n""quoted"""\r\n002,closed,\r\n'
    result = call("project", data=data, columns=["note", "id"])
    assert result == {
        "rows": [{"note": 'first, line\r\n"quoted"', "id": "001"}, {"note": "", "id": "002"}],
        "row_count": 2,
    }
    assert list(result["rows"][0]) == ["note", "id"]


def test_group_records_preserves_json_types_and_first_seen_order():
    values = [True, None, 1, False, "1", 1.0, True, 0]
    data = [{"item": value, "unused": "discard"} for value in values]
    result = call("group_counts", data=data, by=["item"])
    assert result["row_count"] == len(values)
    assert json.dumps(result["groups"]) == json.dumps(
        [
            {"key": {"item": value}, "count": count}
            for value, count in [(True, 2), (None, 1), (1, 2), (False, 1), ("1", 1), (0, 1)]
        ]
    )


def test_group_multiple_columns_after_projection():
    data = "team,state,id\nA,open,1\nA,closed,2\nA,open,3\nB,open,4"
    projected = call("project", data=data, columns=["state", "team"])
    result = call("group_counts", data=projected["rows"], by=["team", "state"])
    assert result == {
        "row_count": 4,
        "groups": [
            {"key": {"team": "A", "state": "open"}, "count": 2},
            {"key": {"team": "A", "state": "closed"}, "count": 1},
            {"key": {"team": "B", "state": "open"}, "count": 1},
        ],
    }


def test_empty_tables_and_input_immutability():
    assert call("project", data=[], columns=["a"]) == {"row_count": 0, "rows": []}
    assert call("group_counts", data="a,b\n", by=["b"]) == {"row_count": 0, "groups": []}
    data = [{"a": "=1+2", "b": 3}, {"b": 4, "a": "data"}]
    result = call("project", data=data, columns=["a"])
    assert result["rows"][0] == {"a": "=1+2"}
    result["rows"][0]["a"] = "changed"
    assert data[0] == {"a": "=1+2", "b": 3}


@pytest.mark.parametrize(
    "data",
    [
        "",
        " ",
        "a,a\n1,2",
        "a,\n1,2",
        "a,b\n1",
        "a,b\n1,2,3",
        'a\n"unterminated',
        "a\n\n",
        "b\n",
        None,
        {"a": 1},
        [["a"]],
        [{}],
        [{"": 1}],
        [{1: "a"}],
        [{"a": 1}, {"b": 2}],
        [{"a": {"v": 1}}],
        [{"a": []}],
        [{"a": float("nan")}],
        [{"a": float("inf")}],
        [{"a": "\ud800"}],
        [{"a": "é" * (96 * 1024)}],
        "a\n" + ("a\n" * 1001),
        [{"a": 1}] * 1001,
        ("x" * (128 * 1024 + 1)),
        [{str(i): i for i in range(65)}],
    ],
)
def test_rejects_invalid_and_oversized_data(data):
    with pytest.raises(ValueError):
        call("project", columns=["a"], data=data)


@pytest.mark.parametrize(
    "columns", [None, False, "a", [], ["a", "a"], [" "], [1], ["a" * 129], ["b"]]
)
def test_rejects_invalid_selection(columns):
    with pytest.raises(ValueError):
        call("project", data=[{"a": 1}], columns=columns)


def test_invalid_operation_and_arguments():
    for name, args in (
        ("delete", {}),
        ("project", None),
        ("project", {"data": "x", "columns": ["x"], "extra": 5}),
        ("group_counts", {"data": "x", "columns": ["x"]}),
    ):
        with pytest.raises(ValueError):
            asyncio.run(pack.invoke(name, args))


def test_repeated_header_output_and_exact_row_limit():
    columns = [str(i) + ("x" * 120) for i in range(5)]
    data = ",".join(columns) + "\n" + "1,2,3,4,5\n" * 1000
    assert call("group_counts", data=data, by=columns)["groups"][0]["count"] == 1000
    with pytest.raises(ValueError, match="Result exceeds"):
        call("project", data=data, columns=columns)


def test_csv_byte_limit_with_one_large_field():
    data = "a\n" + "é" * (64 * 1024 - 1)
    assert len(data.encode("utf-8")) == 128 * 1024
    assert call("project", data=data, columns=["a"])["rows"][0]["a"] == data[2:]
    with pytest.raises(ValueError, match="exceeds"):
        call("project", data=data + "x", columns=["a"])
