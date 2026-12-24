"""Administration contracts with local, disposable ledgers only."""
from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
from threading import Event
from types import SimpleNamespace

import pytest

from services.relay import store as storage
from services.relay.store import Store, StoreError


PASSWORD = "test account 2026"
EMAIL = "test@example.org"


@pytest.fixture
def clock(monkeypatch):
    seconds = [int(datetime(2026, 12, 31, 15, 59, tzinfo=timezone.utc).timestamp())]
    monkeypatch.setattr(storage, "time", SimpleNamespace(time=lambda: seconds[0]))
    return seconds


@pytest.fixture
def relay(tmp_path):
    with closing(Store(tmp_path / "relay.db")) as db:
        yield db


def _account(db, email):
    db.register(email, PASSWORD, db.issue_code(email))
    token = db.login(email, PASSWORD)
    return db.user(token)["id"], token


def test_upgrade_preserves_pilot_identities_tokens_and_open_ledger(tmp_path, clock):
    path = tmp_path / "pilot.db"
    token = "a" * 43
    with closing(sqlite3.connect(path)) as sql:
        sql.execute(f"PRAGMA application_id={storage._DATABASE_ID}")
        sql.execute("""CREATE TABLE users (
            id TEXT PRIMARY KEY, email TEXT NOT NULL UNIQUE,
            salt BLOB NOT NULL, password_hash BLOB NOT NULL,
            failures INTEGER NOT NULL DEFAULT 0, last_failure INTEGER NOT NULL DEFAULT 0
        )""")
        sql.executescript(storage._SCHEMA)
        sql.executemany("INSERT INTO users VALUES (?, ?, X'FF', X'FF', 0, 0)",
                        [("a", EMAIL), ("b", "b@example.org")])
        sql.execute("INSERT INTO tokens VALUES (?, 'a', ?)",
                    (storage._token_digest(token), clock[0] + 60))
        sql.execute("INSERT INTO sessions VALUES ('old', 'b', 'a', ?, NULL)", (clock[0],))
        sql.execute("INSERT INTO usage_daily VALUES ('old','to_site','2026-12-31',1,7)")
        sql.commit()

    with closing(Store(path)) as relay, closing(Store(path)) as admin:
        assert relay.user(token) == {"id": "a", "email": EMAIL}
        assert admin.admin_detail("a") == {
            "id": "a", "email": EMAIL, "created_at": None, "disabled": False,
            "online": True, "active": True, "usage": relay.usage("a"),
        }
        assert relay.record("old", "to_site", 2, 8)
        admin.admin_set_disabled("a", True)
        assert admin.admin_detail("a")["active"] is True
        relay.end_session("old")
    with closing(Store(path)) as reopened:
        row = reopened.admin_users(EMAIL)["users"][0]
        assert row["disabled"] is True and row["online"] is False and row["active"] is False
        assert row["total"] == row["month"] == row["today"] == 15
        assert row["created_at"] is None
        with pytest.raises(StoreError, match="^invalid_token$"):
            reopened.user(token)


def test_admin_registration_and_atomic_revocation_across_connections(relay, tmp_path, monkeypatch):
    with closing(Store(tmp_path / "relay.db")) as admin:
        code = admin.issue_code(EMAIL.upper())
        assert code.isdigit() and len(code) == 8
        relay.register(EMAIL, PASSWORD, code)
        with pytest.raises(StoreError, match="^invalid_code$"):
            relay.register(EMAIL, PASSWORD, code)
        with pytest.raises(StoreError, match="^email_taken$"):
            admin.issue_code(EMAIL)
        old_tokens = [relay.login(EMAIL, PASSWORD) for _ in range(2)]
        uid = relay.user(old_tokens[0])["id"]
        other, unrelated = _account(relay, "other@example.org")

        # Suspend password verification while the separate admin service
        # disables and then re-enables the account.
        started, resume = Event(), Event()
        original = storage._password_hash

        def delayed(password, salt):
            started.set()
            assert resume.wait(timeout=10)
            return original(password, salt)

        with monkeypatch.context() as patch, ThreadPoolExecutor(max_workers=1) as pool:
            patch.setattr(storage, "_password_hash", delayed)
            pending = pool.submit(relay.login, EMAIL, PASSWORD)
            try:
                assert started.wait(timeout=10)
                admin.admin_set_disabled(uid, True)
                assert admin.admin_detail(uid)["online"] is False
                assert relay.user(unrelated)["id"] == other
                for pair in [(uid, other), (other, uid)]:
                    with pytest.raises(StoreError, match="^invalid_token$"):
                        relay.start_session("denied", *pair)
                admin.admin_set_disabled(uid, False)
            finally:
                resume.set()
            with pytest.raises(StoreError, match="^account_disabled$"):
                pending.result()
        for token in old_tokens:
            with pytest.raises(StoreError, match="^invalid_token$"):
                relay.user(token)
        assert admin.admin_detail(uid)["online"] is False
        admin.admin_set_disabled(uid, True)
        with pytest.raises(StoreError, match="^account_disabled$"):
            relay.login(EMAIL, PASSWORD)
        with pytest.raises(StoreError, match="^invalid_credentials$"):
            relay.login(EMAIL, PASSWORD + "x")
        admin.admin_set_disabled(uid, False)
        assert relay.user(relay.login(EMAIL, PASSWORD))["id"] == uid


def test_global_statistics_account_for_both_roles_once_at_beijing_midnight(relay, clock):
    a, _ = _account(relay, EMAIL)
    b, _ = _account(relay, "b@example.org")
    relay.start_session("first", a, b)
    relay.record("first", "to_engineer", 1, 40)
    clock[0] += 60
    relay.record("first", "to_engineer", 2, 90)
    relay.record("first", "to_site", 1, 20)
    relay.end_session("first")
    relay.start_session("second", b, a)
    relay.record("second", "to_engineer", 1, 7)
    report = relay.admin_users()
    assert report["summary"] == dict(users=2, disabled=0, active=1, today=117, month=117, total=157)
    rows = {row["id"]: row for row in report["users"]}
    for uid, email, today, total in [(a, EMAIL, 7, 7), (b, "b@example.org", 110, 150)]:
        identity = dict(id=uid, email=email, created_at=clock[0] - 60,
                        disabled=False, online=True, active=True)
        assert rows[uid] == dict(identity, today=today, month=today, total=total, sessions=2)
        assert relay.admin_detail(uid) == dict(identity, usage=relay.usage(uid))
    clock[0] += 86400
    relay.end_session("second")
    relay.admin_set_disabled(b, True)
    report = relay.admin_users(EMAIL)
    assert report["summary"] == dict(users=2, disabled=1, active=0, today=0, month=117, total=157)
    assert report["users"][0]["online"] is False
    assert report["users"][0]["active"] is False


def test_email_filter_is_literal_paginated_and_does_not_expose_auth_fields(relay):
    empty = relay.admin_users()
    assert empty == dict(page=1, page_size=20, total=0, users=[],
                         summary=dict(users=0, disabled=0, active=0, today=0, month=0, total=0))
    with relay._write() as db:
        db.executemany(
            "INSERT INTO users(id,email,salt,password_hash) VALUES(?,?,X'FF',X'FF')",
            [(f"{i:02}", f"{i}@example.org") for i in range(21)]
            + [("99", "user_%@example.org")],
        )
    first = relay.admin_users("  EXAMPLE  ")
    last = relay.admin_users("EXAMPLE", 2)
    assert first["page_size"] == len(first["users"]) == 20
    assert first["total"] == last["total"] == 22
    assert last["page"] == 2 and len(last["users"]) == 2
    assert len({row["id"] for row in first["users"] + last["users"]}) == 22
    assert relay.admin_users("EXAMPLE", 3)["users"] == []
    assert relay.admin_users("_%")["total"] == 1
    assert relay.admin_users("' OR 1=1 --")["users"] == []
    with pytest.raises(StoreError, match="^invalid_request$"):
        relay.admin_users(page=False)
    with pytest.raises(StoreError, match="^invalid_request$"):
        relay.admin_set_disabled("00", "false")
    with pytest.raises(StoreError, match="^not_found$"):
        relay.admin_detail("missing")
    with pytest.raises(StoreError, match="^not_found$"):
        relay.admin_set_disabled("missing", True)
