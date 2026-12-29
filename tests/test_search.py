"""A profile's permitted snapshot is the only input to the ranker."""

from nexus_packs.search import SearchIndex


def operation(description, effect="read", parameters=()):
    return {
        "effect": effect,
        "description": description,
        "input_schema": {"properties": {key: {} for key in parameters}},
    }


def test_identifiers_keywords_and_effects():
    index = SearchIndex(
        {
            "control.getSourceStatus": operation("Inspect the pending branch changes."),
            "control.changeHTTPServer": operation("Switch to a new address.", "write"),
            "check.read_roles": operation("List staff accounts.", parameters=["projectNumber"]),
            "check.system": operation("Read the current configuration."),
            "check.what": operation("Explain the result."),
        }
    )
    for query, expected in [
        ("source status", "control.getSourceStatus"),
        ("GetSourceStatus", "control.getSourceStatus"),
        ("getsourcestatus", "control.getSourceStatus"),
        ("control.changeHTTPServer", "control.changeHTTPServer"),
        ("HTTP server", "control.changeHTTPServer"),
        ("project number", "check.read_roles"),
        ("Which accounts are there?", "check.read_roles"),
        ("check.what", "check.what"),
    ]:
        assert index.search(query)["tools"][0]["name"] == expected
    assert not index.search("source", pack="check")["tools"]
    assert not index.search("http", effect="read")["tools"]
    assert index.search("!.*")["total"] == 0
    assert index.search("", pack="control")["total"] == 2


def test_numeric_word_boundaries_and_stable_pages():
    catalog = {f"lab.meter_{i}": operation(f"Read meter {i}") for i in range(125)}
    index = SearchIndex(catalog)
    assert index.search("meter 1")["total"] == 1
    assert index.search("meter 10")["tools"][0]["name"] == "lab.meter_10"
    assert index.search("meter")["total"] == 125
    assert index.search("lab")["total"] == 125
    names = []
    position = 0
    while position is not None:
        page = index.search("meter", offset=position, limit=17)
        assert page["total"] == len(catalog)
        names.extend(row["name"] for row in page["tools"])
        position = page["next_offset"]
    assert sorted(catalog) == names


def test_ranking_is_deterministic_and_never_runs_tools():
    catalog = {
        "pack.createPlan": operation("Create a new work plan.", "write"),
        "pack.work": operation("Create a plan. " * 100),
        "pack.listPlans": operation("List saved work plans."),
        "pack.other": operation("Québec."),
    }
    index = SearchIndex(catalog)
    assert index.search("create a plan")["tools"][0]["name"] == "pack.createPlan"
    assert index.search("Québec")["tools"][0]["name"] == "pack.other"
    assert index.search("plans", effect="read")["tools"][0]["name"] == "pack.listPlans"
    assert index.search("pack.work")["tools"][0]["name"] == "pack.work"
    assert index.search("pack.createPlan", effect="read")["total"] <= 3
    assert all(
        t["name"] != "pack.createPlan"
        for t in index.search("pack.createPlan", effect="read")["tools"]
    )
    assert not SearchIndex({}).search("anything")["tools"]
