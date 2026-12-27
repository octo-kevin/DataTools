"""Small metadata transactions, independent connections and a common DB-API surface."""

import json
import re
import sqlite3
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path

import psycopg
from psycopg.rows import dict_row


def encode(value):
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":")
    )


def timestamp():
    return datetime.now(UTC).isoformat(timespec="milliseconds")


SCHEMA = """
CREATE TABLE IF NOT EXISTS sources (
    name TEXT PRIMARY KEY, kind TEXT NOT NULL, config TEXT NOT NULL, enabled INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS windows (
    topic TEXT NOT NULL, day TEXT NOT NULL, title TEXT NOT NULL, definition TEXT NOT NULL,
    required TEXT NOT NULL, missing TEXT NOT NULL, output TEXT NOT NULL,
    state TEXT NOT NULL, error TEXT, attempt INTEGER NOT NULL DEFAULT 0,
    token TEXT, expires DOUBLE PRECISION, updated_at TEXT NOT NULL,
    PRIMARY KEY(topic,day)
);
CREATE TABLE IF NOT EXISTS task_events (
    topic TEXT NOT NULL, day TEXT NOT NULL, seq INTEGER NOT NULL, attempt INTEGER NOT NULL,
    stage TEXT NOT NULL, inputs INTEGER NOT NULL, outputs INTEGER NOT NULL, outcome TEXT NOT NULL,
    elapsed_ms INTEGER NOT NULL, at_time TEXT NOT NULL, PRIMARY KEY(topic,day,seq),
    FOREIGN KEY(topic,day) REFERENCES windows(topic,day)
);
CREATE TABLE IF NOT EXISTS audit (
    id TEXT PRIMARY KEY, event TEXT NOT NULL, target TEXT NOT NULL, actor TEXT NOT NULL,
    outcome TEXT NOT NULL, at_time TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS audit_target ON audit(target, at_time);
CREATE TABLE IF NOT EXISTS drafts (
    id TEXT PRIMARY KEY, topic TEXT NOT NULL, day TEXT NOT NULL, artifacts TEXT NOT NULL,
    archive TEXT NOT NULL, written INTEGER NOT NULL, UNIQUE(topic,day),
    FOREIGN KEY(topic,day) REFERENCES windows(topic,day)
);
CREATE TABLE IF NOT EXISTS details (
    batch TEXT NOT NULL REFERENCES drafts(id), identity TEXT NOT NULL,
    position INTEGER NOT NULL, record TEXT NOT NULL, PRIMARY KEY(batch,identity),
    UNIQUE(batch,position)
);
CREATE TABLE IF NOT EXISTS published (
    topic TEXT NOT NULL, day TEXT NOT NULL, batch TEXT NOT NULL UNIQUE REFERENCES drafts(id),
    published_at TEXT NOT NULL, PRIMARY KEY(topic,day)
);
CREATE TABLE IF NOT EXISTS outbox (
    uid TEXT PRIMARY KEY, batch TEXT NOT NULL REFERENCES published(batch),
    rule TEXT NOT NULL, ioc TEXT NOT NULL, status TEXT NOT NULL, attempts INTEGER NOT NULL,
    changed_at TEXT NOT NULL, UNIQUE(batch,rule,ioc)
);
CREATE TABLE IF NOT EXISTS candidates (
    batch TEXT NOT NULL REFERENCES drafts(id), rule TEXT NOT NULL, ioc TEXT NOT NULL,
    uid TEXT NOT NULL, PRIMARY KEY(batch,rule,ioc)
);
CREATE TABLE IF NOT EXISTS packages (
    id TEXT PRIMARY KEY, topic TEXT NOT NULL, day TEXT NOT NULL, source TEXT NOT NULL,
    query_ref TEXT NOT NULL, query_count INTEGER NOT NULL, result_ref TEXT,
    hit_count INTEGER, imported_at TEXT,
    UNIQUE(topic,day,source),
    FOREIGN KEY(topic,day) REFERENCES windows(topic,day)
);
CREATE TABLE IF NOT EXISTS steps (
    topic TEXT NOT NULL, day TEXT NOT NULL, name TEXT NOT NULL,
    artifact TEXT NOT NULL, completed_at TEXT NOT NULL,
    PRIMARY KEY(topic,day,name),
    FOREIGN KEY(topic,day) REFERENCES windows(topic,day)
);
"""


class Session:
    def __init__(self, conn, pg):
        self.conn, self.pg = conn, pg

    def _sql(self, sql):
        return sql.replace("?", "%s") if self.pg else sql

    def execute(self, sql, params=()):
        return self.conn.execute(self._sql(sql), params)

    def many(self, sql, rows):
        with closing(self.conn.cursor()) as cur:
            cur.executemany(self._sql(sql), rows)

    def stream(self, sql, params=()):
        cursor = self.conn.cursor(name="datatools_read") if self.pg else self.conn.cursor()
        with closing(cursor):
            cursor.execute(self._sql(sql), params)
            yield from cursor

    def get(self, sql, params=()):
        row = self.execute(sql, params).fetchone()
        return dict(row) if row is not None else None

    def all(self, sql, params=()):
        return [dict(r) for r in self.execute(sql, params)]


class Database:
    def __init__(self, root: Path, *, dsn=None, schema="datatools"):
        self.root = Path(root).resolve()
        self.root.mkdir(exist_ok=True, parents=True, mode=0o700)
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", schema):
            raise ValueError("invalid database schema")
        self.dsn = dsn
        self.schema = schema
        with self.tx(write=True, setup=True) as tx:
            for sql in SCHEMA.split(";"):
                if sql.strip():
                    tx.execute(sql)

    @contextmanager
    def tx(self, *, write=False, setup=False):
        if self.dsn:
            conn = psycopg.connect(self.dsn, row_factory=dict_row, connect_timeout=8)
        else:
            conn = sqlite3.connect(self.root / "state.sqlite3", timeout=15)
        with closing(conn):
            tx = Session(conn, bool(self.dsn))
            if self.dsn:
                if write:
                    # One short metadata writer per schema. Network and file I/O stay outside.
                    tx.execute("SELECT pg_advisory_xact_lock(hashtext(?))", (self.schema,))
                else:
                    tx.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                if setup:
                    tx.execute(f'CREATE SCHEMA IF NOT EXISTS "{self.schema}"')
                tx.execute(f'SET LOCAL search_path TO "{self.schema}"')
            else:
                conn.row_factory = sqlite3.Row
                tx.execute("PRAGMA foreign_keys=ON")
                if setup:
                    tx.execute("PRAGMA journal_mode=WAL")
                tx.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            try:
                yield tx
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
