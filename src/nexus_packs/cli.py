"""The administrative CLI is local only. MCP clients never receive package management."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

from . import __version__
from .admin import apply_lock, doctor, export_bundle, install, update
from .clients import CLIENTS, render
from .errors import NexusError
from .gateway import Gateway
from .packs import library, providers, read_file
from .registry import Registry
from .validation import EFFECTS, REQUEST_LIMIT, decode, encode, slug


def _profile(parser):
    parser.add_argument(
        "--profile", default="local", help="Use this local profile (default: local)"
    )


def _trust(parser):
    parser.add_argument(
        "--trust",
        action="store_true",
        help="I trust this source to run discovery code or contact the configured endpoint",
    )


def _surface(parser):
    parser.add_argument(
        "--surface",
        choices=["compact", "direct"],
        default="compact",
        help="Use four discovery tools or expose each authorised tool directly",
    )


def parser():
    p = argparse.ArgumentParser(
        prog="nexus-packs",
        description="A portable MCP gateway. Start with init, then try call demo.stats.",
    )
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    p.add_argument(
        "--home",
        type=Path,
        default=Path(os.getenv("NEXUS_PACKS_HOME", "~/.nexus-packs")),
        help="Isolated installation directory. Put this option before the command.",
    )
    commands = p.add_subparsers(dest="action", required=True, metavar="COMMAND")

    def action(name, help_text):
        return commands.add_parser(name, help=help_text, description=help_text)

    new = action("new", "Print a starter source manifest. No commands or network calls are made.")
    new.add_argument("name")
    kind = new.add_mutually_exclusive_group(required=True)
    kind.add_argument("--openapi", metavar="SPEC")
    kind.add_argument("--mcp-url", metavar="URL")
    kind.add_argument("--mcp-command", metavar="PROGRAM")
    kind.add_argument("--cli", metavar="PROGRAM")
    new.add_argument("--description", default="Local integration")
    new.add_argument(
        "--arg", action="append", default=[], help="One fixed program argument. Repeat as needed."
    )
    new.add_argument("--base-url-env")
    new.add_argument("--api-key-env")
    new.add_argument("--auth-header", default="Authorization")
    new.add_argument("--bearer", action="store_true")
    new.add_argument("--token-env", help="MCP HTTP credential variable")
    init = action("init", "Create a private registry and local profile with offline examples")
    init.add_argument("--empty", action="store_true", help="Start with zero tools")
    _profile(action("doctor", "Check local configuration without contacting providers"))
    action("catalog", "Inspect built-in package sources without installing them").add_argument(
        "name", nargs="?"
    )
    action("providers", "List native entry points in this Python environment")
    action("packages", "List active package revisions")
    install = action(
        "install", "Install built-in names, native:NAME providers or JSON source manifests"
    )
    install.add_argument("source", nargs="+")
    _trust(install)
    upd = action("update", "Compare upstream definitions. Only --apply changes the registry.")
    upd.add_argument("pack", nargs="?")
    upd.add_argument("--all", action="store_true")
    upd.add_argument(
        "--apply", action="store_true", help="Atomically activate the proposed changes"
    )
    upd.add_argument("--manifest", help="Use a replacement source manifest for this package")
    upd.add_argument("--expect", help="Require the candidate digest printed in a prior preview")
    _trust(upd)
    action("history", "Show retained revisions, including inactive ones").add_argument("pack")
    rollback = action(
        "rollback", "Restore a retained metadata revision. Does not reinstall software."
    )
    rollback.add_argument("pack")
    rollback.add_argument("--revision", required=True, type=int)
    action(
        "remove", "Deactivate a package, clear its grants and keep rollback history"
    ).add_argument("pack")
    profile = action("profile", "Create a separate access profile or list profiles")
    children = profile.add_subparsers(dest="operation", required=True)
    children.add_parser("create").add_argument("name")
    children.add_parser("list")
    listing = action("list", "List visible tools, or use --all for administrator inventory")
    _profile(listing)
    listing.add_argument("--all", action="store_true")
    listing.add_argument("--pack")
    inspect = action("inspect", "Review an operation, its input contract and implementation target")
    inspect.add_argument("name")
    inspect.add_argument("--revision", type=int)
    diff = action("diff", "Compare a prior package revision with the active revision")
    diff.add_argument("pack")
    diff.add_argument("--revision", type=int, required=True)
    review = action("review", "Declare an operation's effect after inspecting the current contract")
    review.add_argument("name")
    review.add_argument("--effect", required=True, choices=EFFECTS)
    review.add_argument("--expect", help="Pin the fingerprint from inspect")
    custom = action("customize", "Set a local description retained across updates")
    custom.add_argument("name")
    custom.add_argument("--description", required=True)
    for key in ("grant", "revoke"):
        grants = action(key, f"{key.title()} specific operations for a profile")
        grants.add_argument("profile")
        grants.add_argument("names", nargs="+")
        if key == "grant":
            grants.add_argument(
                "--composable",
                action="store_true",
                help="Allow these reviewed independent reads in batches and recipes",
            )
    search = action("search", "Search a profile's tool catalogue")
    search.add_argument("query", nargs="?", default="")
    search.add_argument("--pack")
    search.add_argument("--effect", choices=EFFECTS)
    search.add_argument("--limit", type=int, default=8)
    search.add_argument("--offset", type=int, default=0)
    _profile(search)
    for key, label in (("call", "Call one tool"), ("batch", "Call up to eight composable reads")):
        call = action(key, label)
        if key == "call":
            call.add_argument("name")
        call.add_argument(
            "--args",
            default="{}" if key == "call" else "-",
            help="JSON arguments or '-' to read from stdin",
        )
        call.add_argument("--trace", default="", help="Opaque work ID for opt-in sequence learning")
        _profile(call)
    from .improve import worker

    worker.arguments(
        action("worker", "Send recurring gaps to a local, operator-approved coding worker")
    )
    improve = action("improve", "Configure and inspect local, opt-in recipe learning")
    modes = improve.add_subparsers(dest="operation", required=True)
    for mode in ("configure", "report", "record", "track", "propose", "share", "promote", "retire"):
        child = modes.add_parser(mode)
        child.add_argument("profile")
        if mode == "track":
            child.add_argument("--kind", choices=["command", "script", "task"], default="command")
            child.add_argument("--label")
            child.add_argument(
                "--revision", default="1", help="Non-sensitive input contract version"
            )
            child.epilog = "Append -- PROGRAM [ARG ...] to run an explicit local command."
        if mode == "configure":
            child.add_argument("--mode", choices=("off", "suggest", "auto"), required=True)
            child.add_argument("--threshold", type=int, default=3)
        if mode == "propose":
            origins = child.add_mutually_exclusive_group(required=True)
            origins.add_argument("--steps", nargs="+")
            origins.add_argument("--file", type=Path)
        if mode in ("share", "promote", "retire"):
            child.add_argument("name")
    exporting = action("export", "Export configuration and grants without the outcomes database")
    exporting.add_argument(
        "--bundle",
        type=Path,
        help="Create a new directory with the lock and local API specifications",
    )
    restore = action("apply", "Recreate a lock in a fresh home created with init --empty")
    restore.add_argument("file", type=Path)
    _trust(restore)
    restore.add_argument(
        "--accept-grants",
        action="store_true",
        help="Restore reviewed effects, grants and learning settings after digest checks",
    )
    connect = action("connect", "Print client configuration without editing client files")
    connect.add_argument("client", choices=CLIENTS)
    connect.add_argument("--name", default="nexus-packs")
    _profile(connect)
    _surface(connect)
    server = action("serve", "Start the local stdio or authenticated Streamable HTTP MCP gateway")
    _profile(server)
    _surface(server)
    server.add_argument(
        "--client-id", default="mcp", help="A non-sensitive label for sequence grouping"
    )
    server.add_argument("--transport", default="stdio", choices=("stdio", "http"))
    server.add_argument("--host", default="127.0.0.1")
    server.add_argument("--port", type=int, default=8080)
    server.add_argument(
        "--credential",
        action="append",
        default=[],
        metavar="PROFILE=ENV_NAME",
        help="HTTP profile binding, repeat once for each profile",
    )
    server.add_argument(
        "--allowed-host",
        action="append",
        default=[],
        metavar="HOST",
        help="Exact incoming Host value when behind a private proxy",
    )
    return p


def _input(raw: str):
    return decode(sys.stdin.buffer.read(REQUEST_LIMIT + 1) if raw == "-" else raw, REQUEST_LIMIT)


def _learning(gateway: Gateway, args):
    action, profile = args.operation, args.profile
    if action == "configure":
        gateway.store.configure(profile, args.mode, args.threshold)
        return {"profile": profile, "mode": args.mode, "threshold": args.threshold}
    view = gateway.store.view(profile)
    if view.mode == "off" and action in ("record", "promote", "propose", "share"):
        raise NexusError("Opt in with improve configure first.")
    tools, allowed = gateway._maps(view)
    learn = gateway.learner
    if action == "track":
        from .tracking import track

        return track(gateway, args.kind, args.label, args.program, args.revision)
    if action == "share":
        plan = gateway.detail(args.name)
        if not args.name.startswith("recipes.") or not plan.get("steps"):
            raise NexusError("Select an active recipe.")
        ops = gateway.store.view(None).operations
        return {
            "format": 1,
            "kind": "read_sequence",
            "steps": [{"name": name, "contract": ops[name].fingerprint} for name in plan["steps"]],
        }
    if action == "propose":
        steps = args.steps
        if args.file:
            data = read_file(args.file)
            if (
                set(data) != {"format", "kind", "steps"}
                or type(data["format"]) is not int
                or data["format"] != 1
                or data["kind"] != "read_sequence"
                or not isinstance(data["steps"], list)
                or not 2 <= len(data["steps"]) <= 8
            ):
                raise NexusError("Invalid portable recipe.")
            steps = []
            ops = gateway.store.view(None).operations
            for item in data["steps"]:
                if (
                    not isinstance(item, dict)
                    or set(item) != {"name", "contract"}
                    or not isinstance(item["name"], str)
                    or item["name"] not in allowed
                    or ops[item["name"]].fingerprint != item["contract"]
                ):
                    raise NexusError("A required contract or permission does not match.")
                steps.append(item["name"])
        return learn.propose(profile, steps, allowed)
    if action == "report":
        learn.recipes(profile, allowed)
        report = learn.report(profile, all_tools=tools, enabled=view.mode != "off")
        if view.worker:
            from .improve import handoff

            handoff.annotate(report, learn, profile, view)
        return report
    if action == "record":
        learn.external(
            profile,
            _input("-"),
            allowed,
            threshold=view.threshold,
            all_tools=tools,
            worker=view.worker,
        )
    elif action == "promote":
        learn.promote(profile, args.name, allowed)
    else:
        learn.retire(profile, args.name)
    return {"ok": True}


async def run(args):
    store = Registry(args.home)
    key = args.action
    if key == "worker":
        from .improve import worker

        return worker.command(store, args)
    if key == "new":
        from .author import scaffold

        return scaffold(args)
    if key == "init":
        store.initialize(args.empty)
        return {
            "initialized": True,
            "profile": "local",
            "next": "install" if args.empty else "call demo.stats",
        }
    if key == "catalog":
        return library(args.name)
    if key == "providers":
        return providers()
    if key == "doctor":
        return doctor(store, args.profile)
    if key == "packages":
        return store.packages()
    if key == "install":
        return await install(store, args.source, trust=args.trust)
    if key == "update":
        if bool(args.pack) == args.all:
            raise NexusError("Specify one package or --all.")
        names = [p["name"] for p in store.packages()] if args.all else [slug(args.pack)]
        return await update(
            store,
            names,
            replacement=args.manifest,
            trust=args.trust,
            apply=args.apply,
            expected=args.expect,
        )
    if key == "rollback":
        return store.rollback(args.pack, args.revision)
    if key == "history":
        return store.history(args.pack)
    if key == "remove":
        return store.remove(args.pack)
    if key == "profile":
        if args.operation == "create":
            store.create_profile(args.name)
        return store.profiles()
    if key == "export":
        return export_bundle(store, args.bundle) if args.bundle else store.export()
    if key == "apply":
        return await apply_lock(
            store, args.file, trust=args.trust, accept_grants=args.accept_grants
        )
    if key == "diff":
        from .diff import details
        from .packs import changes

        earlier = store.release(args.pack, args.revision)
        active, current = store.current(args.pack)
        return {
            "revision": active,
            "previous_revision": args.revision,
            "details": details(earlier, current),
            **changes(earlier, current),
        }
    if key == "inspect":
        if args.revision is not None:
            from .validation import parts

            package, short = parts(args.name)
            doc = store.release(package, args.revision)
            for tool in doc["tools"]:
                if tool["name"] == short:
                    return {
                        **tool,
                        "name": args.name,
                        "version": doc["version"],
                        "historical": True,
                    }
            raise NexusError("Unknown operation in this package revision.")
        op = store.view(None).operations.get(args.name)
        if not op:
            raise NexusError("Unknown operation.")
        return {
            **op.public(),
            "target": op.tool["target"],
            "version": op.manifest["version"],
            "provider_description": op.tool["description"],
        }
    if key == "review":
        store.review(args.name, args.effect, args.expect)
        return {"reviewed": args.name, "effect": args.effect}
    if key == "customize":
        store.customize(args.name, args.description)
        return {"customized": args.name}
    if key == "grant":
        store.grant(args.profile, args.names, args.composable)
        return {"granted": args.names, "profile": args.profile, "composable": args.composable}
    if key == "revoke":
        store.revoke(args.profile, args.names)
        return {"revoked": args.names, "profile": args.profile}
    if key == "connect":
        store.view(args.profile)
        executable = Path(sys.argv[0]).absolute()
        if (
            os.name == "nt"
            and executable.name == "nexus-packs"
            and executable.with_suffix(".exe").is_file()
        ):
            executable = executable.with_suffix(".exe")
        return render(
            args.client,
            home=store.home,
            profile=args.profile,
            name=args.name,
            surface=args.surface,
            executable=str(executable)
            if executable.name in ("nexus-packs", "nexus-packs.exe")
            else "nexus-packs",
        )
    if key == "serve":
        from .server import serve

        return await serve(
            store,
            profile=args.profile,
            surface=args.surface,
            host=args.host,
            port=args.port,
            transport=args.transport,
            credentials=args.credential,
            allowed_hosts=args.allowed_host,
            client_id=args.client_id,
        )
    gateway = Gateway(store, args.profile)
    try:
        if key == "improve":
            return _learning(gateway, args)
        if key == "search":
            return gateway.search(
                args.query, pack=args.pack, effect=args.effect, offset=args.offset, limit=args.limit
            )
        if key == "list":
            tools = (
                {name: op.public() for name, op in store.view(None).operations.items()}
                if args.all
                else gateway.catalog()
            )
            return [
                {"name": name, "effect": row["effect"], "description": row["description"][:180]}
                for name, row in sorted(tools.items())
                if not args.pack or name.partition(".")[0] == args.pack
            ]
        if key == "call":
            return {"result": await gateway.invoke(args.name, _input(args.args), trace=args.trace)}
        if key == "batch":
            return await gateway.batch(_input(args.args), trace=args.trace)
        raise NexusError("Unknown command.")
    finally:
        gateway.close()


def main(argv=None):
    # Windows redirects can use a legacy code page. Keep JSON and configuration
    # fragments valid UTF-8 even after a provider has already completed its work.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure") and not stream.isatty():
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    values = list(sys.argv[1:] if argv is None else argv)
    program = []
    if "--" in values:
        separator = values.index("--")
        if "improve" in values[:separator] and "track" in values[:separator]:
            program = values[separator + 1 :]
            values = values[:separator]
    args = parser().parse_args(values)
    args.program = program
    try:
        result = asyncio.run(run(args))
        if args.action == "improve" and args.operation == "track":
            return result
        if result is not None:
            if args.action == "connect":
                print(result)
            elif args.action == "export":
                print(json.dumps(result, indent=2, ensure_ascii=True))
            else:
                print(encode(result))
        if (
            args.action == "worker"
            and args.operation == "run"
            and args.once
            and any(j["state"] == "failed" for j in result["jobs"])
        ):
            return 1
        if args.action == "doctor" and not result["ok"]:
            return 1
        return 0
    except KeyboardInterrupt:
        return 130
    except NexusError as error:
        print(encode({"error": str(error)}), file=sys.stderr)
    except Exception:  # noqa: BLE001 - Only explicit safe errors are suitable for terminal output.
        print(
            encode(
                {
                    "error": "Unexpected failure. Check configuration, permissions and provider availability."
                }
            ),
            file=sys.stderr,
        )
    return 1
