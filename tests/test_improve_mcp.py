"""Independent MCP client sessions can teach one shared profile a reusable read."""

from nexus_packs.registry import Registry
from nexus_packs.server import create_server


async def test_real_clients_can_share_evidence_and_reuse_the_result(tmp_path):
    from fastmcp import Client

    store = Registry(tmp_path)
    store.initialize()
    store.configure("local", "auto", 3)
    for index in range(3):
        server, session = create_server(store, client_id=f"editor-{index}")
        try:
            async with Client(server) as client:
                for name in ("demo.stats", "demo.upper"):
                    await client.call_tool(
                        "invoke_tool", {"name": name, "arguments": {"text": "blue sky"}}
                    )
                search = await client.call_tool("search_tools", {"pack": "recipes"})
                if index < 2:
                    assert not search.data["tools"]
                    continue
                [recipe] = search.data["tools"]
                args = {"step_1": {"text": "hello you"}, "step_2": {"text": "reusable"}}
                reply = await client.call_tool(
                    "invoke_tool", {"name": recipe["name"], "arguments": args}
                )
                result = reply.data["result"]
                assert result["complete"]
                first, second = result["results"]
                assert first["result"]["words"] == 2
                assert second["result"]["text"] == "REUSABLE"
        finally:
            session.close()
