from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from datatools.db import Database
from datatools.ledger import Conflict, Ledger, StaleLease
from datatools.spec import discover

DAY = "2026-11-30"


def test_c06_two_claims_and_fencing(backend):
    db = Database(**backend)
    plan = discover("topics")["cross"].compile({"A"})
    barrier = Barrier(2)
    q = Ledger(db)

    def race(_):
        barrier.wait(timeout=10)
        return q.claim(plan, DAY, now=100, ttl=10)

    with ThreadPoolExecutor(2) as pool:
        winning = [s for s in pool.map(race, range(2)) if s is not None]
    assert len(winning) == 1
    old = winning[0]
    new = q.claim(plan, DAY, now=111, ttl=10)
    assert new is not None and new.token != old.token
    with pytest.raises(StaleLease):
        q.finish(old, now=112)
    with pytest.raises(StaleLease):
        q.checkpoint(old, "A", {"count": 0}, now=112)
    q.checkpoint(new, "A", {"count": 3}, now=114)
    q.finish(new, now=115)
    other = Ledger(Database(**backend))
    row = other.status("cross", DAY)
    assert row["state"] == "preparing" and row["missing"] == ["B"]
    assert row["required"] == ["A", "B"] and row["attempt"] == 2
    assert other.steps("cross", DAY) == {"A": {"count": 3}}
    with pytest.raises(StaleLease):
        q.finish(new, now=116)


def test_c06_rollback_and_topic_separation(backend):
    db = Database(**backend)
    q = Ledger(db)
    plans = discover("topics")
    for name in ["daily", "cross"]:
        plan = plans[name].compile({"A"})
        lease = q.claim(plan, DAY)
        q.checkpoint(lease, "A", {"count": 1})
        q.finish(lease)
    assert q.status("daily", DAY)["missing"] == []
    assert q.status("cross", DAY)["missing"] == ["B"]
    assert q.status("cross", "2026-12-01") is None
    with pytest.raises(Conflict):
        q.claim(plans["cross"].compile({"A"}, defaults={"timeout": 3}), DAY)
    with pytest.raises(RuntimeError):
        with db.tx(write=True) as tx:
            tx.execute("UPDATE windows SET missing='[]' WHERE topic=?", ("cross",))
            raise RuntimeError
    assert q.status("cross", DAY)["missing"] == ["B"]


def test_c06_stale_without_successor_cannot_write(backend):
    q = Ledger(Database(**backend))
    plan = discover("topics")["daily"].compile({"A"})
    old = q.claim(plan, DAY, now=1, ttl=2)
    with pytest.raises(StaleLease):
        q.checkpoint(old, "A", {"count": 1}, now=4)
    assert q.steps("daily", DAY) == {}
