"""A small SQLite cache, so MetaBrainz servers are not asked twice for the same data."""

import json
import os
import sqlite3
import time
from pathlib import Path

DAY = 24 * 60 * 60
MISSING = object()


def default_path():
    base = os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache"
    # Raise the number when the format of the cached values changes.
    return Path(base) / "musikrecommandation" / "cache-v1.sqlite"


class Cache:
    """Stores JSON values with an expiry date. Without a path it only lives in memory."""

    def __init__(self, path=None, refresh=False, clock=time.time):
        self.refresh = refresh
        self.clock = clock
        self._stored_this_run = set()
        if path:
            Path(path).parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.db = sqlite3.connect(path or ":memory:")
        with self.db:
            self.db.execute(
                "CREATE TABLE IF NOT EXISTS entries (kind TEXT, key TEXT, value TEXT, "
                "expires REAL, PRIMARY KEY (kind, key))"
            )
            self.db.execute("DELETE FROM entries WHERE expires <= ?", (self.clock(),))

    def get(self, kind, key, despite_refresh=False):
        """Return the cached value, or MISSING. A cached value can be None or empty."""
        if self.refresh and not despite_refresh and (kind, key) not in self._stored_this_run:
            return MISSING
        row = self.db.execute(
            "SELECT value FROM entries WHERE kind = ? AND key = ? AND expires > ?",
            (kind, key, self.clock()),
        ).fetchone()
        return json.loads(row[0]) if row else MISSING

    def put(self, kind, values, days, empty_days=3):
        """Save {key: value} right away. Empty values expire sooner, as data may still appear."""
        now = self.clock()
        with self.db:
            self.db.executemany(
                "INSERT OR REPLACE INTO entries VALUES (?, ?, ?, ?)",
                [
                    (kind, key, json.dumps(value), now + (days if value else empty_days) * DAY)
                    for key, value in values.items()
                ],
            )
        self._stored_this_run.update((kind, key) for key in values)
