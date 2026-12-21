"""Encryption at rest: round trips, wrong keys, tampering, the blind index and key
rotation (ADR 0006)."""

from __future__ import annotations

import sqlite3
import stat

import pytest

from krewkal.board.run import RunState
from krewkal.core.crypto import FieldCipher, field_aad, new_data_key, terms
from krewkal.core.errors import WrongKeyError
from krewkal.core.keychain import Keychain
from krewkal.core.paths import KrewkalHome
from krewkal.core.store import (
    DATA_KEY,
    DATA_KEY_NEXT,
    ApprovedPolicy,
    Store,
    open_store,
    rotate_store_key,
)
from tests.core.core_helpers import MemorySecrets
from tests.core.test_core_run_state import make_run

SECRET = "the private note says hunter2-zebra"  # noqa: S105 - test text, not a credential


def test_field_round_trip_and_aad_binding() -> None:
    cipher = FieldCipher(new_data_key())
    aad = field_aad("content", "body", "post_1")
    blob = cipher.encrypt(b"hello", aad)
    assert cipher.decrypt(blob, aad) == b"hello"
    with pytest.raises(WrongKeyError, match="authentication"):
        cipher.decrypt(blob, field_aad("content", "body", "post_2"))


def test_wrong_key_is_detected_by_key_id() -> None:
    aad = field_aad("t", "c", "r")
    blob = FieldCipher(new_data_key()).encrypt(b"x", aad)
    with pytest.raises(WrongKeyError, match="different data key"):
        FieldCipher(new_data_key()).decrypt(blob, aad)


def test_tampered_field_fails() -> None:
    cipher = FieldCipher(new_data_key())
    aad = field_aad("t", "c", "r")
    blob = bytearray(cipher.encrypt(b"payload", aad))
    blob[-1] ^= 1
    with pytest.raises(WrongKeyError):
        cipher.decrypt(bytes(blob), aad)
    with pytest.raises(WrongKeyError, match="damaged"):
        cipher.decrypt(b"\x02" + bytes(blob[1:]), aad)


def test_bad_key_length() -> None:
    with pytest.raises(ValueError, match="32 bytes"):
        FieldCipher(b"short")


def test_terms() -> None:
    assert terms("Hello, hello WORLD a 7 don't") == ["hello", "world", "7", "don't"]


def test_store_file_is_private_and_holds_no_plaintext(store: Store, home: KrewkalHome) -> None:
    store.put_content("post_1", "post", SECRET, created_at="2026-12-21T00:00:00.000Z")
    run = make_run()
    store.put_run(run)
    store.close()
    assert stat.S_IMODE(home.store_db.stat().st_mode) == 0o600
    raw = b"".join(
        p.read_bytes() for p in home.store_dir.iterdir() if p.name.startswith("krewkal.db")
    )
    assert b"hunter2" not in raw
    assert b"zebra" not in raw
    assert run.task.title.encode() not in raw
    assert b"/work/repo" not in raw


def test_content_round_trip_and_blind_search(store: Store) -> None:
    store.put_content("post_1", "post", SECRET, created_at="t1", run_id="run_a", attrs={"k": 1})
    store.put_content("post_2", "post", "nothing to see", created_at="t2", run_id="run_b")
    item = store.get_content("post_1")
    assert item is not None
    assert item.body == SECRET
    assert item.attrs == {"k": 1}
    assert [i.item_id for i in store.search_content("ZEBRA")] == ["post_1"]
    assert [i.item_id for i in store.search_content("zebra", run_id="run_b")] == []
    assert store.search_content("zebra missing", match_all=True) == []
    assert store.search_content("!!!") == []
    assert store.delete_content("post_1")
    assert not store.delete_content("post_1")
    assert store.search_content("zebra") == []


def test_fts_index_holds_no_plaintext(store: Store) -> None:
    store.put_content("post_1", "post", SECRET, created_at="t1")
    rows = store._db.execute("SELECT terms FROM content_fts").fetchall()
    assert all("zebra" not in r[0] for r in rows)


def test_run_and_policy_round_trip(store: Store) -> None:
    run = make_run()
    store.put_run(run)
    assert store.get_run(run.run_id) == run
    assert store.runs_in_states([RunState.ACTIVE]) == [run]
    assert store.runs_for_root(run.workspace_root_sha256, [RunState.ACTIVE]) == [run]
    assert store.runs_for_task(run.task.sha256, [RunState.PAUSED]) == []
    policy = ApprovedPolicy("sha256:" + "9" * 64, "sha256:" + "8" * 64, 3, "t", {"rules": []})
    store.set_approved_policy(policy)
    assert store.approved_policy(policy.root_sha256) == policy


def test_opening_with_the_wrong_key_fails(home: KrewkalHome) -> None:
    Store(home.store_db, new_data_key()).close()
    with pytest.raises(WrongKeyError):
        Store(home.store_db, new_data_key())


def test_copied_ciphertext_between_rows_fails(store: Store) -> None:
    store.put_content("post_1", "post", SECRET, created_at="t1")
    store.put_content("post_2", "post", "other", created_at="t2")
    blob = store._db.execute("SELECT body FROM content WHERE item_id='post_1'").fetchone()[0]
    store._db.execute("UPDATE content SET body=? WHERE item_id='post_2'", (blob,))
    with pytest.raises(WrongKeyError):
        store.get_content("post_2")


def test_key_rotation_reencrypts_everything(
    home: KrewkalHome, keychain: Keychain, secrets_backend: MemorySecrets
) -> None:
    store = open_store(home.store_db, keychain)
    store.put_content("post_1", "post", SECRET, created_at="t1")
    run = make_run()
    store.put_run(run)
    old_key = keychain.get(DATA_KEY)
    new_id = rotate_store_key(store, keychain)
    assert keychain.get(DATA_KEY) != old_key
    assert keychain.get(DATA_KEY_NEXT) is None
    assert store.meta_get("data_key_id") == new_id
    assert [i.item_id for i in store.search_content("zebra")] == ["post_1"]
    store.close()
    assert old_key is not None
    with pytest.raises(WrongKeyError):
        Store(home.store_db, old_key)
    reopened = open_store(home.store_db, keychain)
    assert reopened.get_run(run.run_id) == run
    reopened.close()
    assert len(secrets_backend.items) == 1


def test_interrupted_rotation_recovers_with_pending_key(
    home: KrewkalHome, keychain: Keychain
) -> None:
    store = open_store(home.store_db, keychain)
    store.put_content("post_1", "post", SECRET, created_at="t1")
    new_key = new_data_key()
    keychain.set(DATA_KEY_NEXT, new_key)
    store.rotate_data_key(new_key)  # crash before the new key is promoted
    store.close()
    recovered = open_store(home.store_db, keychain)
    assert keychain.get(DATA_KEY) == new_key
    assert keychain.get(DATA_KEY_NEXT) is None
    item = recovered.get_content("post_1")
    assert item is not None
    assert item.body == SECRET
    recovered.close()


def test_failed_rotation_rolls_back(store: Store, keychain: Keychain) -> None:
    store.put_content("post_1", "post", SECRET, created_at="t1")
    store._db.execute("UPDATE content SET body = x'00' WHERE item_id = 'post_1'")
    before = keychain.get(DATA_KEY)
    with pytest.raises(WrongKeyError):
        rotate_store_key(store, keychain)
    assert keychain.get(DATA_KEY) == before
    assert keychain.get(DATA_KEY_NEXT) is None


def test_store_is_usable_from_another_thread(store: Store) -> None:
    import threading

    errors: list[BaseException] = []

    def work() -> None:
        try:
            store.put_content("post_t", "post", "threaded", created_at="t")
        except BaseException as exc:  # pragma: no cover - reported below
            errors.append(exc)

    thread = threading.Thread(target=work)
    thread.start()
    thread.join()
    assert not errors
    assert store.get_content("post_t") is not None


def test_sqlite_has_fts5() -> None:
    db = sqlite3.connect(":memory:")
    db.execute("CREATE VIRTUAL TABLE t USING fts5(x)")
