"""Durable identities and acknowledged payload counters for a single relay.

The relay and its administration interface use independent connections.
Token issuance, revocation and accounting are serialized in SQLite.
"""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

CODE_TTL = 600
TOKEN_TTL = 12 * 3600
_DATABASE_ID = 0x4D4B524C  # MKRL
_LOCAL = timezone(timedelta(hours=8))
_EMAIL = re.compile(
    r"[a-z0-9!#$%&'*+/=?^_\x60{|}~.-]{1,64}@"
    r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}"
)
# One 32 MiB KDF at a time, outside the database transaction. This also
# protects the forwarding path against simultaneous password verifications.
_KDF_SLOT = threading.BoundedSemaphore(1)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY, email TEXT NOT NULL UNIQUE,
    salt BLOB NOT NULL, password_hash BLOB NOT NULL,
    failures INTEGER NOT NULL DEFAULT 0, last_failure INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS verification (
    email TEXT PRIMARY KEY, digest BLOB NOT NULL,
    issued_at INTEGER NOT NULL, remaining INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS tokens (
    digest BLOB PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id),
    expires_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS verification_expiry ON verification(issued_at);
CREATE INDEX IF NOT EXISTS token_expiry ON tokens(expires_at);
CREATE INDEX IF NOT EXISTS token_owner ON tokens(user_id,expires_at);
CREATE TABLE IF NOT EXISTS sessions (
    sid TEXT PRIMARY KEY, site_id TEXT NOT NULL REFERENCES users(id),
    engineer_id TEXT NOT NULL REFERENCES users(id),
    started_at INTEGER NOT NULL, ended_at INTEGER,
    CHECK(site_id <> engineer_id)
);
CREATE INDEX IF NOT EXISTS by_site ON sessions(site_id, started_at);
CREATE INDEX IF NOT EXISTS by_engineer ON sessions(engineer_id, started_at);
CREATE INDEX IF NOT EXISTS active_sessions ON sessions(ended_at) WHERE ended_at IS NULL;
CREATE TABLE IF NOT EXISTS usage_daily (
    sid TEXT NOT NULL REFERENCES sessions(sid),
    direction TEXT NOT NULL CHECK(direction IN ('to_engineer', 'to_site')),
    day TEXT NOT NULL, last_seq INTEGER NOT NULL,
    payload_bytes INTEGER NOT NULL CHECK(typeof(payload_bytes) = 'integer' AND payload_bytes >= 0),
    PRIMARY KEY(sid, direction, day)
);
"""

# Applied together for both a new database and an existing pilot ledger.
# Existing users have no known registration time. A disable/re-enable cycle
# must also invalidate logins that are still verifying their passwords.
_USER_COLUMNS = {
    "created_at": "INTEGER",
    "disabled": "INTEGER NOT NULL DEFAULT 0 CHECK(disabled IN (0,1))",
    "auth_version": "INTEGER NOT NULL DEFAULT 0",
}
_ADMIN_PAGE_SIZE = 20
_ADMIN_USER = """
    u.id, u.email, u.created_at, u.disabled,
    EXISTS (SELECT 1 FROM tokens WHERE user_id=u.id AND expires_at>:now) AS online,
    EXISTS (SELECT 1 FROM sessions WHERE ended_at IS NULL
            AND (site_id=u.id OR engineer_id=u.id)) AS active
"""
_ADMIN_BYTES = """
    COALESCE(SUM(CASE WHEN day=:today THEN payload_bytes END),0) AS today,
    COALESCE(SUM(CASE WHEN day BETWEEN :first AND :today THEN payload_bytes END),0) AS month,
    COALESCE(SUM(payload_bytes),0) AS total
"""


class StoreError(ValueError):
    """Stable public code only. Never include a password, code or token."""


def normalize_email(value: str) -> str:
    if not isinstance(value, str) or not value.isascii() or len(value) > 254:
        raise StoreError("invalid_email")
    email = value.strip(" ").lower()
    if (not _EMAIL.fullmatch(email) or email.startswith(".")
            or ".." in email or ".@" in email):
        raise StoreError("invalid_email")
    return email


def _password_hash(password: str, salt: bytes) -> bytes:
    if not _KDF_SLOT.acquire(timeout=1):
        raise StoreError("rate_limited")
    try:
        return hashlib.scrypt(password.encode(), salt=salt, n=2**15, r=8, p=3,
                              dklen=32, maxmem=48 * 1024 * 1024)
    finally:
        _KDF_SLOT.release()


def _valid_password(password: str) -> bool:
    return (isinstance(password, str) and 12 <= len(password) <= 128
            and bool(password.strip()) and not re.search(r"[\ud800-\udfff]", password))


def _token_digest(token: str) -> bytes:
    if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        raise StoreError("invalid_token")
    return hashlib.sha256(token.encode()).digest()


def _code_digest(email: str, code: str) -> bytes:
    return hashlib.sha256(f"{email}\0{code}".encode()).digest()


def _day(now: int) -> str:
    return datetime.fromtimestamp(now, _LOCAL).date().isoformat()


def _admin_user(row: sqlite3.Row) -> dict:
    return dict(row, disabled=bool(row["disabled"]), online=bool(row["online"]),
                active=bool(row["active"]))


class Store:
    def __init__(self, path: Path):
        path = Path(path)
        if str(path) != ":memory:":
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            if not path.exists():
                path.touch(mode=0o600, exist_ok=True)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(str(path), isolation_level=None, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        try:
            # Do not change journal mode or install tables in another app's DB
            # when the operator mistakenly supplies an existing database path.
            db_id = self._db.execute("PRAGMA application_id").fetchone()[0]
            if db_id != _DATABASE_ID:
                if db_id or self._db.execute("PRAGMA page_count").fetchone()[0]:
                    raise StoreError("invalid_database")
                self._db.execute(f"PRAGMA application_id={_DATABASE_ID}")
            self._db.executescript("""
                PRAGMA foreign_keys=ON;
                PRAGMA journal_mode=WAL;
                PRAGMA synchronous=FULL;
                PRAGMA temp_store=MEMORY;
            """ + _SCHEMA)
            with self._write() as db:
                columns = {row["name"] for row in db.execute("PRAGMA table_info(users)")}
                for name, definition in _USER_COLUMNS.items():
                    if name not in columns:
                        db.execute(f"ALTER TABLE users ADD COLUMN {name} {definition}")
        except (sqlite3.DatabaseError, StoreError):
            self._db.close()
            raise StoreError("invalid_database") from None

    @contextmanager
    def _write(self):
        with self._lock:
            with self._db:
                self._db.execute("BEGIN IMMEDIATE")
                yield self._db

    @contextmanager
    def _read(self):
        """One snapshot for counts, rows and totals while the relay records traffic."""
        with self._lock, self._db as db:
            db.execute("BEGIN")
            yield db

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def issue_code(self, email: str) -> str:
        email = normalize_email(email)
        code = f"{secrets.randbelow(10**8):08d}"
        with self._write() as db:
            now = int(time.time())
            db.execute("DELETE FROM verification WHERE issued_at <= ?", (now - CODE_TTL,))
            if db.execute("SELECT 1 FROM users WHERE email=?", (email,)).fetchone():
                raise StoreError("email_taken")
            if not db.execute(
                """INSERT INTO verification VALUES(?,?,?,5)
                   ON CONFLICT(email) DO UPDATE SET
                     digest=excluded.digest, issued_at=excluded.issued_at, remaining=5
                   WHERE verification.issued_at <= excluded.issued_at - 60""",
                (email, _code_digest(email, code), now),
            ).rowcount:
                raise StoreError("rate_limited")
        return code

    def register(self, email: str, password: str, code: str) -> None:
        email = normalize_email(email)
        if not _valid_password(password):
            raise StoreError("weak_password")
        if not isinstance(code, str) or not re.fullmatch(r"[0-9]{8}", code):
            raise StoreError("invalid_code")
        digest = _code_digest(email, code)
        with self._write() as db:
            row = db.execute(
                """SELECT digest FROM verification WHERE email=? AND remaining>0
                   AND issued_at>?""", (email, int(time.time()) - CODE_TTL),
            ).fetchone()
            valid = row is not None and hmac.compare_digest(row["digest"], digest)
            if row and not valid:
                db.execute("UPDATE verification SET remaining=remaining-1 WHERE email=?", (email,))
        # Persist a failed attempt before raising. Never hold the write lock
        # while running scrypt. Check again atomically to consume a valid code.
        if not valid:
            raise StoreError("invalid_code")
        salt = secrets.token_bytes(16)
        password_hash = _password_hash(password, salt)
        with self._write() as db:
            if not db.execute(
                """DELETE FROM verification WHERE email=? AND digest=?
                   AND remaining>0 AND issued_at>?""",
                (email, digest, int(time.time()) - CODE_TTL),
            ).rowcount:
                raise StoreError("invalid_code")
            db.execute("INSERT INTO users(id,email,salt,password_hash,created_at) VALUES(?,?,?,?,?)",
                       (secrets.token_hex(16), email, salt, password_hash, int(time.time())))

    def login(self, email: str, password: str) -> str:
        email = normalize_email(email)
        if not _valid_password(password):
            raise StoreError("invalid_credentials")
        with self._lock:
            row = self._db.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
        if row and row["failures"] >= 5 and row["last_failure"] > int(time.time()) - 60:
            raise StoreError("rate_limited")
        # Run the same expensive step for unregistered addresses.
        attempt = _password_hash(password, row["salt"] if row else bytes(16))
        if not row or not hmac.compare_digest(row["password_hash"], attempt):
            if row:
                with self._write() as db:
                    now = int(time.time())
                    db.execute(
                        """UPDATE users SET failures=CASE WHEN last_failure<=? THEN 1
                           ELSE failures+1 END, last_failure=? WHERE id=?""",
                        (now - 60, now, row["id"]),
                    )
            raise StoreError("invalid_credentials")
        token = secrets.token_urlsafe(32)
        with self._write() as db:
            now = int(time.time())
            if row["disabled"] or not db.execute(
                "UPDATE users SET failures=0 WHERE id=? AND disabled=0 AND auth_version=?",
                (row["id"], row["auth_version"]),
            ).rowcount:
                raise StoreError("account_disabled")
            db.execute("DELETE FROM tokens WHERE expires_at<=?", (now,))
            db.execute("INSERT INTO tokens VALUES(?,?,?)",
                       (_token_digest(token), row["id"], now + TOKEN_TTL))
        return token

    def user(self, token: str) -> dict:
        with self._lock:
            row = self._db.execute(
                """SELECT id,email FROM users JOIN tokens ON user_id=id
                   WHERE digest=? AND expires_at>? AND disabled=0""",
                (_token_digest(token), int(time.time())),
            ).fetchone()
        if not row:
            raise StoreError("invalid_token")
        return dict(row)

    def logout(self, token: str) -> None:
        with self._write() as db:
            db.execute("DELETE FROM tokens WHERE digest=?", (_token_digest(token),))

    def admin_set_disabled(self, user_id: str, disabled: bool) -> None:
        if type(disabled) is not bool:
            raise StoreError("invalid_request")
        with self._write() as db:
            if not db.execute(
                "UPDATE users SET disabled=?,auth_version=auth_version+? WHERE id=?",
                (disabled, int(disabled), user_id),
            ).rowcount:
                raise StoreError("not_found")
            if disabled:
                db.execute("DELETE FROM tokens WHERE user_id=?", (user_id,))

    def admin_users(self, query: str = "", page: int = 1) -> dict:
        """Search literal email fragments. The summary covers the entire relay."""
        if (type(page) is not int or not 1 <= page <= 2**31
                or not isinstance(query, str) or len(query) > 254 or not query.isascii()):
            raise StoreError("invalid_request")
        now = int(time.time())
        today = _day(now)
        params = dict(now=now, today=today, first=today[:7] + "-01",
                      query=query.strip().lower(), size=_ADMIN_PAGE_SIZE,
                      offset=(page - 1) * _ADMIN_PAGE_SIZE)
        with self._read() as db:
            summary = db.execute(
                f"""SELECT (SELECT COUNT(*) FROM users) AS users,
                           (SELECT COUNT(*) FROM users WHERE disabled=1) AS disabled,
                           (SELECT COUNT(*) FROM sessions WHERE ended_at IS NULL) AS active,
                           {_ADMIN_BYTES}
                    FROM usage_daily""", params,
            ).fetchone()
            count = db.execute("SELECT COUNT(*) FROM users WHERE instr(email,:query)>0",
                               params).fetchone()[0]
            # Count sessions in both roles. Only the engineer owns the bytes,
            # even when the same session has receipts on multiple days.
            rows = db.execute(
                f"""WITH selected AS (
                       SELECT id,email,created_at,disabled FROM users
                       WHERE instr(email,:query)>0 ORDER BY created_at DESC,id
                       LIMIT :size OFFSET :offset
                    )
                    SELECT {_ADMIN_USER},
                           (SELECT COUNT(*) FROM sessions
                            WHERE site_id=u.id OR engineer_id=u.id) AS sessions,
                           {_ADMIN_BYTES}
                    FROM selected u
                    LEFT JOIN sessions s ON s.engineer_id=u.id
                    LEFT JOIN usage_daily d ON d.sid=s.sid
                    GROUP BY u.id ORDER BY u.created_at DESC,u.id""", params,
            ).fetchall()
        return dict(page=page, page_size=_ADMIN_PAGE_SIZE, total=count,
                    users=[_admin_user(row) for row in rows], summary=dict(summary))

    def admin_detail(self, user_id: str) -> dict:
        with self._read() as db:
            row = db.execute(
                f"SELECT {_ADMIN_USER} FROM users u WHERE u.id=:id",
                {"id": user_id, "now": int(time.time())},
            ).fetchone()
            if row is None:
                raise StoreError("not_found")
            return dict(_admin_user(row), usage=self._usage(db, user_id))

    def start_session(self, sid: str, site_id: str, engineer_id: str) -> None:
        if not isinstance(sid, str) or not 1 <= len(sid) <= 128:
            raise StoreError("invalid_session")
        try:
            with self._write() as db:
                if db.execute("SELECT 1 FROM users WHERE id IN (?,?) AND disabled=1",
                              (site_id, engineer_id)).fetchone():
                    raise StoreError("invalid_token")
                db.execute(
                    "INSERT INTO sessions(sid,site_id,engineer_id,started_at) VALUES(?,?,?,?)",
                    (sid, site_id, engineer_id, int(time.time())),
                )
        except sqlite3.IntegrityError:
            raise StoreError("invalid_session") from None

    def record(self, sid: str, direction: str, seq: int, size: int, *, count: int = 1) -> bool:
        """Acknowledge contiguous payloads atomically. Replayed receipts add zero bytes."""
        if (direction not in ("to_site", "to_engineer") or type(seq) is not int
                or type(count) is not int or not 1 <= count <= 8
                or not 0 < seq < 2**63 or type(size) is not int or not 0 <= size < 2**31):
            raise StoreError("invalid_record")
        with self._write() as db:
            session = db.execute("SELECT ended_at FROM sessions WHERE sid=?", (sid,)).fetchone()
            if not session:
                raise StoreError("invalid_session")
            # Sequence numbers do not reset at midnight or on a clock rollback.
            last = db.execute(
                "SELECT COALESCE(MAX(last_seq),0) FROM usage_daily WHERE sid=? AND direction=?",
                (sid, direction),
            ).fetchone()[0]
            if seq <= last:
                return False
            if session["ended_at"] is not None:
                raise StoreError("invalid_session")
            if seq != last + count:
                raise StoreError("sequence_gap")
            db.execute(
                """INSERT INTO usage_daily VALUES(?,?,?,?,?)
                   ON CONFLICT(sid,direction,day) DO UPDATE SET
                    last_seq=excluded.last_seq, payload_bytes=payload_bytes+excluded.payload_bytes""",
                (sid, direction, _day(int(time.time())), seq, size),
            )
        return True

    def end_session(self, sid: str) -> None:
        with self._write() as db:
            db.execute("UPDATE sessions SET ended_at=? WHERE sid=? AND ended_at IS NULL",
                       (int(time.time()), sid))

    def recover_sessions(self) -> None:
        """Call once at service startup, never on opening the admin CLI."""
        with self._write() as db:
            db.execute("UPDATE sessions SET ended_at=? WHERE ended_at IS NULL", (int(time.time()),))

    def usage(self, user_id: str) -> dict:
        """Return both participants' own perspective, attributing only to engineering."""
        with self._read() as db:
            return self._usage(db, user_id)

    @staticmethod
    def _usage(db: sqlite3.Connection, user_id: str) -> dict:
        today = _day(int(time.time()))
        result = {
            "today": {"sent": 0, "received": 0, "attributed": 0},
            "month": {"sent": 0, "received": 0, "attributed": 0},
            "sessions": [],
        }
        totals = db.execute(
            """SELECT engineer_id=? AS engineer, day=? AS today, direction,
                      SUM(payload_bytes) AS amount
               FROM sessions JOIN usage_daily USING(sid)
               WHERE (site_id=? OR engineer_id=?) AND day BETWEEN ? AND ?
               GROUP BY engineer,today,direction""",
            (user_id, today, user_id, user_id, today[:7] + "-01", today),
        ).fetchall()
        recent = db.execute(
            """WITH recent AS (
                 SELECT rowid AS ordinal,* FROM sessions
                 WHERE site_id=? OR engineer_id=?
                 ORDER BY started_at DESC, rowid DESC LIMIT 20
               )
               SELECT sid,engineer_id,started_at,ended_at,
                      SUM(CASE direction WHEN 'to_site' THEN payload_bytes ELSE 0 END) AS to_site,
                      SUM(CASE direction WHEN 'to_engineer' THEN payload_bytes ELSE 0 END) AS to_engineer
               FROM recent LEFT JOIN usage_daily USING(sid)
               GROUP BY sid ORDER BY started_at DESC,ordinal DESC""",
            (user_id, user_id),
        ).fetchall()
        for row in totals:
            incoming = "to_engineer" if row["engineer"] else "to_site"
            field = "received" if row["direction"] == incoming else "sent"
            periods = ("month", "today") if row["today"] else ("month",)
            for period in periods:
                result[period][field] += row["amount"]
                if row["engineer"]:
                    result[period]["attributed"] += row["amount"]
        for row in recent:
            engineer = row["engineer_id"] == user_id
            result["sessions"].append({
                "id": row["sid"], "role": "engineer" if engineer else "site",
                "started_at": row["started_at"], "ended_at": row["ended_at"],
                "sent": row["to_site" if engineer else "to_engineer"],
                "received": row["to_engineer" if engineer else "to_site"],
                "attributed": row["to_engineer"] + row["to_site"] if engineer else 0,
            })
        return result
