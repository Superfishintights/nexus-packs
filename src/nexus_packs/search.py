"""In-memory keyword search over a single, already-authorised catalogue snapshot."""

from __future__ import annotations

import math
import re
from collections import defaultdict
from heapq import nsmallest

from .errors import NexusError
from .validation import EFFECTS, slug

# Keep a whole identifier searchable and give camelCase and acronym boundaries
# the same treatment as underscores. Do not cache query strings between clients.
_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_WORD = re.compile(r"[^\W_]+")
_CONNECTORS = frozenset(
    [
        "a",
        "an",
        "and",
        "are",
        "at",
        "be",
        "been",
        "by",
        "can",
        "do",
        "does",
        "for",
        "from",
        "have",
        "how",
        "i",
        "in",
        "is",
        "it",
        "its",
        "many",
        "me",
        "my",
        "of",
        "on",
        "please",
        "the",
        "this",
        "those",
        "to",
        "we",
        "what",
        "where",
        "which",
        "with",
        "you",
    ]
)


def _words(text):
    return _WORD.findall(_BOUNDARY.sub(" ", text).casefold())


def _forms(word):
    """Retain the exact word ahead of common English inflections."""
    yield word
    if len(word) > 4 and word.endswith("ies"):
        yield word[:-3] + "y"
    elif len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
        yield word[:-1]
    if len(word) > 5 and word.endswith("ed"):
        yield word[:-2]
        yield word[:-1]
    if len(word) > 6 and word.endswith("ing"):
        yield word[:-3]
        yield word[:-3] + "e"


class SearchIndex:
    def __init__(self, catalog):
        self.catalog = catalog
        self.names = sorted(catalog)
        self._postings = defaultdict(dict)
        for name, tool in catalog.items():
            pack, _, local = name.partition(".")
            label = _words(local)
            # Repeated text in a long description must not outweigh a tool's name.
            weight = 7 / (1 + 0.22 * (len(label) - 1))
            params = tool["input_schema"].get("properties", {})
            for words, value in (
                (label + [local.casefold()], weight),
                (_words(pack), 3),
                (_words(tool["description"][:1024]), 1.6),
                (_words(" ".join(params)[:1024]), 1.1),
            ):
                for word in set(words):
                    for term in _forms(word):
                        hits = self._postings[term]
                        score = value if word == term else value * 0.66
                        hits[name] = max(hits.get(name, 0), score)

    def _scores(self, query):
        words = list(dict.fromkeys(_words(query)))[:32]
        meaningful = [word for word in words if word not in _CONNECTORS]
        signals = []
        for word in meaningful or words:
            for form in _forms(word):
                if hits := self._postings.get(form):
                    rarity = math.log1p((len(self.names) + 1) / len(hits))
                    signals.append((hits, rarity if form == word else rarity * 0.3))
        # A token present in every tool cannot distinguish results. It is still a
        # useful standalone query, for example the name of the only installed pack.
        specific = [pair for pair in signals if len(pair[0]) < len(self.names)]
        scores = defaultdict(float)
        for hits, weight in specific or signals:
            for name, value in hits.items():
                scores[name] += value * weight
        if query in self.catalog:
            scores[query] = math.inf
        return scores

    def search(self, query="", *, pack=None, effect=None, limit=8, offset=0):
        if (
            not isinstance(query, str)
            or len(query) > 1024
            or type(limit) is not int
            or not 1 <= limit <= 50
            or type(offset) is not int
            or offset < 0
            or offset > 10**8
            or effect not in (None, *EFFECTS)
        ):
            raise NexusError("Invalid search. Use 1 to 50 results and a nonnegative offset.")
        if pack is not None:
            slug(pack)

        def selected(name):
            return (not pack or name.startswith(pack + ".")) and (
                not effect or self.catalog[name]["effect"] == effect
            )

        if query.strip():
            scores = self._scores(query.strip())
            matches = [name for name in scores if selected(name)]
            names = nsmallest(offset + limit, matches, key=lambda n: (-scores[n], n))[offset:]
        else:
            matches = (
                [name for name in self.names if selected(name)] if pack or effect else self.names
            )
            names = matches[offset : offset + limit]
        tools = [
            {
                "name": n,
                "description": self.catalog[n]["description"][:180],
                "effect": self.catalog[n]["effect"],
                "composable": self.catalog[n].get("composable", False),
            }
            for n in names
        ]
        end = offset + len(names)
        return {
            "tools": tools,
            "total": len(matches),
            "next_offset": end if end < len(matches) else None,
        }
