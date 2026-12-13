"""SQLite connection manager for read-only dataset queries."""

import sqlite3
from typing import Dict
from config import DB_PATHS


class DatabasePool:
    """Maintains cached read-only SQLite connections for all dataset tables."""

    def __init__(self) -> None:
        self._conns: Dict[str, sqlite3.Connection] = {}

    def get(self, name: str) -> sqlite3.Connection:
        if name not in self._conns:
            path = DB_PATHS[name]
            uri = f"file:{path.as_posix()}?mode=ro"
            conn = sqlite3.connect(uri, uri=True, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            self._conns[name] = conn
        return self._conns[name]

    def close_all(self) -> None:
        for conn in self._conns.values():
            conn.close()
        self._conns.clear()
