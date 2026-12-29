"""Exercise a local Docker image without an externally reachable port or credentials."""

import argparse
import os
import secrets
import subprocess
import sys

CHECK = """
import asyncio, os, time, httpx
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
assert os.getuid() != 0
url = 'http://127.0.0.1:8080/mcp'
for _ in range(100):
    try:
        status = httpx.post(url, json={}, timeout=2).status_code
        assert status == 401, status
        break
    except httpx.TransportError:
        time.sleep(.1)
else:
    raise RuntimeError('No HTTP response')
async def smoke():
    headers = {'Authorization': 'Bearer ' + os.environ['NEXUS_PACKS_TOKEN']}
    async with Client(StreamableHttpTransport(url, headers=headers), timeout=10) as client:
        tools = {item.name for item in await client.list_tools()}
        assert tools == {'search_tools','get_tool','invoke_tool','batch_read'}
        reply = await client.call_tool('invoke_tool', {'name':'demo.stats', 'arguments':{'text':'blue sky'}})
        assert reply.structured_content['result']['words'] == 2
asyncio.run(smoke())
print('Passed non-root startup, anonymous denial and authenticated MCP call')
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image")
    args = parser.parse_args()
    env = {**os.environ, "NEXUS_PACKS_TOKEN": secrets.token_urlsafe(32)}
    identity = subprocess.check_output(
        [
            "docker",
            "run",
            "--rm",
            "--detach",
            "--pull=never",
            "--read-only",
            "--network=none",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--tmpfs",
            "/tmp",
            "--tmpfs",
            "/data:uid=10001,gid=10001,mode=0700",
            "-e",
            "NEXUS_PACKS_TOKEN",
            args.image,
        ],
        env=env,
        text=True,
        timeout=30,
    ).strip()
    try:
        subprocess.run(
            ["docker", "exec", "-i", identity, "python", "-I", "-"],
            input=CHECK,
            text=True,
            timeout=40,
            check=True,
        )
    finally:
        subprocess.run(
            ["docker", "stop", "--time=5", identity],
            stdout=subprocess.DEVNULL,
            timeout=20,
            check=False,
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
