"""A manual result is complete only after a durable import, including zero hits."""

import csv
import io
import json
import sqlite3
from contextlib import closing, contextmanager
from itertools import chain
from time import perf_counter
from uuid import uuid4

from .artifacts import Objects
from .catalog import audit
from .db import Database, encode, timestamp
from .inputs import parse_rows
from .ledger import Conflict, Lease, record_event, refresh
from .rules import indicator


def summary(row):
    size = row["query_count"]
    hits = row["hit_count"]
    return dict(
        id=row["id"],
        source=row["source"],
        query_count=size,
        hit_count=hits,
        hit_rate=hits / size if size and hits is not None else None,
        status="imported" if row["result_ref"] else "waiting",
    )


@contextmanager
def index(rows):
    """A disposable, paged index. Memory is independent of the number of IOC keys."""
    with closing(sqlite3.connect("")) as db:
        db.execute(
            "CREATE TABLE keys(ioc TEXT PRIMARY KEY, matched INTEGER DEFAULT 0) WITHOUT ROWID"
        )
        db.executemany(
            "INSERT OR IGNORE INTO keys(ioc) VALUES(?)",
            ((indicator(row.get("ioc")),) for row in rows),
        )
        yield db


class Handoffs:
    def __init__(self, db: Database):
        self.db = db
        self.store = Objects(db.root)

    def prepare(self, lease: Lease, source, raw, column):
        query = self.store.put({"ioc": row.get(column)} for row in self.store.rows(raw))
        with index(self.store.rows(query)) as db:
            size = db.execute("SELECT COUNT(*) FROM keys").fetchone()[0]
        with self.db.tx(write=True) as tx:
            lease.check(tx)
            tx.execute(
                """INSERT INTO packages(id,topic,day,source,query_ref,query_count)
                          VALUES(?,?,?,?,?,?) ON CONFLICT(topic,day,source) DO NOTHING""",
                (uuid4().hex, *lease.key, source, encode(query), size),
            )
            row = tx.get(
                "SELECT * FROM packages WHERE topic=? AND day=? AND source=?", (*lease.key, source)
            )
            if row["query_ref"] != encode(query):
                raise Conflict("original package differs")
            return summary(row)

    def list(self, topic, day):
        with self.db.tx() as tx:
            return [
                summary(row)
                for row in tx.all(
                    "SELECT * FROM packages WHERE topic=? AND day=? ORDER BY source", (topic, day)
                )
            ]

    def _find(self, pid, topic, day):
        with self.db.tx() as tx:
            row = tx.get(
                "SELECT * FROM packages WHERE id=? AND topic=? AND day=?", (pid, topic, day)
            )
            if not row:
                raise Conflict("package does not match topic and day")
            return row

    def download(self, pid, topic, day, *, actor="local"):
        try:
            ref = json.loads(self._find(pid, topic, day)["query_ref"])
            self.store.verify(ref)
        except Exception:
            with self.db.tx(write=True) as tx:
                audit(tx, "download", pid, actor, "failed")
            raise
        with self.db.tx(write=True) as tx:
            audit(tx, "download", pid, actor, "authorized")
        return self._csv(ref)

    def _csv(self, ref):
        yield b"ioc\r\n"
        buffer = io.StringIO(newline="")
        writer = csv.writer(buffer)
        for row in self.store.rows(ref):
            buffer.seek(0)
            buffer.truncate()
            writer.writerow([row["ioc"]])
            yield buffer.getvalue().encode()

    def rejected(self, pid, actor, reason):
        with self.db.tx(write=True) as tx:
            audit(tx, "import", pid, actor, reason)

    def attempts(self, pid):
        with self.db.tx() as tx:
            return tx.all(
                "SELECT * FROM audit WHERE event='import' AND target=? ORDER BY at_time", (pid,)
            )

    def submit(self, pid, topic, day, chunks, *, actor, fault=lambda _: None):
        start = perf_counter()
        attempt = uuid4().hex
        with self.db.tx(write=True) as tx:
            tx.execute(
                "INSERT INTO audit VALUES(?,?,?,?,?,?)",
                (attempt, "import", pid, actor, "started", timestamp()),
            )
        try:
            request = self._find(pid, topic, day)
            data = (chunk for chunk in chunks if chunk)
            first = next(data, None)
            rows = () if first is None else parse_rows(chain([first], data), "jsonl")
            with index(self.store.rows(json.loads(request["query_ref"]))) as lookup:

                def validated():
                    for row in rows:
                        key = indicator(row.get("ioc"))
                        lookup.execute("UPDATE keys SET matched=1 WHERE ioc=?", (key,))
                        yield row

                result = self.store.put(validated())
                hits = lookup.execute("SELECT count(*) FROM keys WHERE matched=1").fetchone()[0]

            with self.db.tx(write=True) as tx:
                current = tx.get("SELECT * FROM packages WHERE id=?", (pid,))
                if current["result_ref"]:
                    if encode(result) != current["result_ref"]:
                        raise Conflict("different result already imported")
                    outcome = "replayed"
                else:
                    if (
                        tx.get("SELECT state FROM windows WHERE topic=? AND day=?", (topic, day))[
                            "state"
                        ]
                        == "published"
                    ):
                        raise Conflict("window already published")
                    tx.execute(
                        "UPDATE packages SET result_ref=?,hit_count=?,imported_at=? WHERE id=?",
                        (encode(result), hits, timestamp(), pid),
                    )
                    tx.execute(
                        "INSERT INTO steps VALUES(?,?,?,?,?)",
                        (topic, day, current["source"], encode(result), timestamp()),
                    )
                    refresh(tx, topic, day)
                    record_event(
                        tx,
                        (topic, day),
                        current["source"],
                        current["query_count"],
                        result["count"],
                        "completed",
                        round(1000 * (perf_counter() - start)),
                    )
                    outcome = "accepted"
                tx.execute("UPDATE audit SET outcome=? WHERE id=?", (outcome, attempt))
                response = summary(tx.get("SELECT * FROM packages WHERE id=?", (pid,)))
                fault("before_import_commit")
        except Exception:
            with self.db.tx(write=True) as tx:
                tx.execute(
                    "UPDATE audit SET outcome='failed' WHERE id=? AND outcome='started'", (attempt,)
                )
            raise
        fault("after_import_commit")
        return response
