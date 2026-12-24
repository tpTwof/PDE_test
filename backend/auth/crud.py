"""Local account credentials. Role assignment stays outside this store."""

import sqlite3
from contextlib import closing
from functools import lru_cache

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError

from backend import config
from backend.config.paths import database_dir

hasher = PasswordHasher()


def connect():
    directory = database_dir(config.DATA)
    directory.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(directory / "accounts.sqlite")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS accounts ("
        "username TEXT PRIMARY KEY COLLATE NOCASE, password_hash TEXT NOT NULL, "
        "created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"
    )
    return closing(conn)


def create(username: str, password: str) -> bool:
    digest = hasher.hash(password)
    with connect() as db, db:
        result = db.execute(
            "INSERT INTO accounts(username,password_hash) VALUES(?,?) "
            "ON CONFLICT(username) DO NOTHING",
            (username, digest),
        )
        return result.rowcount == 1


@lru_cache(maxsize=1)
def dummy_hash():
    return hasher.hash("unregistered")


def verify(username: str, password: str) -> bool:
    with connect() as db:
        row = db.execute(
            "SELECT password_hash FROM accounts WHERE username=?", (username,)
        ).fetchone()
    try:
        valid = hasher.verify(row[0] if row else dummy_hash(), password)
    except VerifyMismatchError:
        return False
    return row is not None and valid
