"""Local account, session, and audit storage."""

import hashlib
import os
import re
import secrets
import sqlite3
import stat
import time
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from threading import BoundedSemaphore

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

DEFAULT_DB = Path("data/auth/nexusai.sqlite3")
SESSION_SECONDS = 8 * 60 * 60
LOGIN_WINDOW = 60
MAX_ACCOUNT_ATTEMPTS = 6
MAX_TOTAL_ATTEMPTS = 40
MIN_PASSWORD_LENGTH = 4
MAX_PASSWORD_LENGTH = 256
USERNAME_PATTERN = r"^[a-z0-9][a-z0-9_.-]{2,63}$"
TOKEN_PATTERN = re.compile(r"[A-Za-z0-9_-]{43}")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    username TEXT PRIMARY KEY,
    employee_id TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1))
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash BLOB PRIMARY KEY,
    username TEXT NOT NULL REFERENCES accounts(username) ON DELETE CASCADE,
    expires_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS sessions_by_username ON sessions(username);
CREATE INDEX IF NOT EXISTS sessions_by_expiry ON sessions(expires_at);
CREATE TABLE IF NOT EXISTS login_attempts (
    username TEXT NOT NULL,
    attempted_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS attempts_by_time ON login_attempts(attempted_at);
CREATE TABLE IF NOT EXISTS audit_events (
    id INTEGER PRIMARY KEY,
    occurred_at INTEGER NOT NULL,
    action TEXT NOT NULL,
    outcome TEXT NOT NULL,
    employee_id TEXT,
    document_id TEXT,
    version_id TEXT
);
PRAGMA user_version = 1;
"""


@dataclass(frozen=True)
class Session:
    token: str
    employee_id: str
    expires_at: int


def _connect(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(path, timeout=5)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def _check_file(path: Path) -> None:
    details = path.lstat()
    if not stat.S_ISREG(details.st_mode) or stat.S_IMODE(details.st_mode) & 0o077:
        raise ValueError("Identity database must be a regular, owner-only file")


def initialize(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        _check_file(path)
    else:
        os.close(descriptor)
    with closing(_connect(path)) as db:
        if db.execute("PRAGMA user_version").fetchone()[0] not in (0, 1):
            raise ValueError("Unsupported identity database schema")
        db.executescript("BEGIN IMMEDIATE;\n" + _SCHEMA + "\nCOMMIT;")


def _token_digest(token: str | None) -> bytes | None:
    if token is None or not TOKEN_PATTERN.fullmatch(token):
        return None
    return hashlib.sha256(token.encode("ascii")).digest()


class IdentityStore:
    def __init__(self, path: Path, *, clock=time.time, ttl: int = SESSION_SECONDS, hasher=None):
        _check_file(path)
        self._path = path
        self._clock = clock
        self.ttl = ttl
        if not 1 <= ttl <= SESSION_SECONDS:
            raise ValueError("Session lifetime must be within the eight-hour limit")
        with closing(_connect(path)) as db:
            if db.execute("PRAGMA user_version").fetchone()[0] != 1:
                raise ValueError("Run the identity database initializer first")
        self._hasher = hasher if hasher is not None else PasswordHasher()
        self._dummy_hash = self._hasher.hash(secrets.token_urlsafe(32))
        self._hash_slots = BoundedSemaphore(2)

    def create_account(self, username: str, employee_id: str, password: str) -> None:
        if not re.fullmatch(USERNAME_PATTERN, username):
            raise ValueError("Use a lowercase username of 3 to 64 letters, digits, dots, underscores, or hyphens")
        if not MIN_PASSWORD_LENGTH <= len(password) <= MAX_PASSWORD_LENGTH:
            raise ValueError(f"Use a password of {MIN_PASSWORD_LENGTH} to {MAX_PASSWORD_LENGTH} characters")
        password_hash = self._hasher.hash(password)
        with closing(_connect(self._path)) as db, db:
            try:
                db.execute("INSERT INTO accounts (username, employee_id, password_hash) VALUES (?, ?, ?)",
                           (username, employee_id, password_hash))
            except sqlite3.IntegrityError:
                raise ValueError("That username or employee already has an account") from None
            self._audit(db, "account_created", "allowed", employee_id)

    def sign_in(self, username: str, password: str, previous_token: str | None = None) -> Session | None:
        if not self._hash_slots.acquire(blocking=False):
            self.audit("sign_in", "denied")
            return None
        try:
            return self._attempt_sign_in(username, password, previous_token)
        finally:
            self._hash_slots.release()

    def _attempt_sign_in(self, username: str, password: str, previous_token: str | None) -> Session | None:
        now = int(self._clock())
        with closing(_connect(self._path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM login_attempts WHERE attempted_at <= ?", (now - LOGIN_WINDOW,))
            total, account = db.execute(
                "SELECT COUNT(*), COUNT(CASE WHEN username = ? THEN 1 END) FROM login_attempts", (username,)
            ).fetchone()
            if total >= MAX_TOTAL_ATTEMPTS or account >= MAX_ACCOUNT_ATTEMPTS:
                self._audit(db, "sign_in", "throttled")
                return None
            db.execute("INSERT INTO login_attempts VALUES (?, ?)", (username, now))
            row = db.execute("SELECT password_hash FROM accounts WHERE username = ?", (username,)).fetchone()
        stored_hash = row["password_hash"] if row is not None else self._dummy_hash
        try:
            valid = self._hasher.verify(stored_hash, password)
        except (VerificationError, InvalidHashError, UnicodeError):
            valid = False
        now = int(self._clock())
        with closing(_connect(self._path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            account = db.execute("SELECT * FROM accounts WHERE username = ?", (username,)).fetchone()
            if not valid or account is None or not account["enabled"] or account["password_hash"] != stored_hash:
                self._audit(db, "sign_in", "denied")
                return None
            token = secrets.token_urlsafe(32)
            digest = _token_digest(token)
            expiry = now + self.ttl
            db.execute("DELETE FROM sessions WHERE expires_at <= ?", (now,))
            previous_digest = _token_digest(previous_token)
            if previous_digest is not None:
                db.execute("DELETE FROM sessions WHERE token_hash = ?", (previous_digest,))
            db.execute("INSERT INTO sessions VALUES (?, ?, ?)", (digest, username, expiry))
            self._audit(db, "sign_in", "allowed", account["employee_id"])
            return Session(token, account["employee_id"], expiry)

    def authenticate(self, token: str | None) -> str | None:
        digest = _token_digest(token)
        if digest is None:
            return None
        now = int(self._clock())
        with closing(_connect(self._path)) as db:
            row = db.execute(
                """SELECT accounts.employee_id FROM sessions JOIN accounts USING(username)
                   WHERE sessions.token_hash = ? AND sessions.expires_at > ? AND accounts.enabled = 1""",
                (digest, now),
            ).fetchone()
            return row["employee_id"] if row else None

    def sign_out(self, token: str, employee_id: str) -> None:
        with closing(_connect(self._path)) as db, db:
            db.execute("DELETE FROM sessions WHERE token_hash = ?", (_token_digest(token),))
            self._audit(db, "sign_out", "allowed", employee_id)

    def revoke(self, username: str, *, disable: bool = False) -> int:
        with closing(_connect(self._path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            account = db.execute("SELECT employee_id FROM accounts WHERE username = ?", (username,)).fetchone()
            if account is None:
                raise ValueError("Unknown account")
            if disable:
                db.execute("UPDATE accounts SET enabled = 0 WHERE username = ?", (username,))
            deleted = db.execute("DELETE FROM sessions WHERE username = ?", (username,)).rowcount
            self._audit(db, "account_disabled" if disable else "sessions_revoked", "allowed", account["employee_id"])
            return deleted

    def enable(self, username: str) -> None:
        with closing(_connect(self._path)) as db, db:
            updated = db.execute("UPDATE accounts SET enabled = 1 WHERE username = ? RETURNING employee_id",
                                 (username,)).fetchone()
            if updated is None:
                raise ValueError("Unknown account")
            self._audit(db, "account_enabled", "allowed", updated["employee_id"])

    def audit(self, action: str, outcome: str, employee_id: str | None = None,
              document_id: str | None = None, version_id: str | None = None) -> None:
        with closing(_connect(self._path)) as db, db:
            self._audit(db, action, outcome, employee_id, document_id, version_id)

    def _audit(self, db, action, outcome, employee_id=None, document_id=None, version_id=None) -> None:
        db.execute(
            """INSERT INTO audit_events (occurred_at, action, outcome, employee_id, document_id, version_id)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (int(self._clock()), action, outcome, employee_id, document_id, version_id),
        )

    def recent_audit(self, limit: int = 20) -> list[dict]:
        if not 1 <= limit <= 500:
            raise ValueError("Audit limit must be between 1 and 500")
        with closing(_connect(self._path)) as db:
            return [dict(row) for row in db.execute("SELECT * FROM audit_events ORDER BY id DESC LIMIT ?", (limit,))]
