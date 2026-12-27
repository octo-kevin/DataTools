import pytest

from datatools.artifacts import Objects
from datatools.db import Database
from datatools.handoff import Handoffs
from datatools.ledger import Ledger
from datatools.spec import discover

DAY = "2026-11-30"
RAW = [{"id": "1", "ioc": " x  "}, {"id": "2", "ioc": "x"}, {"id": "3", "ioc": "y"}]


@pytest.fixture
def pending(backend):
    db = Database(**backend)
    q = Ledger(db)
    store = Objects(db.root)
    ticket = q.claim(discover("topics")["cross"].compile({"A"}), DAY)
    raw = store.put(RAW)
    q.checkpoint(ticket, "A", raw)
    handoff = Handoffs(db)
    package = handoff.prepare(ticket, "B", raw, "ioc")
    q.finish(ticket)
    return handoff, package["id"], q


def test_c08_original_column_and_restart(backend, pending):
    _, pid, q = pending
    fresh = Database(**backend)
    plan = discover("topics")["cross"].compile({"A"})
    worker = Ledger(fresh)
    new = worker.claim(plan, DAY)
    h = Handoffs(fresh)
    same = h.prepare(new, "B", worker.steps("cross", DAY)["A"], "ioc")
    assert same["id"] == pid and same["status"] == "waiting" and same["hit_rate"] is None
    assert same["query_count"] == 2
    h.prepare(new, "B", worker.steps("cross", DAY)["A"], "ioc")
    assert h.list("cross", DAY) == [same]
    assert b"".join(h.download(pid, "cross", DAY)).decode().splitlines() == [
        "ioc",
        " x  ",
        "x",
        "y",
    ]
    assert q.status("cross", DAY)["missing"] == ["B"]
    worker.finish(new)
    assert q.claim(plan, DAY) is not None


def test_c09_zero_attempt_failure_and_replay(pending):
    from datatools.ledger import Conflict

    h, pid, q = pending

    def put(content=b"", day=DAY, **kwargs):
        return h.submit(pid, "cross", day, [content], actor="user", **kwargs)

    for data in (b"broken", b"{}\n", b'{"ioc": "x"}\nnot-json', b"  \n"):
        with pytest.raises(ValueError):
            put(data)
    with pytest.raises(Conflict):
        put(day="2026-11-29")

    def abort(point):
        if point == "before_import_commit":
            raise RuntimeError

    with pytest.raises(RuntimeError):
        put(fault=abort)
    assert q.status("cross", DAY)["missing"] == ["B"]
    assert h.list("cross", DAY)[0]["hit_rate"] is None
    empty = put()
    assert empty["hit_rate"] == 0 and empty["status"] == "imported"
    assert put() == empty
    assert q.status("cross", DAY)["missing"] == []
    with pytest.raises(Conflict):
        put(b'{"ioc":"x"}')
    assert h.list("cross", DAY) == [empty]
    assert [event["outcome"] for event in h.attempts(pid)].count("accepted") == 1


def test_c09_lost_response_after_commit_does_not_double_count(pending):
    h, pid, q = pending

    def interrupt(point):
        if point == "after_import_commit":
            raise RuntimeError

    data = [b'{"ioc":"x"}\n{"ioc":"x"}\n{"ioc":"not-in-package"}\n']
    with pytest.raises(RuntimeError):
        h.submit(pid, "cross", DAY, data, actor="user", fault=interrupt)
    assert q.status("cross", DAY)["missing"] == []
    r = h.submit(pid, "cross", DAY, data, actor="user")
    assert (r["hit_count"], r["query_count"], r["hit_rate"]) == (1, 2, 0.5)
    assert "B" in q.steps("cross", DAY)


@pytest.mark.parametrize("size,hits", [(0, 0), (100, 80)])
def test_c09_hit_ratios_and_concurrent_retry(backend, size, hits):
    import json
    from concurrent.futures import ThreadPoolExecutor

    db = Database(**backend)
    q = Ledger(db)
    h = Handoffs(db)
    lease = q.claim(discover("topics")["cross"].compile({"A"}), DAY)
    raw = h.store.put({"id": i, "ioc": str(i)} for i in range(size))
    q.checkpoint(lease, "A", raw)
    pid = h.prepare(lease, "B", raw, "ioc")["id"]
    q.finish(lease)

    def submit(_):
        body = ((json.dumps(dict(ioc=str(i))) + "\n").encode() for i in range(hits))
        return h.submit(pid, "cross", DAY, body, actor="tester")

    with ThreadPoolExecutor(2) as pool:
        actual = list(pool.map(submit, range(2)))
    assert actual[0] == actual[1]
    assert actual[0]["hit_rate"] == (0.8 if size else None)
    assert sorted(e["outcome"] for e in h.attempts(pid)) == ["accepted", "replayed"]
