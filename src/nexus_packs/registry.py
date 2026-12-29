"""Transactional per-install registry. A package revision never confers access."""

from __future__ import annotations

import os
import sqlite3
import threading
import uuid
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

from .errors import NexusError
from .packs import Operation, changes, fingerprints, native_manifest, source_only
from .validation import EFFECTS, decode, digest, encode, parts, slug

DDL = """
CREATE TABLE meta(generation INTEGER NOT NULL);
INSERT INTO meta VALUES (0);
CREATE TABLE releases(id INTEGER PRIMARY KEY, pack TEXT NOT NULL, version TEXT NOT NULL,
                      document TEXT NOT NULL, created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE active(pack TEXT PRIMARY KEY, revision INTEGER NOT NULL REFERENCES releases(id));
CREATE TABLE profiles(name TEXT PRIMARY KEY, mode TEXT NOT NULL DEFAULT 'off',
                      threshold INTEGER NOT NULL DEFAULT 3);
CREATE TABLE reviews(tool TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, effect TEXT NOT NULL);
CREATE TABLE notes(tool TEXT PRIMARY KEY, description TEXT NOT NULL);
CREATE TABLE grants(profile TEXT NOT NULL REFERENCES profiles(name), tool TEXT NOT NULL,
                    fingerprint TEXT NOT NULL, composable INTEGER NOT NULL, identity TEXT NOT NULL,
                    PRIMARY KEY(profile, tool));
PRAGMA user_version=1;
"""


@dataclass(frozen=True)
class View:
    generation: int
    mode: str
    threshold: int
    operations: dict[str, Operation]
    worker: dict | None = None


class Registry:
    def __init__(self, home: Path):
        self.home = Path(home).expanduser().resolve()
        self.path = self.home / "registry.sqlite3"
        self._lock = threading.RLock()
        self._views: dict[str, View] = {}

    def initialize(self, empty: bool = False) -> None:
        self.home.mkdir(mode=0o700, parents=True, exist_ok=True)
        if os.name != "nt" and self.home.stat().st_mode & 0o022:
            raise NexusError("Choose a private directory that other users cannot write to.")
        try:
            descriptor = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            raise NexusError(
                "Already initialized. Choose a different home or use doctor."
            ) from None
        os.close(descriptor)
        try:
            with closing(sqlite3.connect(self.path)) as db:
                db.executescript(DDL)
                with db:
                    db.execute("INSERT INTO profiles(name) VALUES ('local')")
                    if not empty:
                        self._install(db, native_manifest("demo"), None)
                        self._grant(
                            db, "local", ["demo.stats", "demo.upper", "demo.headings"], True
                        )
        except BaseException:
            self.path.unlink(missing_ok=True)
            raise

    @contextmanager
    def transaction(self, write=False):
        if not self.path.is_file() or self.path.is_symlink():
            raise NexusError("No local registry. Run nexus-packs init first.")
        try:
            with closing(
                sqlite3.connect(self.path.as_uri() + "?mode=rw", uri=True, timeout=10)
            ) as db:
                db.execute("PRAGMA foreign_keys=ON")
                if db.execute("PRAGMA user_version").fetchone()[0] != 1:
                    raise NexusError("Unsupported registry version.")
                with db:
                    db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                    yield db
                    if write:
                        db.execute("UPDATE meta SET generation=generation+1")
        except sqlite3.Error:
            raise NexusError(
                "Registry unavailable or busy. Check the installation with doctor."
            ) from None

    @staticmethod
    def _current(db, name: str) -> tuple[int | None, dict | None]:
        row = db.execute(
            "SELECT id,document FROM active JOIN releases ON revision=id AND active.pack=releases.pack "
            "WHERE active.pack=?",
            (slug(name),),
        ).fetchone()
        return (row[0], decode(row[1])) if row else (None, None)

    def current(self, name: str) -> tuple[int, dict]:
        with self.transaction() as db:
            rev, doc = self._current(db, name)
            if not doc:
                raise NexusError("Package is not installed.")
            return rev, doc

    def packages(self) -> list[dict]:
        with self.transaction() as db:
            rows = db.execute(
                "SELECT active.pack,id,version,document FROM active JOIN releases ON revision=id "
                "ORDER BY active.pack"
            )
            return [
                {
                    "name": name,
                    "version": version,
                    "revision": rev,
                    "kind": (doc := decode(raw))["source"]["kind"],
                    "count": len(doc["tools"]),
                }
                for name, rev, version, raw in rows
            ]

    def release(self, name: str, revision: int) -> dict:
        with self.transaction() as db:
            row = db.execute(
                "SELECT document FROM releases WHERE pack=? AND id=?", (slug(name), revision)
            ).fetchone()
            if not row:
                raise NexusError("Unknown revision for this package.")
            return decode(row[0])

    def history(self, name: str) -> list[dict]:
        with self.transaction() as db:
            rows = db.execute(
                "SELECT id,version,created,revision FROM releases LEFT JOIN active "
                "ON active.pack=releases.pack WHERE releases.pack=? ORDER BY id DESC",
                (slug(name),),
            )
            return [
                {"revision": i, "version": version, "created": created, "active": i == active}
                for i, version, created, active in rows
            ]

    @staticmethod
    def _invalidate(db, pack: str, delta: dict) -> None:
        affected = [(pack + "." + op,) for op in delta["changed"] + delta["removed"]]
        db.executemany("DELETE FROM grants WHERE tool=?", affected)
        db.executemany("DELETE FROM reviews WHERE tool=?", affected)

    def _install(self, db, doc: dict, expected: int | None) -> dict:
        name = doc["name"]
        rev, old = self._current(db, name)
        if rev != expected:
            if expected is None:
                raise NexusError("Package already installed. Use update to compare revisions.")
            raise NexusError("Package changed during discovery. Review the new revision.")
        delta = changes(old, doc)
        if not delta["different"]:
            return {"name": name, "revision": rev, **delta}
        self._invalidate(db, name, delta)
        new_id = db.execute(
            "INSERT INTO releases(pack,version,document) VALUES (?,?,?)",
            (name, doc["version"], encode(doc)),
        ).lastrowid
        db.execute("INSERT OR REPLACE INTO active VALUES (?,?)", (name, new_id))
        return {"name": name, "revision": new_id, **delta}

    def install(self, doc: dict, expected: int | None = None) -> dict:
        with self.transaction(write=True) as db:
            return self._install(db, doc, expected)

    def rollback(self, name: str, revision: int) -> dict:
        with self.transaction(write=True) as db:
            _, old = self._current(db, name)
            row = db.execute(
                "SELECT document FROM releases WHERE pack=? AND id=?", (name, revision)
            ).fetchone()
            if not row:
                raise NexusError("Unknown revision for this package.")
            doc = decode(row[0])
            delta = changes(old, doc)
            self._invalidate(db, name, delta)
            db.execute("INSERT OR REPLACE INTO active VALUES (?,?)", (name, revision))
            return {"name": name, "revision": revision, **delta}

    def remove(self, name: str) -> dict:
        with self.transaction(write=True) as db:
            rev, old = self._current(db, name)
            if not old:
                raise NexusError("Package is not installed.")
            self._invalidate(db, name, changes(old, None))
            db.execute("DELETE FROM active WHERE pack=?", (name,))
            return {"removed": name, "previous_revision": rev}

    @staticmethod
    def _profile(db, profile):
        row = db.execute(
            "SELECT mode, threshold FROM profiles WHERE name=?", (slug(profile),)
        ).fetchone()
        if not row:
            raise NexusError("Unknown profile.")
        return row

    def create_profile(self, name: str):
        with self.transaction(write=True) as db:
            if db.execute("SELECT 1 FROM profiles WHERE name=?", (slug(name),)).fetchone():
                raise NexusError("Profile already exists.")
            db.execute("INSERT INTO profiles(name) VALUES (?)", (name,))

    def profiles(self):
        with self.transaction() as db:
            return [
                {"name": name, "improve": mode, "threshold": threshold}
                for name, mode, threshold in db.execute("SELECT * FROM profiles ORDER BY name")
            ]

    @staticmethod
    def _configure(db, name: str, mode: str, threshold: int):
        if (
            mode not in ("off", "suggest", "auto")
            or type(threshold) is not int
            or not 2 <= threshold <= 10000
        ):
            raise NexusError("Choose off, suggest or auto and a threshold from 2 to 10000.")
        db.execute("UPDATE profiles SET mode=?,threshold=? WHERE name=?", (mode, threshold, name))

    @staticmethod
    def _worker(db, profile):
        # Absent in older installations. Never create a worker through a portable lock.
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='workers'"
        ).fetchone():
            return None
        row = db.execute("SELECT document FROM workers WHERE profile=?", (profile,)).fetchone()
        return decode(row[0]) if row else None

    def bind_worker(self, profile, settings: dict | None):
        """Record local consent, never an executable or executable arguments."""
        with self.transaction(write=True) as db:
            mode, _ = self._profile(db, profile)
            old = self._worker(db, profile)
            if settings is None:
                if old:
                    db.execute("DELETE FROM workers WHERE profile=?", (profile,))
                return
            if mode == "off" or (mode != "auto" and settings["auto"]):
                raise NexusError("Enable a compatible improvement mode for this profile first.")
            if old and {key: value for key, value in old.items() if key != "epoch"} == settings:
                return old["epoch"]
            db.execute(
                "CREATE TABLE IF NOT EXISTS workers(profile TEXT PRIMARY KEY REFERENCES profiles(name),document TEXT NOT NULL)"
            )
            epoch = uuid.uuid4().hex
            db.execute(
                "INSERT OR REPLACE INTO workers VALUES(?,?)",
                (profile, encode({**settings, "epoch": epoch})),
            )
            return epoch

    def configure(self, name: str, mode: str, threshold: int):
        with self.transaction(write=True) as db:
            old = self._profile(db, name)
            self._configure(db, name, mode, threshold)
            if old != (mode, threshold) and self._worker(db, name):
                db.execute("DELETE FROM workers WHERE profile=?", (name,))

    @staticmethod
    def _operations(db, profile: str | None = None, pack: str | None = None):
        grants = {}
        if profile:
            grants = {
                name: (fp, bool(group), identity)
                for name, fp, group, identity in db.execute(
                    "SELECT tool,fingerprint,composable,identity FROM grants WHERE profile=?",
                    (profile,),
                )
            }
        reviews = {n: (fp, effect) for n, fp, effect in db.execute("SELECT * FROM reviews")}
        notes = dict(db.execute("SELECT * FROM notes"))
        query = "SELECT document FROM active JOIN releases ON revision=id"
        if pack:
            query += " WHERE active.pack=?"
        for (raw,) in db.execute(query, (pack,) if pack else ()):
            manifest = decode(raw)
            ids = fingerprints(manifest)
            for item in manifest["tools"]:
                canonical = manifest["name"] + "." + item["name"]
                fp = ids[item["name"]]
                review = reviews.get(canonical)
                effect = review[1] if review and review[0] == fp else item["effect"]
                composable = False
                if profile:
                    grant = grants.get(canonical)
                    if not grant or grant[0] != fp or effect == "unknown":
                        continue
                    composable = grant[1] and effect == "read"
                    fp = digest((fp, grant[2]))
                yield Operation(manifest, item, fp, effect, composable, notes.get(canonical))

    def view(self, profile: str | None) -> View:
        with self._lock, self.transaction() as db:
            generation = db.execute("SELECT generation FROM meta").fetchone()[0]
            key = profile if profile is not None else "*"
            if profile is not None:
                slug(profile)
            previous = self._views.get(key)
            if previous and previous.generation == generation:
                return previous
            mode, threshold = self._profile(db, profile) if profile else ("off", 3)
            ops = {op.name: op for op in self._operations(db, profile)}
            worker = self._worker(db, profile) if profile and mode != "off" else None
            view = View(generation, mode, threshold, ops, worker)
            self._views[key] = view
            return view

    def _operation(self, db, name: str):
        pack, _ = parts(name)
        for op in self._operations(db, pack=pack):
            if op.name == name:
                return op
        raise NexusError("Unknown operation.")

    def _review(self, db, name: str, effect: str, expected: str | None = None):
        if effect not in EFFECTS:
            raise NexusError("Unsupported operation effect.")
        op = self._operation(db, name)
        if expected is not None and expected != op.fingerprint:
            raise NexusError("Operation changed. Review the current definition.")
        if effect != op.effect:
            db.execute("DELETE FROM grants WHERE tool=?", (name,))
        db.execute("INSERT OR REPLACE INTO reviews VALUES (?,?,?)", (name, op.fingerprint, effect))

    def review(self, name: str, effect: str, expected: str | None = None):
        with self.transaction(write=True) as db:
            self._review(db, name, effect, expected)

    def customize(self, name: str, description: str):
        if not isinstance(description, str) or len(description) > 2048 or "\0" in description:
            raise NexusError("Invalid custom description.")
        with self.transaction(write=True) as db:
            self._operation(db, name)
            db.execute("INSERT OR REPLACE INTO notes VALUES (?,?)", (name, description))

    def _grant(self, db, profile: str, names: list[str], composable: bool):
        self._profile(db, profile)
        if not names or type(composable) is not bool or not isinstance(names, list):
            raise NexusError("Select at least one reviewed tool.")
        selected = {op.name: op for op in self._operations(db)}
        for name in names:
            parts(name)
            op = selected.get(name)
            if not op or op.effect == "unknown":
                raise NexusError("Review the tool effect before granting access.")
            if composable and op.effect != "read":
                raise NexusError("Only explicitly reviewed reads can be composed.")
            existing = db.execute(
                "SELECT fingerprint,composable FROM grants WHERE profile=? AND tool=?",
                (profile, name),
            ).fetchone()
            if existing != (op.fingerprint, composable):
                db.execute(
                    "INSERT OR REPLACE INTO grants VALUES (?,?,?,?,?)",
                    (profile, name, op.fingerprint, composable, uuid.uuid4().hex),
                )

    def grant(self, profile: str, names: list[str], composable: bool = False):
        with self.transaction(write=True) as db:
            self._grant(db, profile, names, composable)

    def revoke(self, profile: str, names: list[str]):
        with self.transaction(write=True) as db:
            self._profile(db, profile)
            for name in names:
                parts(name)
                db.execute("DELETE FROM grants WHERE profile=? AND tool=?", (profile, name))

    def export(self) -> dict:
        """Produce a reviewed installation lock. No tokens, events, payloads or machine identities."""
        with self.transaction() as db:
            packages = []
            for (raw,) in db.execute(
                "SELECT document FROM active JOIN releases ON revision=id ORDER BY active.pack"
            ):
                doc = decode(raw)
                packages.append({"definition": source_only(doc), "lock": digest(fingerprints(doc))})
            return {
                "format": 1,
                "packages": packages,
                "reviews": dict(db.execute("SELECT tool,effect FROM reviews ORDER BY tool")),
                "descriptions": dict(db.execute("SELECT * FROM notes ORDER BY tool")),
                "profiles": {
                    name: {
                        "improve": mode,
                        "threshold": threshold,
                        "grants": {
                            tool: bool(group)
                            for tool, group in db.execute(
                                "SELECT tool,composable FROM grants WHERE profile=? ORDER BY tool",
                                (name,),
                            )
                        },
                    }
                    for name, mode, threshold in db.execute("SELECT * FROM profiles ORDER BY name")
                },
            }

    def restore(self, bundle: dict, documents: list[dict], *, accept_grants: bool):
        """Only restore to a fresh empty installation. Reject a partially applied configuration."""
        with self.transaction(write=True) as db:
            if db.execute("SELECT 1 FROM releases LIMIT 1").fetchone() or list(
                db.execute("SELECT name FROM profiles")
            ) != [("local",)]:
                raise NexusError("Apply requires a fresh installation created with init --empty.")
            for doc, item in zip(documents, bundle["packages"], strict=True):
                if digest(fingerprints(doc)) != item["lock"]:
                    raise NexusError(
                        "Tool definitions differ from the lock. No changes were applied."
                    )
                self._install(db, doc, None)
            for name, description in bundle["descriptions"].items():
                parts(name)
                if not isinstance(description, str) or len(description) > 2048:
                    raise NexusError("Invalid custom description.")
                db.execute("INSERT INTO notes VALUES (?,?)", (name, description))
            if accept_grants:
                for name, effect in bundle["reviews"].items():
                    self._review(db, name, effect)
            for profile, settings in bundle["profiles"].items():
                slug(profile)
                if profile != "local":
                    db.execute("INSERT INTO profiles(name) VALUES (?)", (profile,))
                if accept_grants:
                    self._configure(db, profile, settings["improve"], settings["threshold"])
                    by_mode = {True: [], False: []}
                    for name, group in settings["grants"].items():
                        if type(group) is not bool:
                            raise NexusError("Expected a boolean composable flag.")
                        by_mode[group].append(name)
                    for group, names in by_mode.items():
                        if names:
                            self._grant(db, profile, names, group)
