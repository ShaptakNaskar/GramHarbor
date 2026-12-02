import json
import sqlite3
import time
from dataclasses import asdict

from ..config import UserError, private_path
from .base import Content


SCHEMA = """
CREATE TABLE IF NOT EXISTS content_item (
    source TEXT NOT NULL, kind TEXT NOT NULL, fingerprint TEXT NOT NULL,
    category TEXT NOT NULL, difficulty TEXT NOT NULL, body TEXT NOT NULL,
    PRIMARY KEY(source, kind, fingerprint)
);
CREATE INDEX IF NOT EXISTS content_filters ON content_item(source, kind, category, difficulty);
CREATE TABLE IF NOT EXISTS content_seen (
    kind TEXT NOT NULL, fingerprint TEXT NOT NULL, seen_at REAL NOT NULL, PRIMARY KEY(kind, fingerprint)
);
CREATE TABLE IF NOT EXISTS provider_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS provider_rate (source TEXT PRIMARY KEY, next_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS lookup_cache (
    source TEXT NOT NULL, query TEXT NOT NULL, expires_at REAL NOT NULL, body TEXT NOT NULL,
    PRIMARY KEY(source, query)
);
"""


class Cache:
    def __init__(self, path):
        for suffix in ("", "-wal", "-shm", "-journal"):
            private_path(path.with_name(path.name + suffix))
        self.db = sqlite3.connect(path, timeout=5)
        self.db.execute("PRAGMA journal_mode=WAL")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            version = self.db.execute("PRAGMA user_version").fetchone()[0]
            if version == 1:
                self.db.execute("ALTER TABLE content_seen ADD COLUMN seen_at REAL NOT NULL DEFAULT 0")
                self.db.execute("UPDATE content_seen SET seen_at=?", (time.time(),))
                self.db.execute("PRAGMA user_version=2")
        if version not in {0, 1, 2}:
            self.db.close()
            raise UserError("Content cache version is unsupported.")
        self.db.executescript("BEGIN IMMEDIATE;" + SCHEMA + "PRAGMA user_version=2;COMMIT;")

    def close(self):
        self.db.close()

    def meta(self, key, default=None):
        row = self.db.execute("SELECT value FROM provider_meta WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def set_meta(self, key, value):
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO provider_meta VALUES (?,?)", (key, json.dumps(value)))

    def reserve(self, source, now, interval):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self.db.execute("SELECT next_at FROM provider_rate WHERE source=?", (source,)).fetchone()
            if row and row[0] > now:
                return row[0] - now
            self.db.execute("INSERT OR REPLACE INTO provider_rate VALUES (?,?)", (source, now + interval))
        return 0

    def cooldown(self, source, timestamp):
        with self.db:
            self.db.execute(
                "INSERT INTO provider_rate VALUES (?,?) ON CONFLICT(source) "
                "DO UPDATE SET next_at=max(next_at, excluded.next_at)",
                (source, timestamp),
            )

    def delay(self, source):
        row = self.db.execute("SELECT next_at FROM provider_rate WHERE source=?", (source,)).fetchone()
        return max(0, row[0] - time.time()) if row else 0

    def put(self, entries):
        with self.db:
            self.db.executemany("INSERT OR IGNORE INTO content_item VALUES (?,?,?,?,?,?)", (
                (item.source, item.kind, item.fingerprint, item.category, item.difficulty,
                 json.dumps(asdict(item), ensure_ascii=False))
                for item in entries if item.cacheable
            ))

    def mark(self, item):
        with self.db:
            return bool(self.db.execute(
                "INSERT OR IGNORE INTO content_seen VALUES (?,?,?)",
                (item.kind, item.fingerprint, time.time()),
            ).rowcount)

    @staticmethod
    def filters(source, kind, category="", difficulty=""):
        where = ["i.source=?", "i.kind=?"]
        args = [source, kind]
        if category:
            where.append("i.category=?")
            args.append(category)
        if difficulty:
            where.append("i.difficulty=?")
            args.append(difficulty)
        return where, args

    def take(self, source, kind, category="", difficulty="", *, repeat_after=None):
        where, args = self.filters(source, kind, category, difficulty)
        if repeat_after is None:
            where.append("s.fingerprint IS NULL")
            order = "random()"
        else:
            where.extend(["s.fingerprint IS NOT NULL", "s.seen_at<=?"])
            args.append(time.time() - repeat_after)
            order = "s.seen_at ASC, random()"
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self.db.execute(
                "SELECT i.fingerprint, i.body FROM content_item i LEFT JOIN content_seen s "
                "ON i.kind=s.kind AND i.fingerprint=s.fingerprint WHERE " + " AND ".join(where)
                + " ORDER BY " + order + " LIMIT 1", args
            ).fetchone()
            if row:
                self.db.execute("INSERT OR REPLACE INTO content_seen VALUES (?,?,?)",
                                (kind, row[0], time.time()))
                data = json.loads(row[1])
                data["values"] = tuple(data["values"])
                return Content(**data)
        return None

    def count(self, source):
        return self.db.execute("SELECT COUNT(*) FROM content_item WHERE source=?", (source,)).fetchone()[0]

    def remaining(self, source, kind, category="", difficulty=""):
        where, args = self.filters(source, kind, category, difficulty)
        return self.db.execute(
            "SELECT COUNT(*) FROM content_item i LEFT JOIN content_seen s "
            "ON i.kind=s.kind AND i.fingerprint=s.fingerprint WHERE "
            + " AND ".join(where + ["s.fingerprint IS NULL"]), args,
        ).fetchone()[0]

    def label_words(self, labels):
        with self.db:
            rows = self.db.execute(
                "SELECT fingerprint, body FROM content_item WHERE source='scowl' AND kind='word'"
            ).fetchall()
            for fingerprint, body in rows:
                data = json.loads(body)
                category = labels.get(data["text"], "")
                if category:
                    data["category"] = category
                    if "WordNet" not in data["credit"]:
                        data["credit"] += " · WordNet 3.0, Princeton University"
                    self.db.execute(
                        "UPDATE content_item SET category=?, body=? "
                        "WHERE source='scowl' AND kind='word' AND fingerprint=?",
                        (category, json.dumps(data, ensure_ascii=False), fingerprint),
                    )

    def lookup(self, source, query):
        row = self.db.execute(
            "SELECT body FROM lookup_cache WHERE source=? AND query=? AND expires_at>?",
            (source, query, time.time()),
        ).fetchone()
        return json.loads(row[0]) if row else None

    def save_lookup(self, source, query, body, ttl):
        with self.db:
            self.db.execute("DELETE FROM lookup_cache WHERE expires_at<=?", (time.time(),))
            self.db.execute("INSERT OR REPLACE INTO lookup_cache VALUES (?,?,?,?)",
                            (source, query, time.time() + ttl, json.dumps(body, ensure_ascii=False)))
