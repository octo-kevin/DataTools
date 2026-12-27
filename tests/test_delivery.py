import duckdb
import pytest

from datatools.artifacts import CorruptArtifact, Objects
from datatools.db import Database
from datatools.delivery import Publisher
from datatools.ledger import Conflict, Ledger
from datatools.rules import clean, tag
from datatools.spec import discover

DAY = "2026-12-26"
INPUT = [
    {"id": "r1", "ioc": "x", "priority": "high"},
    {"id": "r2", "ioc": "x"},
    {"id": "r3", "ioc": "y"},
]


@pytest.fixture
def prepared(backend):
    db = Database(**backend)
    q = Ledger(db)
    store = Objects(db.root)
    plan = discover("topics")["daily"].compile({"A"})
    ticket = q.claim(plan, DAY)
    raw = store.put(INPUT)
    q.checkpoint(ticket, "A", raw)
    detail = store.put(clean(plan.tasks["clean_1"], INPUT))
    q.checkpoint(ticket, "clean_1", detail)
    final = store.put(tag(plan.tasks[plan.output], store.rows(detail)))
    q.checkpoint(ticket, plan.output, final)
    return Publisher(db), q, plan, ticket, final


def stop_at(target):
    def stop(point):
        if point == target:
            raise RuntimeError(target)

    return stop


def test_c11_partial_file_never_addressable(tmp_path):
    store = Objects(tmp_path)

    def broken():
        yield INPUT[0]
        raise RuntimeError

    with pytest.raises(RuntimeError):
        store.put(broken())
    assert not list(store.path.iterdir())


@pytest.mark.parametrize("point", ["after_archive", "before_batch_commit", "after_batch_commit"])
def test_c11_stage_recovers_exactly(backend, prepared, point):
    pub, q, plan, ticket, final = prepared
    with pytest.raises(RuntimeError, match=point):
        pub.stage(ticket, batch_size=2, fault=stop_at(point))
    assert q.status(plan.name, DAY)["state"] == "ready"
    q.finish(ticket, error="interrupted")
    next_ticket = q.claim(plan, DAY)
    batch = Publisher(Database(**backend)).stage(next_ticket, batch_size=1)
    assert batch["count"] == 3
    with duckdb.connect() as con:
        path = pub.store.file(batch["archive"])
        records = con.execute(
            "SELECT id,ioc,labels FROM read_parquet(?) ORDER BY id", [str(path)]
        ).fetchall()
        assert records == [("r1", "x", ["重点关注"]), ("r2", "x", []), ("r3", "y", [])]
    with q.db.tx() as tx:
        rows = tx.all("SELECT identity FROM details ORDER BY identity")
        assert rows == [{"identity": r["id"]} for r in INPUT]


def test_c11_tamper_and_quality(prepared):
    pub, _, _, ticket, final = prepared
    pub.store.file(final).write_text("bad")
    with pytest.raises(CorruptArtifact):
        pub.stage(ticket)


def test_c11_reject_stage_if_missing(backend):
    db = Database(**backend)
    plan = discover("topics")["cross"].compile({"A"})
    lease = Ledger(db).claim(plan, DAY)
    with pytest.raises(Conflict):
        Publisher(db).stage(lease)


def test_c12_atomic_publish_and_lost_response(prepared):
    pub, q, plan, ticket, _ = prepared
    batch = pub.stage(ticket)
    with pytest.raises(Conflict):
        pub.records(*ticket.key)
    with pytest.raises(RuntimeError, match="before_publish"):
        pub.commit(ticket, batch, fault=stop_at("before_publish_commit"))
    with pytest.raises(Conflict):
        pub.records(*ticket.key)
    assert q.status(*ticket.key)["state"] == "ready"
    with pytest.raises(RuntimeError, match="after_publish"):
        pub.commit(ticket, batch, fault=stop_at("after_publish_commit"))
    assert q.status(*ticket.key)["state"] == "published"
    assert q.claim(plan, DAY) is None
    assert pub.commit(ticket, batch) == batch["id"]
    assert pub.records(*ticket.key)["total"] == 3


def test_c12_concurrent_commit_and_wrong_batch(prepared):
    from concurrent.futures import ThreadPoolExecutor

    pub, _, _, ticket, _ = prepared
    batch = pub.stage(ticket)
    with pytest.raises(Conflict):
        pub.commit(ticket, batch | {"id": "wrong"})
    with ThreadPoolExecutor(2) as pool:
        assert list(pool.map(lambda _: pub.commit(ticket, batch), range(2))) == [batch["id"]] * 2
    with pub.db.tx() as tx:
        assert len(tx.all("SELECT * FROM published")) == 1


def test_c12_recheck_after_staging(prepared):
    pub, _, _, ticket, ref = prepared
    batch = pub.stage(ticket)
    pub.store.file(ref).write_bytes(b"corrupt")
    with pytest.raises(CorruptArtifact):
        pub.commit(ticket, batch)
    with pytest.raises(Conflict):
        pub.records(*ticket.key)


def test_c13_read_lineage_and_pagination(prepared):
    pub, q, _, ticket, _ = prepared
    batch = pub.stage(ticket)
    pub.commit(ticket, batch)
    report = pub.records(*ticket.key, limit=2, offset=1)
    assert report["total"] == 3
    assert report["items"] == [
        {"id": "r2", "ioc": "x", "labels": []},
        {"id": "r3", "ioc": "y", "labels": []},
    ]
    trace = pub.trace(*ticket.key, "r1")
    assert trace["record"]["fields"] == INPUT[0] and trace["record"]["line"] == 1
    assert trace["inputs"]["A"] == q.steps(*ticket.key)["A"]
    assert trace["topic"] == "daily" and trace["day"] == DAY
    assert trace["packages"] == []
    with pytest.raises(Conflict):
        pub.records("daily", "2027-01-01")
    with pytest.raises(ValueError):
        pub.records(*ticket.key, offset=-1)
    with pytest.raises(LookupError):
        pub.trace(*ticket.key, "no-such-id")


def alert_batch(db):
    from datatools.spec import Topic

    topic = Topic("notifications", "复核")
    a = topic.source("A")
    rec = topic.clean(a)
    tagged = topic.tag(rec, "review", when=lambda row: row["ioc"] == "x", alert=True)
    topic.publish(tagged, required=[a])
    plan = topic.compile({"A"})
    queue = Ledger(db)
    ticket = queue.claim(plan, DAY)
    pub = Publisher(db)
    queue.checkpoint(ticket, "A", pub.store.put(INPUT))
    clean_rows = list(clean(plan.tasks[rec], INPUT))
    queue.checkpoint(ticket, rec, pub.store.put(clean_rows))
    queue.checkpoint(ticket, tagged, pub.store.put(tag(plan.tasks[tagged], clean_rows)))
    return pub, ticket, pub.stage(ticket)


def test_c12_alerts_follow_transaction(backend):
    db = Database(**backend)
    pub, ticket, batch = alert_batch(db)
    with pytest.raises(RuntimeError):
        pub.commit(ticket, batch, fault=stop_at("before_publish_commit"))
    with db.tx() as tx:
        assert not tx.all("SELECT * FROM outbox") and not tx.all("SELECT * FROM published")
    pub.commit(ticket, batch)
    pub.commit(ticket, batch)
    with db.tx() as tx:
        assert tx.all("SELECT ioc,rule FROM outbox") == [{"ioc": "x", "rule": "review"}]


@pytest.mark.parametrize(
    "change",
    [
        "UPDATE details SET record='{}' WHERE position=0",
        "UPDATE details SET identity='swap' WHERE position=1",
        "DELETE FROM candidates",
        "UPDATE candidates SET ioc='wrong'",
    ],
)
def test_c12_equal_counts_cannot_hide_damaged_draft(tmp_path, change):
    db = Database(tmp_path)
    pub, ticket, batch = alert_batch(db)
    with db.tx(write=True) as tx:
        tx.execute(change)
    with pytest.raises(Conflict):
        pub.commit(ticket, batch)
    with db.tx() as tx:
        assert tx.all("SELECT * FROM published") == tx.all("SELECT * FROM outbox") == []
