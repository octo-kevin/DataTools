"""Fenced execution leases and independently recoverable topic-day checkpoints."""

import json
import time
from dataclasses import dataclass
from uuid import uuid4

from .db import Database, Session, encode, timestamp
from .engine import Run
from .spec import Plan


class Conflict(RuntimeError):
    pass


class StaleLease(Conflict):
    pass


@dataclass(frozen=True)
class Lease:
    topic: str
    day: str
    token: str
    ttl: float

    @property
    def key(self):
        return self.topic, self.day

    def check(self, tx: Session, now=None):
        row = tx.get("SELECT * FROM windows WHERE topic=? AND day=?", self.key)
        at = time.time() if now is None else now
        if not row or row["token"] != self.token or row["expires"] <= at:
            raise StaleLease("worker no longer owns window")
        return row


def window(row):
    if not row:
        return None
    return {
        **{
            key: row[key]
            for key in ("topic", "title", "day", "state", "error", "attempt", "updated_at")
        },
        "required": json.loads(row["required"]),
        "missing": json.loads(row["missing"]),
    }


def record_event(tx, key, stage, inputs, outputs, outcome, elapsed):
    tx.execute(
        """INSERT INTO task_events
        SELECT topic,day,(SELECT COALESCE(MAX(seq),0)+1 FROM task_events
        WHERE topic=? AND day=?),attempt,?,?,?,?,?,? FROM windows WHERE topic=? AND day=?""",
        (*key, stage, inputs, outputs, outcome, elapsed, timestamp(), *key),
    )


def refresh(tx, topic, day):
    key = (topic, day)
    row = tx.get("SELECT required,output,state FROM windows WHERE topic=? AND day=?", key)
    if row["state"] == "published":
        return
    names = {r["name"] for r in tx.all("SELECT name FROM steps WHERE topic=? AND day=?", key)}
    missing = [k for k in json.loads(row["required"]) if k not in names]
    state = "ready" if not missing and row["output"] in names else "preparing"
    tx.execute(
        "UPDATE windows SET missing=?,state=?,updated_at=? WHERE topic=? AND day=?",
        (encode(missing), state, timestamp(), *key),
    )


class Ledger:
    def __init__(self, db: Database):
        self.db = db

    def claim(self, plan: Plan, day: str, *, now=None, ttl=600) -> Lease | None:
        Run(day)
        lease = Lease(plan.name, day, uuid4().hex, ttl)
        with self.db.tx(write=True) as tx:
            at = time.time() if now is None else now
            row = tx.get("SELECT * FROM windows WHERE topic=? AND day=?", lease.key)
            if not row:
                tx.execute(
                    """INSERT INTO windows(topic,day,title,definition,required,missing,output,state,updated_at)
                    VALUES(?,?,?,?,?,?,?,'preparing',?)""",
                    (
                        *lease.key,
                        plan.title,
                        plan.fingerprint,
                        encode(plan.required),
                        encode(plan.required),
                        plan.output,
                        timestamp(),
                    ),
                )
            elif row["state"] == "published" or (row["token"] and row["expires"] > at):
                return None
            elif row["definition"] != plan.fingerprint:
                raise Conflict("definition changed for an open window")
            tx.execute(
                """UPDATE windows SET attempt=attempt+1,token=?,expires=?,error=NULL,updated_at=?
                        WHERE topic=? AND day=?""",
                (lease.token, at + ttl, timestamp(), *lease.key),
            )
            refresh(tx, *lease.key)
        return lease

    def checkpoint(self, lease: Lease, name, artifact, *, now=None):
        with self.db.tx(write=True) as tx:
            lease.check(tx, now)
            tx.execute(
                "INSERT INTO steps VALUES (?,?,?,?,?)",
                (*lease.key, name, encode(artifact), timestamp()),
            )
            at = time.time() if now is None else now
            tx.execute(
                "UPDATE windows SET expires=? WHERE topic=? AND day=?", (at + lease.ttl, *lease.key)
            )
            refresh(tx, *lease.key)

    def finish(self, lease: Lease, *, error=None, waiting=None, now=None):
        with self.db.tx(write=True) as tx:
            row = lease.check(tx, now)
            state = "failed" if error else row["state"]
            tx.execute(
                """UPDATE windows SET token=NULL,expires=NULL,state=?,error=?,updated_at=?
                       WHERE topic=? AND day=?""",
                (state, error or waiting, timestamp(), *lease.key),
            )

    def status(self, topic, day):
        with self.db.tx() as tx:
            return window(tx.get("SELECT * FROM windows WHERE topic=? AND day=?", (topic, day)))

    def steps(self, topic, day):
        with self.db.tx() as tx:
            return {
                r["name"]: json.loads(r["artifact"])
                for r in tx.all("SELECT * FROM steps WHERE topic=? AND day=?", (topic, day))
            }
