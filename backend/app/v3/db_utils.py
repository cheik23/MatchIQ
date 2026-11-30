"""Connexion SQLite partagée par les scripts 3.0 (row_factory homogène)."""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def connect(db_path: str | Path):
    path = Path(db_path).expanduser()
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    try:
        yield conn
    finally:
        conn.close()
