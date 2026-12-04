"""SQLite user database for VisionQ authentication.

Schema:
    users(id, username, hashed_password, role, created_at)

Roles: 'admin' (everything, incl. user management) | 'user' (only its `permissions`).
Legacy role 'customer' behaves like 'user'.

On first startup one account is seeded:  admin / villapro-2026
Further accounts are created by an admin in Settings → Users.
"""
from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from typing import Optional

import bcrypt as _bcrypt


def _hash_password(plain: str) -> str:
    return _bcrypt.hashpw(plain.encode(), _bcrypt.gensalt()).decode()


def _check_password(plain: str, hashed: str) -> bool:
    return _bcrypt.checkpw(plain.encode(), hashed.encode())

DB_PATH = Path(os.environ.get("VISIONQ_DATA", str(Path.home()))) / "config" / "visionq_users.db"

_DEFAULT_USERS = [
    ("admin", "villapro-2026", "admin"),
]
# What the old fixed 'customer' account could do — default for rows created before permissions existed.
_LEGACY_PERMS = '["detection_view", "detection_control"]'


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_PATH), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = _connect()
    conn.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id               INTEGER PRIMARY KEY AUTOINCREMENT,
            username         TEXT    NOT NULL UNIQUE,
            hashed_password  TEXT    NOT NULL,
            role             TEXT    NOT NULL DEFAULT 'customer',
            created_at       TEXT    NOT NULL DEFAULT (datetime('now'))
        )
    """)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(users)")}
    if "permissions" not in cols:
        conn.execute(f"ALTER TABLE users ADD COLUMN permissions TEXT NOT NULL DEFAULT '{_LEGACY_PERMS}'")
    conn.commit()

    # Seed default users if table is empty
    count = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    if count == 0:
        for username, password, role in _DEFAULT_USERS:
            hashed = _hash_password(password)
            conn.execute(
                "INSERT INTO users (username, hashed_password, role) VALUES (?, ?, ?)",
                (username, hashed, role),
            )
        conn.commit()
    conn.close()


def get_user(username: str) -> Optional[dict]:
    conn = _connect()
    row = conn.execute(
        "SELECT id, username, hashed_password, role, permissions FROM users WHERE username = ?",
        (username,),
    ).fetchone()
    conn.close()
    return _row(row) if row else None


def _row(row) -> dict:
    d = dict(row)
    d["permissions"] = json.loads(d.get("permissions") or "[]")
    return d


def verify_password(plain: str, hashed: str) -> bool:
    return _check_password(plain, hashed)


def update_password(username: str, new_password: str) -> bool:
    conn = _connect()
    hashed = _hash_password(new_password)
    cur = conn.execute(
        "UPDATE users SET hashed_password = ? WHERE username = ?",
        (hashed, username),
    )
    conn.commit()
    conn.close()
    return cur.rowcount > 0


def list_users() -> list[dict]:
    conn = _connect()
    rows = conn.execute("SELECT id, username, role, permissions, created_at FROM users ORDER BY id").fetchall()
    conn.close()
    return [_row(r) for r in rows]


def create_user(username: str, password: str, role: str, permissions: list[str]) -> None:
    """Raises sqlite3.IntegrityError if the username exists."""
    conn = _connect()
    try:
        conn.execute(
            "INSERT INTO users (username, hashed_password, role, permissions) VALUES (?, ?, ?, ?)",
            (username, _hash_password(password), role, json.dumps(permissions)),
        )
        conn.commit()
    finally:
        conn.close()


def update_user(username: str, role: Optional[str] = None, permissions: Optional[list[str]] = None) -> None:
    conn = _connect()
    if role is not None:
        conn.execute("UPDATE users SET role = ? WHERE username = ?", (role, username))
    if permissions is not None:
        conn.execute("UPDATE users SET permissions = ? WHERE username = ?", (json.dumps(permissions), username))
    conn.commit()
    conn.close()


def delete_user(username: str) -> None:
    conn = _connect()
    conn.execute("DELETE FROM users WHERE username = ?", (username,))
    conn.commit()
    conn.close()


def count_admins() -> int:
    conn = _connect()
    n = conn.execute("SELECT COUNT(*) FROM users WHERE role = 'admin'").fetchone()[0]
    conn.close()
    return n
