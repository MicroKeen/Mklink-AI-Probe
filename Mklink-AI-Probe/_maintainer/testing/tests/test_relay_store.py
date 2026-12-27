"""Relay account and usage contracts. No network, SMTP account or probe needed."""
from __future__ import annotations

import sqlite3
import ssl
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from services.relay import mail
from services.relay import store as storage
from services.relay.store import Store, StoreError


EMAIL = "example+lab@example.org"
PASSWORD = "demo-only 密码 2026"


@pytest.fixture
def clock(monkeypatch):
    # One minute before 1 January in China. Do not change the system clock.
    seconds = [int(datetime(2026, 12, 31, 15, 59, tzinfo=timezone.utc).timestamp())]
    monkeypatch.setattr(storage, "time", SimpleNamespace(time=lambda: seconds[0]))
    return seconds


@pytest.fixture
def store(tmp_path):
    with closing(Store(tmp_path / "relay.db")) as db:
        yield db


def _account(db, email):
    db.register(email, PASSWORD, db.issue_code(email))
    return db.user(db.login(email, PASSWORD))["id"]


@pytest.mark.parametrize("has_tables", [False, True])
def test_refuses_existing_business_database_before_schema_or_journal_changes(tmp_path, has_tables):
    path = tmp_path / "unrelated.db"
    with closing(sqlite3.connect(path)) as sql:
        sql.execute("PRAGMA user_version=5")
        if has_tables:
            sql.execute("CREATE TABLE orders (id TEXT PRIMARY KEY)")
            sql.execute("INSERT INTO orders VALUES ('existing')")
        sql.commit()
    before = path.read_bytes()
    with pytest.raises(StoreError, match="^invalid_database$"):
        Store(path)
    assert path.read_bytes() == before
    assert not path.with_name(path.name + "-wal").exists()


@pytest.mark.parametrize("address", [
    None, "user@localhost", "a@..invalid.org", ".first@example.org",
    "test\r\nBcc:me@example.org", "a@invalid-.org", "foo..bar@example.com",
])
def test_address_validation(store, address):
    with pytest.raises(StoreError, match="^invalid_email$"):
        store.issue_code(address)


def test_code_expiration_replacement_attempts_and_single_use(store, clock):
    code = store.issue_code(EMAIL)
    assert len(code) == 8 and code.isdigit()
    with pytest.raises(StoreError, match="^rate_limited$"):
        store.issue_code(EMAIL.upper())
    with pytest.raises(StoreError, match="^invalid_code$"):
        store.register("else@example.org", PASSWORD, code)
    wrong = f"{(int(code)+1) % 10**8:08d}"
    for attempt in [wrong] * 5 + [code]:
        with pytest.raises(StoreError, match="^invalid_code$"):
            store.register(EMAIL, PASSWORD, attempt)
    clock[0] += 60
    fresh = store.issue_code(EMAIL)
    clock[0] += storage.CODE_TTL
    with pytest.raises(StoreError, match="^invalid_code$"):
        store.register(EMAIL, PASSWORD, fresh)
    fresh = store.issue_code(EMAIL)
    for bad in ("short", " " * 20, "x" * 129):
        with pytest.raises(StoreError, match="^weak_password$"):
            store.register(EMAIL, bad, fresh)
    store.register(EMAIL.upper(), PASSWORD, fresh)
    with pytest.raises(StoreError, match="^invalid_code$"):
        store.register(EMAIL, PASSWORD, fresh)
    with pytest.raises(StoreError, match="^email_taken$"):
        store.issue_code(EMAIL)


def test_authentication_expiry_independent_logouts_and_throttle(store, clock):
    _account(store, EMAIL)
    for _ in range(5):
        with pytest.raises(StoreError, match="^invalid_credentials$"):
            store.login(EMAIL, PASSWORD + "x")
    with pytest.raises(StoreError, match="^rate_limited$"):
        store.login(EMAIL, PASSWORD)
    clock[0] += 60
    token = store.login("  " + EMAIL.upper() + "  ", PASSWORD)
    identity = store.user(token)
    assert set(identity) == {"id", "email"}
    assert identity["email"] == EMAIL
    other = store.login(EMAIL, PASSWORD)
    store.logout(token)
    for bad in (token, "", None, "a" * 43):
        with pytest.raises(StoreError, match="^invalid_token$"):
            store.user(bad)
    assert store.user(other) == identity
    clock[0] += storage.TOKEN_TTL
    with pytest.raises(StoreError, match="^invalid_token$"):
        store.user(other)


def test_sqlite_has_salted_passwords_and_no_raw_bearer_or_code(tmp_path):
    path = tmp_path / "relay.db"
    with closing(Store(path)) as db:
        _account(db, EMAIL)
        _account(db, "another@example.org")
        token = db.login(EMAIL, PASSWORD)
        code = db.issue_code("third@example.org")
    with closing(sqlite3.connect(path)) as sql:
        rows = sql.execute("SELECT salt,password_hash FROM users").fetchall()
        assert len(rows) == 2 and rows[0][0] != rows[1][0] and rows[0][1] != rows[1][1]
    raw = path.read_bytes()
    assert all(secret.encode() not in raw for secret in (PASSWORD, token, code))


def test_atomic_confirmation_and_counters_survive_restarts(tmp_path):
    path = tmp_path / "relay.db"
    with closing(Store(path)) as one, closing(Store(path)) as two:
        site, engineer = _account(one, EMAIL), _account(two, "engineer@example.org")
        one.start_session("lab-A", site, engineer)
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(
                lambda db: db.record("lab-A", "to_site", 1, 2_000_000), [one, two] * 8,
            ))
        assert results.count(True) == 1
        assert one.record("lab-A", "to_engineer", 1, 100_000_000)
        assert two.usage(site)["month"] == {
            "sent": 100_000_000, "received": 2_000_000, "attributed": 0,
        }
    with closing(Store(path)) as reopened:
        assert not reopened.record("lab-A", "to_site", 1, 123)
        usage = reopened.usage(engineer)
        assert usage["today"] == usage["month"] == {
            "sent": 2_000_000, "received": 100_000_000, "attributed": 102_000_000,
        }
        assert usage["sessions"][0]["ended_at"] is None
        reopened.recover_sessions()
        assert reopened.usage(engineer)["sessions"][0]["ended_at"] is not None
        with pytest.raises(StoreError, match="^invalid_session$"):
            reopened.record("lab-A", "to_site", 2, 512)
        with pytest.raises(StoreError, match="^invalid_session$"):
            reopened.start_session("lab-A", site, engineer)


def test_midnight_rollover_mixed_roles_and_recent_limit(store, clock):
    a, b = _account(store, EMAIL), _account(store, "b@example.org")
    store.start_session("first", a, b)
    store.record("first", "to_engineer", 1, 40)
    clock[0] += 60
    assert not store.record("first", "to_engineer", 1, 40)
    store.record("first", "to_engineer", 2, 90)
    store.record("first", "to_site", 1, 20)
    store.end_session("first")
    store.start_session("second", b, a)
    store.record("second", "to_engineer", 1, 7)
    usage = store.usage(a)
    assert usage["today"] == usage["month"] == {"sent": 90, "received": 27, "attributed": 7}
    assert usage["sessions"] == [
        dict(id="second", role="engineer", sent=0, received=7, attributed=7,
             started_at=clock[0], ended_at=None),
        dict(id="first", role="site", sent=130, received=20, attributed=0,
             started_at=clock[0]-60, ended_at=clock[0]),
    ]
    assert store.usage(b)["month"] == {"sent": 27, "received": 90, "attributed": 110}
    assert store.usage("unrelated")["sessions"] == []
    clock[0] += 86400
    for i in range(24):
        store.start_session(f"next-{i}", a, b)
    usage = store.usage(a)
    assert len(usage["sessions"]) == 20 and usage["sessions"][0]["id"] == "next-23"
    assert usage["today"] == {"sent": 0, "received": 0, "attributed": 0}
    assert usage["month"] == {"sent": 90, "received": 27, "attributed": 7}


def test_rejected_receipts_do_not_move_high_water_mark(store):
    site, engineer = _account(store, EMAIL), _account(store, "b@example.org")
    with pytest.raises(StoreError, match="^invalid_session$"):
        store.start_session("x", site, site)
    store.start_session("x", site, engineer)
    with pytest.raises(StoreError, match="^sequence_gap$"):
        store.record("x", "to_site", 2, 42)
    for direction, seq, size in [
        ("unknown", 1, 16), ("to_site", True, 16), ("to_site", 0, 16),
        ("to_site", 1, -1), ("to_site", 1, False), ("to_site", 1, 2**63),
    ]:
        with pytest.raises(StoreError, match="^invalid_record$"):
            store.record("x", direction, seq, size)
    assert store.record("x", "to_site", 1, 10)
    assert store.usage(engineer)["month"]["attributed"] == 10


def test_mail_requires_explicit_tls_configuration(monkeypatch):
    for option in ("HOST", "PORT", "FROM", "USER", "PASSWORD"):
        monkeypatch.delenv("MKLINK_RELAY_SMTP_" + option, raising=False)
    assert not mail.mail_enabled()
    with pytest.raises(StoreError, match="^mail_unavailable$"):
        mail.send_code(EMAIL, "01234567")
    delivered = []

    class FakeSMTP:
        def __init__(self, host, port, *, timeout, context):
            assert (host, port, timeout) == ("smtp.example.org", 465, 10)
            assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            pass

        def login(self, user, password):
            assert user == "test" and password == "mail-only"

        def send_message(self, msg):
            delivered.append(msg)

    monkeypatch.setattr(mail.smtplib, "SMTP_SSL", FakeSMTP)
    monkeypatch.setenv("MKLINK_RELAY_SMTP_HOST", "smtp.example.org")
    monkeypatch.setenv("MKLINK_RELAY_SMTP_FROM", "sender@example.org")
    monkeypatch.setenv("MKLINK_RELAY_SMTP_USER", "test")
    assert not mail.mail_enabled()
    with pytest.raises(StoreError, match="^mail_unavailable$"):
        mail.send_code(EMAIL, "01234567")
    monkeypatch.setenv("MKLINK_RELAY_SMTP_PASSWORD", "mail-only")
    assert mail.mail_enabled()
    mail.send_code(EMAIL.upper(), "01234567")
    assert len(delivered) == 1 and delivered[0]["To"] == EMAIL
    assert "01234567" in delivered[0].get_content()

    def failed_delivery(*_args):
        raise mail.smtplib.SMTPException("mail-only")

    monkeypatch.setattr(FakeSMTP, "send_message", failed_delivery)
    with pytest.raises(StoreError, match="^mail_unavailable$"):
        mail.send_code(EMAIL, "01234567")
