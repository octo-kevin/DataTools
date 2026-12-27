"""A callback may return a receipt with the exact alert ID, or leave it pending review."""

from .db import Database, timestamp
from .ledger import Conflict


class Outbox:
    def __init__(self, db: Database):
        self.db = db

    def get(self, uid):
        with self.db.tx() as tx:
            return tx.get("SELECT * FROM outbox WHERE uid=?", (uid,))

    def acknowledge(self, uid, receipt):
        if uid != receipt:
            raise Conflict("unrelated receipt")
        with self.db.tx(write=True) as tx:
            item = tx.get("SELECT status FROM outbox WHERE uid=?", (uid,))
            if not item or item["status"] == "pending":
                raise Conflict("alert has not been dispatched")
            if item["status"] == "unknown":
                tx.execute(
                    "UPDATE outbox SET status='acknowledged',changed_at=? WHERE uid=?",
                    (timestamp(), uid),
                )

    def dispatch(self, sender):
        return self._send(sender, None)

    def retry(self, uid, sender, *, idempotent):
        if not idempotent:
            raise Conflict("receiver must support idempotency")
        return self._send(sender, uid)

    def _send(self, sender, uid):
        select = """SELECT o.uid,o.rule,o.ioc,p.topic,p.day FROM outbox o
                  JOIN published p ON p.batch=o.batch"""
        with self.db.tx(write=True) as tx:
            if uid is None:
                item = tx.get(select + " WHERE status='pending' ORDER BY changed_at,uid LIMIT 1")
                if not item:
                    return None
            else:
                item = tx.get(select + " WHERE status='unknown' AND uid=?", (uid,))
                if not item:
                    raise Conflict("only unresolved alerts can be retried")
            # Never infer delivery success from a completed send or auto-replay an ambiguous request.
            tx.execute(
                """UPDATE outbox SET status='unknown',attempts=attempts+1,changed_at=?
                          WHERE uid=?""",
                (timestamp(), item["uid"]),
            )
        receipt = sender(dict(item))
        if receipt is not None:
            self.acknowledge(item["uid"], receipt)
        return item["uid"]
