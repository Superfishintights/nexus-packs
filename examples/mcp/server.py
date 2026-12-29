"""A small MCP server for the stdio and loopback HTTP examples."""

import argparse

from mcp.server import MCPServer

server = MCPServer("Text counter")


@server.tool()
def count_words(text: str) -> dict[str, int]:
    """Count words separated by whitespace."""
    return {"words": len(text.split())}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--http", action="store_true", help="Listen on loopback port 18765")
    if parser.parse_args().http:
        server.run(transport="streamable-http", host="127.0.0.1", port=18765)
    else:
        server.run(transport="stdio")
