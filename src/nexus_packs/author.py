"""Generate a local source definition without executing or contacting the provider."""

from __future__ import annotations

from pathlib import Path

from .errors import NexusError
from .packs import definition


def scaffold(args) -> dict:
    if args.openapi:
        if not args.base_url_env or args.arg or args.token_env:
            raise NexusError("An OpenAPI source needs --base-url-env and accepts --api-key-env.")
        source = {"kind": "openapi", "spec": args.openapi, "base_url_env": args.base_url_env}
        if args.api_key_env:
            source["auth"] = {
                "env": args.api_key_env,
                "header": args.auth_header,
                "prefix": "Bearer " if args.bearer else "",
            }
        elif args.bearer or args.auth_header != "Authorization":
            raise NexusError("Specify --api-key-env for a credential header.")
    else:
        if (
            args.base_url_env
            or args.api_key_env
            or args.bearer
            or args.auth_header != "Authorization"
        ):
            raise NexusError("API options are only for OpenAPI sources.")
        if args.mcp_url:
            if args.arg:
                raise NexusError("HTTP servers do not accept local command arguments.")
            source = {"kind": "mcp", "transport": "streamable_http", "url": args.mcp_url}
            if args.token_env:
                source["bearer_token_env"] = args.token_env
        elif args.token_env:
            raise NexusError("Use --token-env with --mcp-url only.")
        elif args.mcp_command:
            source = {
                "kind": "mcp",
                "transport": "stdio",
                "command": args.mcp_command,
                "args": args.arg,
            }
        else:
            source = {"kind": "cli", "executable": args.cli, "args": args.arg}
    doc = {
        "format": 1,
        "version": "1.0.0",
        "name": args.name,
        "description": args.description,
        "source": source,
    }
    definition(doc, Path.cwd())
    return doc
