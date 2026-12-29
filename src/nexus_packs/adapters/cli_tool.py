"""Map selected commands of a trusted local program to closed, typed tools."""

from __future__ import annotations

import asyncio
import hashlib
import ntpath
import os
import re
import shutil
import signal
import tempfile
from contextlib import suppress
from pathlib import Path

from nexus_packs.errors import NexusError
from nexus_packs.validation import RESPONSE_LIMIT, decode, digest, validate_value

_WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,62}")
_FLAG = re.compile(r"--[A-Za-z][A-Za-z0-9_-]{0,62}")
_ENV = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,126}")
_PRIVATE = re.compile(
    r"(?:^|[-_.])(?:pass(?:word|wd|phrase)?|secret|token|auth(?:orization)?|"
    r"credentials?|(?:api|private|access)[-_]?key|cookie|bearer)(?:$|[-_.=])",
    re.IGNORECASE,
)
_VALUE = r"^[^@\s\x00-\x1f\x7f-][^\x00-\x1f\x7f]*$"
_MAX_COMMANDS = 64


def _check(condition, message="Invalid CLI source or command specification"):
    if not condition:
        raise NexusError(message)


def _object(value, allowed):
    _check(isinstance(value, dict) and value.keys() <= allowed)


def _text(value, length=4096):
    return isinstance(value, str) and 0 < len(value) <= length and value.isprintable()


def _flag(value):
    return (
        isinstance(value, str)
        and _FLAG.fullmatch(value)
        and value not in {"--help", "--version"}
        and not _PRIVATE.search(value)
    )


def _path(words):
    _check(isinstance(words, list) and len(words) <= 4)
    _check(all(isinstance(w, str) and _WORD.fullmatch(w) for w in words))
    _check(len(".".join(words)) <= 79)
    return " ".join(words)


def _args(value, *, empty=False):
    _check(isinstance(value, list) and (empty or value) and len(value) <= 32)
    for arg in value:
        _check(_text(arg))
        _check(
            not _PRIVATE.search(arg.partition("=")[0]) and "://" not in arg,
            "Use CLI environment references for credentials, never arguments",
        )
    return list(value)


def normalize(source: dict) -> dict:
    """Validate a JSON source without resolving names, files or environment values."""
    _object(
        source,
        {"kind", "executable", "args", "version_args", "spec_args", "env", "timeout", "include"},
    )
    exe = source.get("executable")
    _check(
        source.get("kind") == "cli"
        and _text(exe)
        and (os.path.isabs(exe) or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.+-]*", exe)),
        "Use an absolute path or a bare executable name",
    )
    timeout = source.get("timeout", 10)
    _check(type(timeout) in (int, float) and 0.1 <= timeout <= 60)
    env = source.get("env", {})
    _check(isinstance(env, dict) and len(env) <= 32)
    for child, host in env.items():
        _check(all(isinstance(s, str) and _ENV.fullmatch(s) for s in (child, host)))
        _check(
            child.upper()
            not in {
                "PATH",
                "HOME",
                "TMPDIR",
                "LANG",
                "NO_COLOR",
                "SYSTEMROOT",
                "WINDIR",
                "TEMP",
                "TMP",
                "USERPROFILE",
            }
            and not child.upper().startswith(("LD_", "DYLD_", "PYTHON"))
        )
    result = {
        "kind": "cli",
        "executable": exe,
        "args": _args(source.get("args", []), empty=True),
        "version_args": _args(source.get("version_args", ["--version"])),
        "timeout": timeout,
        "env": dict(env),
    }
    if "spec_args" in source:
        result["spec_args"] = _args(source["spec_args"])
    if "include" in source:
        selected = source["include"]
        _check(isinstance(selected, dict) and 0 < len(selected) <= _MAX_COMMANDS)
        result["include"] = {}
        for name, keys in selected.items():
            _check(isinstance(name, str) and _path(name.split() if name else []) == name)
            _check(isinstance(keys, list) and len(keys) <= 128)
            for key in keys:
                _check(
                    _flag(key)
                    or (isinstance(key, str) and _WORD.fullmatch(key) and not _PRIVATE.search(key))
                )
            _check(len(set(keys)) == len(keys))
            result["include"][name] = sorted(keys)
    return result


def _identity(source):
    # A relative PATH entry could select a program from an untrusted working directory.
    paths = [p for p in os.get_exec_path() if os.path.isabs(p)]
    name = source["executable"]
    if os.name == "nt" and not os.path.isabs(name):
        # Windows which() can search the current directory even with an explicit PATH.
        filename = name if name.lower().endswith(".exe") else name + ".exe"
        candidates = (os.path.join(directory, filename) for directory in paths)
        exe = next((candidate for candidate in candidates if os.path.isfile(candidate)), None)
    else:
        exe = shutil.which(name, path=os.pathsep.join(paths))
    _check(exe and os.path.isabs(exe), "CLI executable unavailable")
    _check(not exe.lower().endswith((".cmd", ".bat")), "Batch scripts are unsupported")
    try:
        _check(Path(exe).is_file(), "CLI executable must be a regular file")
        with open(exe, "rb") as binary:
            sha = hashlib.file_digest(binary, "sha256").hexdigest()
    except OSError:
        raise NexusError("Cannot inspect CLI executable") from None
    return {"executable": exe, "sha256": sha, "source_sha256": digest(source)}


def _windows_env(directory):
    # Windows needs SystemRoot for loading side-by-side assemblies.
    root = os.environ.get("SYSTEMROOT")
    _check(root and ntpath.isabs(root), "Windows system directory unavailable")
    return {
        "SYSTEMROOT": root,
        "WINDIR": root,
        "PATH": ntpath.pathsep.join((ntpath.join(root, "System32"), root)),
        "USERPROFILE": directory,
        "TEMP": directory,
        "TMP": directory,
    }


async def _run(source, exe, suffix, *, action=False):
    refs = {}
    if action:
        for child, host in source["env"].items():
            _check(os.environ.get(host), "Required CLI environment variable unavailable")
            refs[child] = os.environ[host]
    with tempfile.TemporaryDirectory(prefix="nexus-cli-") as directory:
        env = {
            "HOME": directory,
            "TMPDIR": directory,
            "PATH": os.defpath,
            "LANG": "C.UTF-8",
            "NO_COLOR": "1",
            **refs,
        }
        if os.name == "nt":
            env.update(_windows_env(directory))
        try:
            proc = await asyncio.create_subprocess_exec(
                exe,
                *source["args"],
                *suffix,
                cwd=directory,
                env=env,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=os.name == "posix",
            )
        except (OSError, ValueError):
            raise NexusError("Cannot start CLI executable") from None

        remaining = RESPONSE_LIMIT

        async def drain(stream):
            nonlocal remaining
            chunks = bytearray()
            while block := await stream.read(16384):
                remaining -= len(block)
                _check(remaining >= 0, "CLI output exceeds limit")
                chunks.extend(block)
            return chunks

        readers = [asyncio.create_task(drain(stream)) for stream in (proc.stdout, proc.stderr)]
        try:
            async with asyncio.timeout(source["timeout"]):
                stdout, _, status = await asyncio.gather(*readers, proc.wait())
        except BaseException as exc:
            with suppress(ProcessLookupError):
                if os.name == "posix":
                    os.killpg(proc.pid, signal.SIGKILL)
                else:
                    proc.kill()
            for task in readers:
                task.cancel()
            await asyncio.gather(*readers, return_exceptions=True)

            async def discard(stream):
                while await stream.read(16384):
                    pass

            with suppress(TimeoutError):
                async with asyncio.timeout(1):
                    await asyncio.gather(discard(proc.stdout), discard(proc.stderr), proc.wait())
            if isinstance(exc, TimeoutError):
                raise NexusError("CLI timed out") from None
            raise
    _check(status == 0, f"CLI exited with status {status}")
    try:
        output = stdout.decode("utf-8")
    except UnicodeDecodeError:
        raise NexusError("CLI output must be UTF-8") from None
    _check(
        not any(value in output for value in refs.values()),
        "CLI output contains a configured environment value",
    )
    return output


def _tool(source, identity, command, *, help_text=None, skipped=(), joined=()):
    _object(command, {"path", "description", "options", "positionals", "output"})
    path = command.get("path")
    label = _path(path)
    description = command.get("description")
    _check(_text(description, 1000))
    output = command.get("output", "text")
    _check(output in ("text", "json"))
    options = command.get("options", {})
    positions = command.get("positionals", [])
    _check(isinstance(options, dict) and len(options) <= 128)
    _check(isinstance(positions, list) and len(positions) <= 16)
    include = source.get("include", {}).get(label)
    properties = {}
    required = []
    for flag, spec in options.items():
        _check(_flag(flag), "Unsupported or sensitive CLI flag")
        _object(spec, {"type", "description", "required", "enum"})
        kind = spec.get("type")
        _check(kind in ("boolean", "integer", "string"))
        _check(type(spec.get("required", False)) is bool)
        field = {"type": kind}
        if kind == "string":
            field.update(minLength=1, maxLength=4096, pattern=_VALUE)
        if kind == "integer":
            field.update(minimum=0, maximum=2**31 - 1)
        if "description" in spec:
            _check(_text(spec["description"], 500))
            field["description"] = spec["description"]
        if "enum" in spec:
            choices = spec["enum"]
            _check(kind == "string" and isinstance(choices, list) and 0 < len(choices) <= 128)
            _check(all(_text(v) and re.fullmatch(_VALUE, v) for v in choices))
            _check(len(set(choices)) == len(choices))
            field["enum"] = choices
        if spec.get("required"):
            _check(kind != "boolean")
            required.append(flag[2:])
        if include is None or flag in include:
            properties[flag[2:]] = field
    for name in positions:
        _check(isinstance(name, str) and _WORD.fullmatch(name) and not _PRIVATE.search(name))
        _check("--" + name not in options and name not in required)
        required.append(name)
        if include is None or name in include:
            properties[name] = {
                "type": "string",
                "minLength": 1,
                "maxLength": 4096,
                "pattern": _VALUE,
            }
    if "include" in source and include is None:
        return None
    if include is not None:
        _check(
            set(include) <= options.keys() | set(positions),
            "Selected CLI parameter is missing or unsupported. Check source.include",
        )
    _check(set(required) <= properties.keys(), "CLI selection excludes a required parameter")
    return {
        "name": ".".join(path) or "run",
        "description": description,
        "effect": "unknown",
        "input_schema": {
            "type": "object",
            "properties": properties,
            "required": required,
            "additionalProperties": False,
        },
        "target": {
            **identity,
            "command": path,
            "positionals": positions,
            "output": output,
            "skipped_flags": sorted(skipped),
            "joined_flags": sorted(joined),
            "interface_sha256": digest(help_text if help_text is not None else command),
        },
    }


# Only table rows in known sections are instructions. Never interpret examples as commands.
_SECTIONS = {"commands", "subcommands", "available commands"}
_OPTIONS = {
    "options",
    "optional arguments",
    "flags",
    "global options",
    "global flags",
    "file selection",
    "miscellaneous",
    "log levels",
}
_ROW = re.compile(r"(?:-[A-Za-z0-9],? +)?(--[A-Za-z][A-Za-z0-9_-]*)(.*)")
_OPERAND = re.compile(r"[ =](?:<[A-Za-z0-9_-]+>|[A-Z][A-Z0-9_-]*)")


def _help(text):
    usage = re.search(r"^usage: *(.*)$", text, re.IGNORECASE | re.MULTILINE)
    _check(
        usage and 0 < len(usage[1]) <= 4096,
        "Unrecognised CLI help. Supply a structured specification",
    )
    children, options, skipped, joined = {}, {}, set(), set()
    section = ""
    indent = None
    for line in text.expandtabs().splitlines():
        if not line.strip():
            continue
        if not line.startswith(" "):
            section = line[:-1].lower() if line.endswith(":") else ""
            indent = None
            continue
        if section in _SECTIONS:
            depth = len(line) - len(line.lstrip())
            if indent is None:
                indent = depth
            if depth != indent:
                continue
            row = re.fullmatch(r"([A-Za-z0-9][A-Za-z0-9_-]*)(?:  +(.+))?", line.strip())
            if row and row[1] != "help":
                _check(row[1] not in children, "Duplicate CLI command")
                children[row[1]] = row[2] or row[1]
        elif section in _OPTIONS:
            cells = re.split("  +", line.strip(), maxsplit=1)
            row = _ROW.fullmatch(cells[0])
            if not row or row[1] in ("--help", "--version") or line.startswith(" " * 8):
                continue
            flag, operand = row.groups()
            if (
                not _flag(flag)
                or flag in options
                or flag in skipped
                or (operand and not _OPERAND.fullmatch(operand))
            ):
                skipped.add(flag)
                joined.discard(flag)
                options.pop(flag, None)
                continue
            if operand.startswith("="):
                joined.add(flag)
            item = {"type": "string" if operand else "boolean"}
            if len(cells) == 2 and _text(cells[1], 500):
                item["description"] = cells[1]
            options[flag] = item
    # Required positionals, command dispatchers and alternatives need an explicit spec.
    syntax = re.sub(r"\[[^\]]*\](?:\.\.\.)?", "", usage[1])
    unsupported = re.search(r"[<>{}|]|\s[A-Z][A-Z0-9_]*(?:\s|$)", syntax)
    return children, options, skipped, joined, unsupported


async def _help_tools(source, identity, focus):
    todo = [([], "Run the selected command")]
    count = 0
    tools = []
    while todo:
        path, description = todo.pop()
        label = " ".join(path)
        if (
            "include" in source
            and label
            and not any(s == label or s.startswith(label + " ") for s in source["include"])
        ):
            continue
        if focus is not None and focus[: len(path)] != path:
            continue
        _path(path)
        count += 1
        _check(count <= _MAX_COMMANDS, "CLI discovery limit reached. Narrow the selection")
        text = await _run(source, identity["executable"], [*path, "--help"])
        children, options, skipped, joined, unsupported = _help(text)
        if children:
            todo.extend(([*path, word], desc) for word, desc in children.items())
            continue
        if unsupported:
            continue
        tool = _tool(
            source,
            identity,
            {"path": path, "description": description, "options": options},
            help_text=text,
            skipped=skipped,
            joined=joined,
        )
        if tool:
            tools.append(tool)
    return tools


async def _discover(source, identity, focus=None):
    exe = identity["executable"]
    version = (await _run(source, exe, source["version_args"])).strip()
    _check(_text(version, 256), "CLI version must be one printable line")
    identity = {**identity, "version": version}
    if "spec_args" in source:
        spec = decode(await _run(source, exe, source["spec_args"]), RESPONSE_LIMIT)
        _object(spec, {"schema", "commands"})
        _check(type(spec.get("schema")) is int and spec["schema"] == 1)
        commands = spec.get("commands")
        _check(isinstance(commands, list) and len(commands) <= _MAX_COMMANDS)
        tools = [item for command in commands if (item := _tool(source, identity, command))]
    else:
        # An explicit selection is a contract. Check all of it before any call.
        tools = await _help_tools(source, identity, None if "include" in source else focus)
    if "include" in source:
        discovered = {" ".join(tool["target"]["command"]) for tool in tools}
        _check(
            source["include"].keys() <= discovered,
            "Selected CLI command is missing or unsupported. Check source.include",
        )
    _check(len({t["name"] for t in tools}) == len(tools), "Duplicate CLI tool")
    return sorted(tools, key=lambda item: item["name"])


async def discover(source: dict) -> list[dict]:
    """Run fixed metadata probes against an administrator-selected executable."""
    source = normalize(source)
    return await _discover(source, await asyncio.to_thread(_identity, source))


async def invoke(source: dict, tool: dict, arguments: dict):
    """Recheck the approved interface before constructing a literal argument vector."""
    source = normalize(source)
    identity = await asyncio.to_thread(_identity, source)
    target = tool.get("target", {})
    stale = "CLI changed. Refresh and review the pack before calling it"
    _check(all(target.get(k) == v for k, v in identity.items()), stale)
    path = target.get("command")
    _path(path)
    live = await _discover(source, identity, path)
    _check(tool in live, stale)
    schema = tool["input_schema"]
    validate_value(schema, arguments)
    argv = list(path)
    for key, value in sorted(arguments.items()):
        if key in target["positionals"]:
            continue
        if schema["properties"][key]["type"] == "boolean":
            if value:
                argv.append("--" + key)
        else:
            _check(type(value) in (int, str) and _text(str(value)), "Invalid CLI value")
            if "--" + key in target["joined_flags"]:
                argv.append(f"--{key}={value}")
            else:
                argv.extend(("--" + key, str(value)))
    for key in target["positionals"]:
        _check(_text(arguments[key]), "Invalid CLI positional value")
        argv.append(arguments[key])
    # A package manager may have replaced the binary while we probed its interface.
    _check(await asyncio.to_thread(_identity, source) == identity, stale)
    output = await _run(source, identity["executable"], argv, action=True)
    return decode(output, RESPONSE_LIMIT) if target["output"] == "json" else output
