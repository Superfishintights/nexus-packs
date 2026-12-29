"""Offline examples available with the base installation."""

import re

_VERSION = "1.0.0"  # The bundled provider has its own release cycle.


def describe() -> dict:
    schema = {
        "type": "object",
        "properties": {"text": {"type": "string", "maxLength": 100000}},
        "required": ["text"],
        "additionalProperties": False,
    }
    descriptions = {
        "stats": "Count lines, words and characters in the supplied text.",
        "headings": "Extract Markdown ATX headings from the supplied text, in order.",
        "upper": "Convert the supplied text to upper case.",
    }
    return {
        "format": 1,
        "name": "demo",
        "version": _VERSION,
        "description": "Local text utilities. No accounts or network needed.",
        "source": {"kind": "native", "provider": "demo"},
        "tools": [
            {
                "name": name,
                "effect": "read",
                "description": description,
                "input_schema": schema,
                "target": {"name": name},
            }
            for name, description in descriptions.items()
        ],
    }


async def invoke(name: str, arguments: dict):
    text = arguments["text"]
    if name == "stats":
        return {
            "lines": len(text.splitlines()),
            "words": len(text.split()),
            "characters": len(text),
        }
    if name == "upper":
        return {"text": text.upper()}
    if name == "headings":
        return {"headings": re.findall(r"^#{1,6}[ \t]+(.+)$", text, re.MULTILINE)}
    raise ValueError("Unknown demo operation.")
