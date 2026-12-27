from datetime import UTC, datetime

import pytest

from datatools.db import Database
from datatools.inputs import InputError
from datatools.ledger import Conflict
from datatools.platform import Platform
from datatools.spec import Topic, discover

DAY = "2026-12-26"
CSV = "id,ioc,priority\na,x,low\nb,x,high\nc,y,low\n"


def setup(backend, *, topics=None, data=CSV, **kwargs):
    app = Platform(Database(**backend), topics or discover("topics"), **kwargs)
    path = backend["root"] / (DAY + ".csv")
    path.write_text(data)
    app.catalog.register(
        "A",
        dict(kind="file", location=str(path.with_name("{day}.csv")), format="csv"),
        actor="admin",
    )
    return app, path


def test_c17_explicit_history_rejects_mutation_corruption_and_published(backend):
    app, path = setup(backend)
    with pytest.raises(ValueError):
        app.import_history("daily", "2026-02-29", "A", actor="local")
    path.write_text("id,ioc\n1,x,y\n")
    with pytest.raises(InputError):
        app.import_history("daily", DAY, "A", actor="local")
    assert not app.ledger.steps("daily", DAY)
    path.write_text(CSV)
    first = app.import_history("daily", DAY, "A", actor="local")
    assert first["count"] == 3
    assert app.import_history("daily", DAY, "A", actor="local") == first
    path.write_text("id,ioc\n7,z\n")
    with pytest.raises(Conflict):
        app.import_history("daily", DAY, "A", actor="local")
    assert app.run("daily", DAY)["state"] == "published"
    assert [r["id"] for r in app.publisher.records("daily", DAY)["items"]] == ["a", "b", "c"]
    with pytest.raises(Conflict):
        app.import_history("daily", DAY, "A", actor="local")


def test_c18_daily_independence_and_restart_after_manual_import(backend):
    app, path = setup(backend)
    now = datetime(2026, 12, 26, 17, 0, tzinfo=UTC)
    states = app.tick(now)
    assert [(r["topic"], r["day"], r["state"], r["missing"]) for r in states] == [
        ("cross", DAY, "preparing", ["B"]),
        ("daily", DAY, "published", []),
    ]
    assert "clean_2" in app.ledger.steps("cross", DAY)
    assert [r["labels"] for r in app.publisher.records("daily", DAY)["items"]] == [
        [],
        ["重点关注"],
        [],
    ]
    with pytest.raises(Conflict):
        app.publisher.records("cross", DAY)
    pid = app.handoffs.list("cross", DAY)[0]["id"]
    path.unlink()
    app = Platform(Database(**backend), discover("topics"))
    app.tick(now)
    assert [p["id"] for p in app.handoffs.list("cross", DAY)] == [pid]
    app.handoffs.submit(pid, "cross", DAY, [b'{"ioc":"x"}\n' * 2], actor="external")
    app = Platform(Database(**backend), discover("topics"))
    app.tick(datetime(2026, 12, 27, 17, 0, tzinfo=UTC))
    assert app.ledger.status("cross", DAY)["state"] == "published"
    rows = app.publisher.records("cross", DAY)["items"]
    assert [(r["id"], r["labels"]) for r in rows] == [
        ("a", ["B库命中"]),
        ("b", ["B库命中"]),
        ("c", []),
    ]
    assert app.publisher.trace("cross", DAY, "b")["packages"][0]["id"] == pid
    assert app.ledger.status("cross", "2026-12-27")["state"] == "failed"
    assert app.outbox.dispatch(lambda item: item["uid"])
    assert app.outbox.dispatch(lambda _: None) is None


def test_c19_no_new_fetch_when_disabled_optional_missing_does_not_block(backend):
    t = Topic("small", "可选来源")
    a = t.source("A")
    optional = t.clean(t.source("extra"))
    t.publish(t.tag(t.clean(a), "match", matches=optional), required=[a])
    app, path = setup(backend, topics={"small": t})
    app.catalog.register(
        "extra", dict(kind="file", location=str(path), format="csv", enabled=False), actor="admin"
    )
    app.catalog.set_enabled("A", False, actor="admin")
    row = app.run("small", DAY)
    assert row["state"] == "preparing" and row["missing"] == ["A"]
    assert "停用" in row["error"] and "A" not in app.ledger.steps("small", DAY)
    app.catalog.set_enabled("A", True, actor="admin")
    assert app.run("small", DAY)["state"] == "published"
    app.catalog.set_enabled("A", False, actor="admin")
    assert [r["labels"] for r in app.publisher.records("small", DAY)["items"]] == [[], [], []]


def test_c18_definition_and_source_change_do_not_mix_snapshots(backend):
    app, path = setup(backend)
    app.run("cross", DAY)
    app.catalog.register("A", dict(kind="file", location=str(path), format="csv"), actor="admin")
    with pytest.raises(Conflict):
        app.run("cross", DAY)
    assert app.run("daily", DAY)["state"] == "published"


def test_c11_empty_valid_input_vs_bad_records(backend):
    app, path = setup(backend, data="id,ioc\n")
    assert app.run("daily", DAY)["state"] == "published"
    assert app.publisher.records("daily", DAY) == {"items": [], "total": 0}
    path.write_text("id,ioc\n1,\n")
    assert app.run("cross", DAY)["state"] == "failed"
    with pytest.raises(Conflict):
        app.publisher.records("cross", DAY)
