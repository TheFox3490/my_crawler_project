"""
Users, login and conversation ownership for the HTTP API.

Users live in the agent's SQLite database (AGENT_DB_PATH) with scrypt password hashes; there is no sign-up
endpoint, so only people added here can spend money on the model:

    python -m agents.incident_agent.auth add-user alice        # asks for the password
    python -m agents.incident_agent.auth passwd alice
    python -m agents.incident_agent.auth delete-user alice
    python -m agents.incident_agent.auth list-users
    python -m agents.incident_agent.auth spend                 # what each user spent per day (spend.py)

Every conversation belongs to the user who started it; the API hides other users' conversations.
"""
from __future__ import annotations

import getpass
import os
import sqlite3
import sys
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timezone
from functools import lru_cache, wraps
from pathlib import Path
from typing import Callable

from werkzeug.security import check_password_hash, generate_password_hash

MIN_PASSWORD_LENGTH = 8


class UserDB:
    def __init__(self, path: str) -> None:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.execute("PRAGMA busy_timeout=5000")  # the agent writes checkpoints to the same file
        self._lock = threading.Lock()
        with self._lock, self._conn:
            self._conn.execute("CREATE TABLE IF NOT EXISTS users (username TEXT PRIMARY KEY, "
                               "password_hash TEXT NOT NULL, created_at TEXT NOT NULL)")
            self._conn.execute("CREATE TABLE IF NOT EXISTS thread_owners (thread_id TEXT PRIMARY KEY, "
                               "username TEXT NOT NULL, created_at TEXT NOT NULL)")
            self._conn.execute("CREATE TABLE IF NOT EXISTS spend (username TEXT NOT NULL, day TEXT NOT NULL, "
                               "rub REAL NOT NULL DEFAULT 0, questions INTEGER NOT NULL DEFAULT 0, "
                               "PRIMARY KEY (username, day))")

    def _now(self) -> str:
        return datetime.now(timezone.utc).isoformat()

    def set_password(self, username: str, password: str) -> None:
        if len(password) < MIN_PASSWORD_LENGTH:
            raise ValueError(f"password must be at least {MIN_PASSWORD_LENGTH} characters")
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO users VALUES (?, ?, ?) ON CONFLICT(username) DO UPDATE SET password_hash = excluded.password_hash",
                (username, generate_password_hash(password), self._now()))

    def delete_user(self, username: str) -> bool:
        with self._lock, self._conn:
            return self._conn.execute("DELETE FROM users WHERE username = ?", (username,)).rowcount > 0

    def users(self) -> list[tuple[str, str]]:
        with self._lock:
            return self._conn.execute("SELECT username, created_at FROM users ORDER BY username").fetchall()

    def exists(self, username: str) -> bool:
        with self._lock:
            return self._conn.execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone() is not None

    def check(self, username: str, password: str) -> bool:
        with self._lock:
            row = self._conn.execute("SELECT password_hash FROM users WHERE username = ?", (username,)).fetchone()
        if row is None:
            generate_password_hash(password)  # same time as a wrong password, so usernames cannot be probed
            return False
        return check_password_hash(row[0], password)

    def thread_owner(self, thread_id: str) -> str | None:
        with self._lock:
            row = self._conn.execute("SELECT username FROM thread_owners WHERE thread_id = ?", (thread_id,)).fetchone()
        return row[0] if row else None

    def claim_thread(self, thread_id: str, username: str) -> bool:
        """Give an unowned conversation to `username`; True if it is (now) theirs."""
        with self._lock, self._conn:
            self._conn.execute("INSERT OR IGNORE INTO thread_owners VALUES (?, ?, ?)", (thread_id, username, self._now()))
            row = self._conn.execute("SELECT username FROM thread_owners WHERE thread_id = ?", (thread_id,)).fetchone()
        return row[0] == username

    @staticmethod
    def _today() -> str:
        return datetime.now(timezone.utc).date().isoformat()

    def add_spend(self, username: str, rub: float) -> None:
        """One more question and its cost for today (UTC)."""
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO spend VALUES (?, ?, ?, 1) ON CONFLICT(username, day) "
                "DO UPDATE SET rub = rub + excluded.rub, questions = questions + 1",
                (username, self._today(), rub))

    def spent_today(self, username: str) -> tuple[float, int]:
        with self._lock:
            row = self._conn.execute("SELECT rub, questions FROM spend WHERE username = ? AND day = ?",
                                     (username, self._today())).fetchone()
        return (row[0], row[1]) if row else (0.0, 0)

    def spend_report(self, days: int = 7) -> list[tuple[str, str, float, int]]:
        with self._lock:
            return self._conn.execute("SELECT day, username, rub, questions FROM spend ORDER BY day DESC, username "
                                      "LIMIT ?", (days * 100,)).fetchall()

    def threads_of(self, username: str) -> set[str]:
        with self._lock:
            return {r[0] for r in self._conn.execute("SELECT thread_id FROM thread_owners WHERE username = ?", (username,))}


@lru_cache(maxsize=1)
def get_user_db() -> UserDB:
    # the same file as the agent's checkpoints (agent.AGENT_DB_PATH), read here so the CLI does not load the agent
    return UserDB(os.getenv("AGENT_DB_PATH", "data/agent.sqlite"))


class LoginLimiter:
    """At most `limit` failed logins per client address within `window` seconds."""

    def __init__(self, limit: int = 10, window: float = 15 * 60) -> None:
        self.limit, self.window = limit, window
        self._failures: dict[str, deque] = defaultdict(deque)
        self._lock = threading.Lock()

    def _prune(self, key: str, now: float) -> deque:
        q = self._failures[key]
        while q and now - q[0] > self.window:
            q.popleft()
        return q

    def blocked(self, key: str) -> bool:
        with self._lock:
            return len(self._prune(key, time.monotonic())) >= self.limit

    def failed(self, key: str) -> None:
        with self._lock:
            self._prune(key, time.monotonic()).append(time.monotonic())

    def succeeded(self, key: str) -> None:
        with self._lock:
            self._failures.pop(key, None)


def login_required(view: Callable) -> Callable:
    """The signed-in user (session cookie, or HTTP Basic for scripts) goes to flask.g.user; otherwise 401."""
    from flask import g, request, session

    @wraps(view)
    def wrapper(*args, **kwargs):
        username = session.get("user")
        if username and not get_user_db().exists(username):
            session.clear()  # the user was deleted
            username = None
        if not username and request.authorization and request.authorization.type == "basic":
            creds = request.authorization
            if creds.username and get_user_db().check(creds.username, creds.password or ""):
                username = creds.username
        if not username:
            return {"error": "authentication required"}, 401
        g.user = username
        return view(*args, **kwargs)

    return wrapper


def _cli() -> None:
    from dotenv import load_dotenv

    load_dotenv()
    usage = "usage: python -m agents.incident_agent.auth add-user|passwd|delete-user <name> | list-users | spend"
    if len(sys.argv) < 2:
        sys.exit(usage)
    command, db = sys.argv[1], get_user_db()
    if command == "list-users":
        for name, created in db.users():
            print(f"{name}  (since {created[:10]})")
        return
    if command == "spend":
        for day, name, rub, questions in db.spend_report():
            print(f"{day}  {name:20} {rub:8.2f} RUB  {questions:4} questions")
        return
    if len(sys.argv) != 3:
        sys.exit(usage)
    name = sys.argv[2]
    if command in ("add-user", "passwd"):
        if command == "add-user" and db.exists(name):
            sys.exit(f"user {name!r} exists; use passwd to change the password")
        if command == "passwd" and not db.exists(name):
            sys.exit(f"no user {name!r}")
        password = getpass.getpass(f"password for {name}: ")
        if password != getpass.getpass("repeat: "):
            sys.exit("passwords differ")
        try:
            db.set_password(name, password)
        except ValueError as e:
            sys.exit(str(e))
        print(f"{'added' if command == 'add-user' else 'changed password of'} {name}")
    elif command == "delete-user":
        print(f"deleted {name}" if db.delete_user(name) else f"no user {name!r}")
    else:
        sys.exit(usage)


if __name__ == "__main__":
    _cli()
