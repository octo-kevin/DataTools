"""Staged, restartable writes and a transactional publication boundary."""

import hashlib
import json
import os
import sqlite3
import tempfile
from contextlib import closing
from itertools import batched, islice
from pathlib import Path
from uuid import uuid4

import duckdb

from .artifacts import Objects
from .db import Database, encode, timestamp
from .ledger import Conflict, Lease, Ledger


def _archive(store: Objects, ref):
    with tempfile.TemporaryDirectory(dir=store.path) as folder:
        path = Path(folder) / "detail.parquet"
        with duckdb.connect(config={"threads": 1, "memory_limit": "128MB"}) as conn:
            result = conn.execute(
                """
            COPY (
                SELECT * FROM read_json($input_file,format='newline_delimited',
                    columns={id:'VARCHAR',ioc:'VARCHAR',labels:'VARCHAR[]',alerts:'VARCHAR[]',
                             source:'VARCHAR',line:'BIGINT',fields:'JSON'})
            ) TO $output_file (FORMAT PARQUET,COMPRESSION ZSTD)
            """,
                {"input_file": str(store.file(ref)), "output_file": str(path)},
            ).fetchone()
            if result[0] != ref["count"]:
                raise Conflict("archive row count mismatch")
        with path.open("rb") as file:
            os.fsync(file.fileno())
            digest = hashlib.file_digest(file, "sha256").hexdigest()
        return store.install(path, digest, result[0], "parquet")


class Publisher:
    def __init__(self, db: Database):
        self.db = db
        self.store = Objects(db.root)
        self.ledger = Ledger(db)

    def _draft(self, ticket, refs, ref, fault):
        with self.db.tx() as tx:
            draft = tx.get("SELECT * FROM drafts WHERE topic=? AND day=?", ticket.key)
        if not draft:
            archive = _archive(self.store, ref)
            fault("after_archive")
            with self.db.tx(write=True) as tx:
                ticket.check(tx)
                tx.execute(
                    """INSERT INTO drafts VALUES(?,?,?,?,?,0)
                            ON CONFLICT(topic,day) DO NOTHING""",
                    (uuid4().hex, *ticket.key, encode(refs), encode(archive)),
                )
                draft = tx.get("SELECT * FROM drafts WHERE topic=? AND day=?", ticket.key)
        if draft["artifacts"] != encode(refs):
            raise Conflict("inputs changed after staging")
        self.store.verify(json.loads(draft["archive"]))
        return draft

    def stage(self, ticket: Lease, *, batch_size=512, fault=lambda _: None):
        with self.db.tx() as tx:
            window = ticket.check(tx)
            if window["state"] != "ready":
                raise Conflict("required input or output missing")
        refs = self.ledger.steps(*ticket.key)
        for artifact in refs.values():
            self.store.verify(artifact)
        ref = refs[window["output"]]
        draft = self._draft(ticket, refs, ref, fault)
        batch = draft["id"]
        written = draft["written"]
        remaining = islice(self.store.rows(ref), written, None)
        for chunk in batched(remaining, batch_size):
            with self.db.tx(write=True) as tx:
                ticket.check(tx)
                tx.many(
                    "INSERT INTO details VALUES(?,?,?,?)",
                    ((batch, row["id"], i, encode(row)) for i, row in enumerate(chunk, written)),
                )
                tx.many(
                    """INSERT INTO candidates VALUES(?,?,?,?)
                           ON CONFLICT(batch,rule,ioc) DO NOTHING""",
                    (
                        (batch, rule, row["ioc"], uuid4().hex)
                        for row in chunk
                        for rule in row["alerts"]
                    ),
                )
                # The checkpoint and all effects of this chunk must commit together.
                updated = tx.execute(
                    "UPDATE drafts SET written=written+? WHERE id=? AND written=?",
                    (len(chunk), batch, written),
                )
                if updated.rowcount != 1:
                    raise Conflict("concurrent stage")
                fault("before_batch_commit")
            fault("after_batch_commit")
            written += len(chunk)
        if written != ref["count"]:
            raise Conflict("incomplete stage")
        return {"id": batch, "count": written, "archive": json.loads(draft["archive"])}

    def _verify_draft(self, ticket, draft, inputs):
        """Stream the staged projection before taking the short publication lock."""
        with self.db.tx() as tx, closing(sqlite3.connect("")) as expected:
            row = tx.get("SELECT output FROM windows WHERE topic=? AND day=?", ticket.key)
            reference = inputs[row["output"]]
            expected.execute(
                "CREATE TABLE pairs(rule TEXT,ioc TEXT,PRIMARY KEY(rule,ioc)) WITHOUT ROWID"
            )
            digest = hashlib.sha256()
            total = 0
            for detail in tx.stream(
                "SELECT identity,position,record FROM details WHERE batch=? ORDER BY position",
                (draft["id"],),
            ):
                text = detail["record"]
                digest.update((text + "\n").encode())
                try:
                    record = json.loads(text)
                    if detail["position"] != total or record["id"] != detail["identity"]:
                        raise Conflict("staged identity mismatch")
                    if record["alerts"]:
                        expected.executemany(
                            "INSERT OR IGNORE INTO pairs VALUES (?,?)",
                            ((rule, record["ioc"]) for rule in record["alerts"]),
                        )
                except (KeyError, TypeError, ValueError):
                    raise Conflict("invalid staged record") from None
                total += 1
            if total != reference["count"] or digest.hexdigest() != reference["digest"]:
                raise Conflict("staged content mismatch")
            for item in tx.stream("SELECT rule,ioc FROM candidates WHERE batch=?", (draft["id"],)):
                result = expected.execute(
                    "DELETE FROM pairs WHERE rule=? AND ioc=?", (item["rule"], item["ioc"])
                )
                if result.rowcount != 1:
                    raise Conflict("unexpected alert")
            if expected.execute("SELECT 1 FROM pairs LIMIT 1").fetchone():
                raise Conflict("missing alert")

    def commit(self, ticket: Lease, batch, *, fault=lambda _: None):
        with self.db.tx() as tx:
            draft = tx.get("SELECT * FROM drafts WHERE topic=? AND day=?", ticket.key)
        if not draft or draft["id"] != batch["id"]:
            raise Conflict("wrong staged batch")
        inputs = json.loads(draft["artifacts"])
        for artifact in [*inputs.values(), json.loads(draft["archive"])]:
            self.store.verify(artifact)
        self._verify_draft(ticket, draft, inputs)
        with self.db.tx(write=True) as tx:
            previous = tx.get("SELECT batch FROM published WHERE topic=? AND day=?", ticket.key)
            if previous:
                return previous["batch"]
            row = ticket.check(tx)
            current = {
                r["name"]: json.loads(r["artifact"])
                for r in tx.all("SELECT * FROM steps WHERE topic=? AND day=?", ticket.key)
            }
            if (
                row["state"] != "ready"
                or inputs != current
                or any(s not in inputs for s in json.loads(row["required"]))
            ):
                raise Conflict("not ready for publication")
            actual = tx.get("SELECT COUNT(*) AS n FROM details WHERE batch=?", (draft["id"],))["n"]
            if actual != inputs[row["output"]]["count"] or actual != draft["written"]:
                raise Conflict("incomplete output")
            at = timestamp()
            tx.execute("INSERT INTO published VALUES(?,?,?,?)", (*ticket.key, draft["id"], at))
            tx.execute(
                """INSERT INTO outbox(uid,batch,rule,ioc,status,attempts,changed_at)
                SELECT uid,batch,rule,ioc,'pending',0,? FROM candidates WHERE batch=?""",
                (at, draft["id"]),
            )
            tx.execute(
                """UPDATE windows SET state='published',updated_at=?,token=NULL,expires=NULL
                          WHERE topic=? AND day=?""",
                (at, *ticket.key),
            )
            fault("before_publish_commit")
        fault("after_publish_commit")
        return draft["id"]

    @staticmethod
    def _published(tx, topic, day):
        row = tx.get(
            """SELECT d.*,p.published_at FROM published p JOIN drafts d ON d.id=p.batch
                      WHERE p.topic=? AND p.day=?""",
            (topic, day),
        )
        if not row:
            raise Conflict("window not published")
        return row

    def records(self, topic, day, *, limit=50, offset=0, max_bytes=4 * 1024**2):
        if not 1 <= limit <= 1000 or not 0 <= offset < 2**63 or max_bytes < 2:
            raise ValueError("invalid page")
        with self.db.tx() as tx:
            release = self._published(tx, topic, day)
            rows = tx.execute(
                """SELECT record FROM details WHERE batch=? AND position>=?
                            ORDER BY position LIMIT ?""",
                (release["id"], offset, limit),
            )
            items = []
            size = 2
            for row in rows:
                item = json.loads(row["record"])
                projected = {key: item[key] for key in ("id", "ioc", "labels")}
                size += len(encode(projected).encode()) + bool(items)
                if size > max_bytes:
                    if not items:
                        raise ValueError("single record exceeds page budget")
                    break
                items.append(projected)
            return {"items": items, "total": release["written"]}

    def pages(self, topic, day, *, limit=512, max_bytes=4 * 1024**2):
        """Pull one bounded JSON array at a time. No transaction spans the yield."""
        offset = 0
        while True:
            page = self.records(topic, day, limit=limit, offset=offset, max_bytes=max_bytes)
            if page["items"]:
                yield page["items"]
            offset += len(page["items"])
            if offset >= page["total"]:
                return
            if not page["items"]:
                raise Conflict("missing published rows")

    def trace(self, topic, day, identity):
        with self.db.tx() as tx:
            release = self._published(tx, topic, day)
            detail = tx.get(
                "SELECT record FROM details WHERE batch=? AND identity=?", (release["id"], identity)
            )
            if not detail:
                raise LookupError("unknown record")
            packages = tx.all(
                """SELECT id,source,hit_count,query_count FROM packages
                               WHERE topic=? AND day=?""",
                (topic, day),
            )
            return {
                "topic": topic,
                "day": day,
                "batch": release["id"],
                "packages": packages,
                "record": json.loads(detail["record"]),
                "inputs": json.loads(release["artifacts"]),
                "archive": json.loads(release["archive"]),
            }
