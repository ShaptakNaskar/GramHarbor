import json
import sqlite3
import time
from pathlib import Path
from uuid import uuid4

from .config import UserError, private_path


FINAL = ("completed", "failed", "cancelled")
SCHEMA = """
CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE seen (chat INTEGER, message INTEGER, seen_at INTEGER, PRIMARY KEY(chat, message));
CREATE TABLE tasks (
    id TEXT PRIMARY KEY, kind TEXT NOT NULL, status TEXT NOT NULL,
    data TEXT NOT NULL, created REAL NOT NULL, updated REAL NOT NULL
);
CREATE INDEX task_status ON tasks(status, created);
"""


class Database:
    def __init__(self, path: Path):
        private_path(path)
        self.connection = sqlite3.connect(path)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA journal_mode=WAL")
        self.connection.execute("PRAGMA synchronous=FULL")
        version = self.connection.execute("PRAGMA user_version").fetchone()[0]
        if version == 0:
            self.connection.executescript("BEGIN;" + SCHEMA + "PRAGMA user_version=1; COMMIT;")
        elif version != 1:
            raise UserError("Database schema is newer than this application.")
        with self.connection:
            self.connection.execute("UPDATE tasks SET status='queued' WHERE status='controlling'")

    def get(self, key, default=None):
        row = self.connection.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def set(self, key, value):
        with self.connection:
            self.connection.execute("INSERT OR REPLACE INTO settings VALUES (?,?)",
                                    (key, json.dumps(value)))

    def delete(self, key):
        with self.connection:
            self.connection.execute("DELETE FROM settings WHERE key=?", (key,))

    def claim(self, chat, message):
        now = int(time.time())
        with self.connection:
            self.connection.execute("DELETE FROM seen WHERE seen_at<?", (now - 7 * 86400,))
            return bool(self.connection.execute("INSERT OR IGNORE INTO seen VALUES (?,?,?)",
                                               (chat, message, now)).rowcount)

    def create(self, kind, **data):
        task_id, now = uuid4().hex[:12], time.time()
        with self.connection:
            self.connection.execute("INSERT INTO tasks VALUES (?,?,?,?,?,?)",
                                    (task_id, kind, "queued", json.dumps(data), now, now))
        return self.task(task_id)

    @staticmethod
    def decode(row):
        task = dict(row)
        task["data"] = json.loads(task["data"])
        return task

    def task(self, task_id):
        row = self.connection.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        if row is None:
            raise UserError("Unknown task ID.")
        return self.decode(row)

    def update(self, task_id, status=None, **fields):
        task = self.task(task_id)
        data = task["data"] | fields
        now = time.time()
        previous = task["status"]
        if status and status != previous:
            started = data.get("stage_started")
            if started is None and previous == "queued":
                started = task["created"]
            if started is not None and previous not in FINAL:
                durations = data.get("stage_seconds", {})
                durations[previous] = durations.get(previous, 0) + max(0, now - started)
                data["stage_seconds"] = durations
            data["stage_started"] = now
        with self.connection:
            self.connection.execute("UPDATE tasks SET status=?,data=?,updated=? WHERE id=?",
                                    (status or previous, json.dumps(data), now, task_id))
        return self.task(task_id)

    def tasks(self, active=False, limit=20, offset=0):
        where = "WHERE status NOT IN ('completed','failed','cancelled')" if active else ""
        order = "ASC" if active else "DESC"
        rows = self.connection.execute(
            f"SELECT * FROM tasks {where} ORDER BY created {order} LIMIT ? OFFSET ?", (limit, offset)
        )
        return [self.decode(row) for row in rows]
