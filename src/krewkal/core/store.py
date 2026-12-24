"""The local store: SQLite with an FTS5 blind index and encrypted content fields.

What is encrypted (AES-256-GCM, see :mod:`krewkal.core.crypto`): run objects, approved
policy documents and every content item (post bodies, lesson text). What stays in plain
columns: ids, hashes, states and timestamps, which the daemon needs for lookups and which
the recorder already holds in content-free form.

The FTS5 table holds keyed hashes of terms, never words. Search works by hashing the
query terms the same way. See ADR 0006 for what this does and does not hide.

The database file is created with mode 0600 inside the 0700 store directory. The first
open stores the data key's id; opening with any other key raises
:class:`~krewkal.core.errors.WrongKeyError` before anything is read or written.

The daemon serves two sockets from several threads. One connection is shared, and every
public method holds :attr:`Store.lock` (re-entrant), so callers can also hold it around a
read-modify-write sequence.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Concatenate, ParamSpec, TypeVar

from krewkal.board.run import Run, RunState
from krewkal.core.crypto import FieldCipher, data_key_id, field_aad, new_data_key
from krewkal.core.errors import WrongKeyError
from krewkal.core.keychain import Keychain

SCHEMA_VERSION = 1
DATA_KEY = "store-data-key"
DATA_KEY_NEXT = "store-data-key.next"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    k TEXT PRIMARY KEY,
    v TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    root_sha256 TEXT NOT NULL,
    task_sha256 TEXT NOT NULL,
    state TEXT NOT NULL,
    started_at TEXT NOT NULL,
    deadline_at TEXT NOT NULL,
    doc BLOB NOT NULL
);
CREATE INDEX IF NOT EXISTS runs_root ON runs(root_sha256, state);
CREATE INDEX IF NOT EXISTS runs_task ON runs(task_sha256, state);
CREATE TABLE IF NOT EXISTS agent_tokens (
    token_sha256 TEXT PRIMARY KEY,
    agent_ref TEXT NOT NULL,
    run_id TEXT NOT NULL,
    issued_at TEXT NOT NULL,
    revoked INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS agent_tokens_ref ON agent_tokens(agent_ref);
CREATE INDEX IF NOT EXISTS agent_tokens_run ON agent_tokens(run_id);
CREATE TABLE IF NOT EXISTS approved_policies (
    root_sha256 TEXT PRIMARY KEY,
    sha256 TEXT NOT NULL,
    policy_version INTEGER NOT NULL,
    applied_at TEXT NOT NULL,
    doc BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS policy_versions (
    root_sha256 TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    policy_version INTEGER NOT NULL,
    applied_at TEXT NOT NULL,
    doc BLOB NOT NULL,
    PRIMARY KEY (root_sha256, sha256)
);
CREATE TABLE IF NOT EXISTS run_contexts (
    run_id TEXT PRIMARY KEY,
    doc BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS content (
    rid INTEGER PRIMARY KEY,
    item_id TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL,
    run_id TEXT,
    created_at TEXT NOT NULL,
    attrs TEXT NOT NULL DEFAULT '{}',
    body BLOB NOT NULL
);
CREATE INDEX IF NOT EXISTS content_run ON content(run_id, kind);
CREATE VIRTUAL TABLE IF NOT EXISTS content_fts USING fts5(terms, tokenize='ascii');
"""


@dataclass(frozen=True)
class ApprovedPolicy:
    """The approved copy of a workspace policy (policy.md section 3)."""

    root_sha256: str
    sha256: str
    policy_version: int
    applied_at: str
    doc: dict[str, Any]


@dataclass(frozen=True)
class ContentItem:
    """One decrypted content item."""

    item_id: str
    kind: str
    run_id: str | None
    created_at: str
    attrs: dict[str, Any]
    body: str
    rid: int = 0


@dataclass(frozen=True)
class ContentMeta:
    """A content item's plain columns, read without decrypting its body."""

    rid: int
    item_id: str
    kind: str
    run_id: str | None
    created_at: str
    attrs: dict[str, Any]


def index_text(body: str) -> str:
    """The text the blind index is built from.

    A body that is a JSON object or array (posts and lessons store their content
    object that way) is indexed by its string values only, so key names such as
    ``subject`` or ``key_facts`` never match a search. Any other body is indexed as is.
    """
    try:
        value = json.loads(body)
    except ValueError:
        return body
    if not isinstance(value, dict | list):
        return body
    out: list[str] = []

    def walk(item: Any) -> None:
        if isinstance(item, str):
            out.append(item)
        elif isinstance(item, dict):
            for sub in item.values():
                walk(sub)
        elif isinstance(item, list):
            for sub in item:
                walk(sub)

    walk(value)
    return "\n".join(out)


@dataclass(frozen=True)
class TokenRow:
    """An agent token as stored: only its hash."""

    token_sha256: str
    agent_ref: str
    run_id: str
    issued_at: str
    revoked: bool


_P = ParamSpec("_P")
_T = TypeVar("_T")


def _locked(  # noqa: UP047 - ParamSpec kept explicit for readability
    method: Callable[Concatenate[Store, _P], _T],
) -> Callable[Concatenate[Store, _P], _T]:
    """Run ``method`` while holding the store lock."""

    def wrapper(self: Store, /, *args: _P.args, **kwargs: _P.kwargs) -> _T:
        with self.lock:
            return method(self, *args, **kwargs)

    wrapper.__name__ = method.__name__
    wrapper.__doc__ = method.__doc__
    return wrapper


def _create_private(path: Path) -> None:
    if not path.exists():
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.close(fd)
    os.chmod(path, 0o600)


class Store:
    """The encrypted SQLite store, safe to share between daemon threads."""

    def __init__(self, path: Path, data_key: bytes) -> None:
        self.path = path
        self.lock = threading.RLock()
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        _create_private(path)
        self._db = sqlite3.connect(str(path), isolation_level=None, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA foreign_keys=ON")
        self._db.executescript(_SCHEMA)
        self._cipher = FieldCipher(data_key)
        self._check_key(data_key)

    # -- lifecycle ---------------------------------------------------------------------

    def _check_key(self, data_key: bytes) -> None:
        stored = self.meta_get("data_key_id")
        expected = data_key_id(data_key).hex()
        if stored is None:
            self.meta_set("data_key_id", expected)
            self.meta_set("schema_version", str(SCHEMA_VERSION))
        elif stored != expected:
            self._db.close()
            raise WrongKeyError(
                "the store was encrypted with a different data key; refusing to open it"
            )

    @_locked
    def close(self) -> None:
        """Close the connection."""
        self._db.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """An immediate transaction, rolled back on any exception. Holds the lock."""
        with self.lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield self._db
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")

    # -- meta --------------------------------------------------------------------------

    @_locked
    def meta_get(self, key: str) -> str | None:
        """A plain metadata value (never secret)."""
        row = self._db.execute("SELECT v FROM meta WHERE k = ?", (key,)).fetchone()
        return None if row is None else str(row["v"])

    @_locked
    def meta_set(self, key: str, value: str) -> None:
        """Set a plain metadata value."""
        self._db.execute(
            "INSERT INTO meta(k, v) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v",
            (key, value),
        )

    # -- encryption helpers ------------------------------------------------------------

    def _seal(self, table: str, column: str, row_id: str, value: Any) -> bytes:
        data = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        return self._cipher.encrypt(data, field_aad(table, column, row_id))

    def _open(self, table: str, column: str, row_id: str, blob: bytes) -> Any:
        return json.loads(self._cipher.decrypt(blob, field_aad(table, column, row_id)))

    # -- runs --------------------------------------------------------------------------

    @_locked
    def put_run(self, run: Run) -> None:
        """Insert or replace a run."""
        doc = self._seal("runs", "doc", run.run_id, run.to_dict())
        self._db.execute(
            "INSERT INTO runs(run_id, root_sha256, task_sha256, state, started_at, deadline_at,"
            " doc) VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(run_id) DO UPDATE SET"
            " state = excluded.state, doc = excluded.doc",
            (
                run.run_id,
                run.workspace_root_sha256,
                run.task.sha256,
                run.state.value,
                run.started_at.isoformat(),
                run.deadline_at.isoformat(),
                doc,
            ),
        )

    @_locked
    def get_run(self, run_id: str) -> Run | None:
        """The run with ``run_id``, or None."""
        row = self._db.execute(
            "SELECT run_id, doc FROM runs WHERE run_id = ?", (run_id,)
        ).fetchone()
        return None if row is None else self._run_from_row(row)

    def _run_from_row(self, row: sqlite3.Row) -> Run:
        return Run.from_dict(self._open("runs", "doc", str(row["run_id"]), bytes(row["doc"])))

    def _runs_where(self, where: str, params: tuple[Any, ...]) -> list[Run]:
        sql = f"SELECT run_id, doc FROM runs WHERE {where} ORDER BY started_at"  # noqa: S608
        return [self._run_from_row(r) for r in self._db.execute(sql, params).fetchall()]

    @staticmethod
    def _state_list(states: Iterable[RunState]) -> tuple[str, list[str]]:
        values = [s.value for s in states]
        return ",".join("?" for _ in values), values

    @_locked
    def runs_in_states(self, states: Iterable[RunState]) -> list[Run]:
        """Every run in one of ``states``."""
        marks, values = self._state_list(states)
        return self._runs_where(f"state IN ({marks})", tuple(values))

    @_locked
    def runs_for_root(self, root_sha256: str, states: Iterable[RunState]) -> list[Run]:
        """Runs in one workspace in one of ``states``."""
        marks, values = self._state_list(states)
        return self._runs_where(f"root_sha256 = ? AND state IN ({marks})", (root_sha256, *values))

    @_locked
    def runs_for_task(self, task_sha256: str, states: Iterable[RunState]) -> list[Run]:
        """Runs bound to the same task file bytes in one of ``states``."""
        marks, values = self._state_list(states)
        return self._runs_where(f"task_sha256 = ? AND state IN ({marks})", (task_sha256, *values))

    # -- agent tokens ------------------------------------------------------------------

    @_locked
    def add_token(self, token_sha256: str, agent_ref: str, run_id: str, issued_at: str) -> None:
        """Record the hash of a newly issued agent token."""
        self._db.execute(
            "INSERT INTO agent_tokens(token_sha256, agent_ref, run_id, issued_at) VALUES (?,?,?,?)",
            (token_sha256, agent_ref, run_id, issued_at),
        )

    @_locked
    def get_token(self, token_sha256: str) -> TokenRow | None:
        """The token row for a token hash, or None."""
        row = self._db.execute(
            "SELECT * FROM agent_tokens WHERE token_sha256 = ?", (token_sha256,)
        ).fetchone()
        if row is None:
            return None
        return TokenRow(
            token_sha256=str(row["token_sha256"]),
            agent_ref=str(row["agent_ref"]),
            run_id=str(row["run_id"]),
            issued_at=str(row["issued_at"]),
            revoked=bool(row["revoked"]),
        )

    @_locked
    def revoke_tokens(self, *, run_id: str | None = None, agent_ref: str | None = None) -> int:
        """Revoke every token of a run or of one membership. Returns the count."""
        if run_id is not None:
            cur = self._db.execute(
                "UPDATE agent_tokens SET revoked = 1 WHERE run_id = ? AND revoked = 0", (run_id,)
            )
        elif agent_ref is not None:
            cur = self._db.execute(
                "UPDATE agent_tokens SET revoked = 1 WHERE agent_ref = ? AND revoked = 0",
                (agent_ref,),
            )
        else:
            raise ValueError("run_id or agent_ref is required")
        return cur.rowcount

    # -- approved policies -------------------------------------------------------------

    @_locked
    def set_approved_policy(self, policy: ApprovedPolicy) -> None:
        """Store the approved copy of a workspace policy."""
        doc = self._seal("approved_policies", "doc", policy.root_sha256, policy.doc)
        self._db.execute(
            "INSERT INTO approved_policies(root_sha256, sha256, policy_version, applied_at, doc)"
            " VALUES (?,?,?,?,?) ON CONFLICT(root_sha256) DO UPDATE SET sha256 = excluded.sha256,"
            " policy_version = excluded.policy_version, applied_at = excluded.applied_at,"
            " doc = excluded.doc",
            (policy.root_sha256, policy.sha256, policy.policy_version, policy.applied_at, doc),
        )
        row_id = f"{policy.root_sha256}|{policy.sha256}"
        self._db.execute(
            "INSERT OR IGNORE INTO policy_versions(root_sha256, sha256, policy_version,"
            " applied_at, doc) VALUES (?,?,?,?,?)",
            (
                policy.root_sha256,
                policy.sha256,
                policy.policy_version,
                policy.applied_at,
                self._seal("policy_versions", "doc", row_id, policy.doc),
            ),
        )

    @_locked
    def policy_version_doc(self, root_sha256: str, sha256: str) -> dict[str, Any] | None:
        """A policy this workspace applied at some time, by its hash (run pinning)."""
        row = self._db.execute(
            "SELECT doc FROM policy_versions WHERE root_sha256 = ? AND sha256 = ?",
            (root_sha256, sha256),
        ).fetchone()
        if row is None:
            return None
        doc: dict[str, Any] = self._open(
            "policy_versions", "doc", f"{root_sha256}|{sha256}", bytes(row["doc"])
        )
        return doc

    @_locked
    def put_run_context(self, run_id: str, doc: dict[str, Any]) -> None:
        """What a run started with besides the run object: resolved scope, egress,
        freeze, channels and the task text, criteria and reference paths."""
        blob = self._seal("run_contexts", "doc", run_id, doc)
        self._db.execute(
            "INSERT INTO run_contexts(run_id, doc) VALUES (?, ?)"
            " ON CONFLICT(run_id) DO UPDATE SET doc = excluded.doc",
            (run_id, blob),
        )

    @_locked
    def run_context(self, run_id: str) -> dict[str, Any] | None:
        """The stored start context of a run, or None."""
        row = self._db.execute(
            "SELECT doc FROM run_contexts WHERE run_id = ?", (run_id,)
        ).fetchone()
        if row is None:
            return None
        doc: dict[str, Any] = self._open("run_contexts", "doc", run_id, bytes(row["doc"]))
        return doc

    @_locked
    def approved_roots(self) -> list[str]:
        """The ``root_sha256`` of every workspace with an approved policy."""
        rows = self._db.execute("SELECT root_sha256 FROM approved_policies").fetchall()
        return [str(row["root_sha256"]) for row in rows]

    @_locked
    def approved_policy(self, root_sha256: str) -> ApprovedPolicy | None:
        """The approved policy for a workspace, or None."""
        row = self._db.execute(
            "SELECT * FROM approved_policies WHERE root_sha256 = ?", (root_sha256,)
        ).fetchone()
        if row is None:
            return None
        return ApprovedPolicy(
            root_sha256=str(row["root_sha256"]),
            sha256=str(row["sha256"]),
            policy_version=int(row["policy_version"]),
            applied_at=str(row["applied_at"]),
            doc=self._open("approved_policies", "doc", str(row["root_sha256"]), bytes(row["doc"])),
        )

    # -- content and search ------------------------------------------------------------

    def put_content(  # noqa: PLR0913
        self,
        item_id: str,
        kind: str,
        body: str,
        *,
        created_at: str,
        run_id: str | None = None,
        attrs: dict[str, Any] | None = None,
    ) -> None:
        """Store one content item encrypted, and index its terms blindly."""
        sealed = self._seal("content", "body", item_id, body)
        with self.transaction() as db:
            cur = db.execute(
                "INSERT INTO content(item_id, kind, run_id, created_at, attrs, body)"
                " VALUES (?,?,?,?,?,?)",
                (item_id, kind, run_id, created_at, json.dumps(attrs or {}), sealed),
            )
            db.execute(
                "INSERT INTO content_fts(rowid, terms) VALUES (?, ?)",
                (cur.lastrowid, self._cipher.blind_text(index_text(body))),
            )

    @_locked
    def get_content(self, item_id: str) -> ContentItem | None:
        """One decrypted content item, or None."""
        row = self._db.execute("SELECT * FROM content WHERE item_id = ?", (item_id,)).fetchone()
        return None if row is None else self._content_from_row(row)

    def _content_from_row(self, row: sqlite3.Row) -> ContentItem:
        item_id = str(row["item_id"])
        return ContentItem(
            item_id=item_id,
            kind=str(row["kind"]),
            run_id=None if row["run_id"] is None else str(row["run_id"]),
            created_at=str(row["created_at"]),
            attrs=json.loads(row["attrs"]),
            body=str(self._open("content", "body", item_id, bytes(row["body"]))),
            rid=int(row["rid"]),
        )

    @_locked
    def update_content_attrs(self, item_id: str, attrs: dict[str, Any]) -> None:
        """Replace the plain attributes of a content item (never its body)."""
        cur = self._db.execute(
            "UPDATE content SET attrs = ? WHERE item_id = ?", (json.dumps(attrs), item_id)
        )
        if cur.rowcount != 1:
            raise KeyError(item_id)

    @_locked
    def list_content_meta(  # noqa: PLR0913 - keyword-only filters
        self,
        kind: str,
        *,
        run_id: str | None = None,
        after_rid: int = 0,
        limit: int = 500,
        newest_first: bool = False,
        attr_equals: dict[str, str] | None = None,
    ) -> list[ContentMeta]:
        """Plain columns of content items of ``kind``, in insertion order.

        ``attr_equals`` filters on top-level attribute values (``json_extract``).
        Bodies are not decrypted; use :meth:`get_content` for the items you need.
        """
        sql = "SELECT rid, item_id, kind, run_id, created_at, attrs FROM content WHERE kind = ?"
        params: list[Any] = [kind]
        if run_id is not None:
            sql += " AND run_id = ?"
            params.append(run_id)
        if after_rid:
            sql += " AND rid > ?"
            params.append(after_rid)
        for key, value in (attr_equals or {}).items():
            if not key.replace("_", "").isalnum():
                raise ValueError("attribute names are letters, digits and underscores")
            sql += f" AND json_extract(attrs, '$.{key}') = ?"
            params.append(value)
        sql += " ORDER BY rid DESC" if newest_first else " ORDER BY rid"
        sql += " LIMIT ?"
        params.append(max(1, min(limit, 5000)))
        return [
            ContentMeta(
                rid=int(r["rid"]),
                item_id=str(r["item_id"]),
                kind=str(r["kind"]),
                run_id=None if r["run_id"] is None else str(r["run_id"]),
                created_at=str(r["created_at"]),
                attrs=json.loads(r["attrs"]),
            )
            for r in self._db.execute(sql, params).fetchall()
        ]

    @_locked
    def delete_content(self, item_id: str) -> bool:
        """Delete a content item and its index entry."""
        row = self._db.execute("SELECT rid FROM content WHERE item_id = ?", (item_id,)).fetchone()
        if row is None:
            return False
        with self.transaction() as db:
            db.execute("DELETE FROM content_fts WHERE rowid = ?", (row["rid"],))
            db.execute("DELETE FROM content WHERE rid = ?", (row["rid"],))
        return True

    @_locked
    def search_content(
        self,
        query: str,
        *,
        kind: str | None = None,
        run_id: str | None = None,
        limit: int = 20,
        match_all: bool = False,
    ) -> list[ContentItem]:
        """Items whose text contains any (or, with ``match_all``, every) query term,
        best match first."""
        expr = self._cipher.blind_query(query, op="AND" if match_all else "OR")
        if not expr:
            return []
        sql = (
            "SELECT c.* FROM content_fts f JOIN content c ON c.rid = f.rowid"
            " WHERE content_fts MATCH ?"
        )
        params: list[Any] = [expr]
        if kind is not None:
            sql += " AND c.kind = ?"
            params.append(kind)
        if run_id is not None:
            sql += " AND c.run_id = ?"
            params.append(run_id)
        sql += " ORDER BY bm25(content_fts), c.rid LIMIT ?"
        params.append(max(1, min(limit, 500)))
        return [self._content_from_row(r) for r in self._db.execute(sql, params).fetchall()]

    # -- key rotation ------------------------------------------------------------------

    @_locked
    def rotate_data_key(self, new_key: bytes) -> None:
        """Re-encrypt every field and rebuild the blind index under ``new_key``, in one
        transaction. The caller stores the new key in the keychain afterwards (see
        :func:`rotate_store_key`)."""
        new_cipher = FieldCipher(new_key)
        old_cipher = self._cipher

        def reseal(table: str, column: str, row_id: str, blob: bytes) -> bytes:
            aad = field_aad(table, column, row_id)
            return new_cipher.encrypt(old_cipher.decrypt(blob, aad), aad)

        with self.transaction() as db:
            for row in db.execute("SELECT run_id, doc FROM runs").fetchall():
                db.execute(
                    "UPDATE runs SET doc = ? WHERE run_id = ?",
                    (reseal("runs", "doc", row["run_id"], bytes(row["doc"])), row["run_id"]),
                )
            for row in db.execute("SELECT root_sha256, doc FROM approved_policies").fetchall():
                db.execute(
                    "UPDATE approved_policies SET doc = ? WHERE root_sha256 = ?",
                    (
                        reseal("approved_policies", "doc", row["root_sha256"], bytes(row["doc"])),
                        row["root_sha256"],
                    ),
                )
            for row in db.execute(
                "SELECT root_sha256, sha256, doc FROM policy_versions"
            ).fetchall():
                row_id = f"{row['root_sha256']}|{row['sha256']}"
                db.execute(
                    "UPDATE policy_versions SET doc = ? WHERE root_sha256 = ? AND sha256 = ?",
                    (
                        reseal("policy_versions", "doc", row_id, bytes(row["doc"])),
                        row["root_sha256"],
                        row["sha256"],
                    ),
                )
            for row in db.execute("SELECT run_id, doc FROM run_contexts").fetchall():
                db.execute(
                    "UPDATE run_contexts SET doc = ? WHERE run_id = ?",
                    (
                        reseal("run_contexts", "doc", row["run_id"], bytes(row["doc"])),
                        row["run_id"],
                    ),
                )
            db.execute("DELETE FROM content_fts")
            for row in db.execute("SELECT rid, item_id, body FROM content").fetchall():
                aad = field_aad("content", "body", row["item_id"])
                plain = old_cipher.decrypt(bytes(row["body"]), aad)
                db.execute(
                    "UPDATE content SET body = ? WHERE rid = ?",
                    (new_cipher.encrypt(plain, aad), row["rid"]),
                )
                db.execute(
                    "INSERT INTO content_fts(rowid, terms) VALUES (?, ?)",
                    (row["rid"], new_cipher.blind_text(index_text(json.loads(plain)))),
                )
            db.execute(
                "UPDATE meta SET v = ? WHERE k = 'data_key_id'", (data_key_id(new_key).hex(),)
            )
        self._cipher = new_cipher


def open_store(path: Path, keychain: Keychain) -> Store:
    """Open the store with the data key from ``keychain``, creating the key on first use.

    If a key rotation was interrupted after the store was re-encrypted but before the new
    key became current, the pending key opens the store and is promoted.
    """
    key = keychain.get_or_create(DATA_KEY, new_data_key)
    try:
        return Store(path, key)
    except WrongKeyError:
        pending = keychain.get(DATA_KEY_NEXT)
        if pending is None:
            raise
        store = Store(path, pending)
        keychain.set(DATA_KEY, pending)
        keychain.delete(DATA_KEY_NEXT)
        return store


def rotate_store_key(store: Store, keychain: Keychain) -> str:
    """Rotate the data key: keep the new key as pending, re-encrypt, then promote it.

    Returns the new key id (hex). A crash at any point leaves a key that opens the store.
    """
    new_key = new_data_key()
    keychain.set(DATA_KEY_NEXT, new_key)
    try:
        store.rotate_data_key(new_key)
    except BaseException:
        keychain.delete(DATA_KEY_NEXT)
        raise
    keychain.set(DATA_KEY, new_key)
    keychain.delete(DATA_KEY_NEXT)
    return data_key_id(new_key).hex()
