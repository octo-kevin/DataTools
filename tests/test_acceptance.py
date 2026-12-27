from concurrent.futures import ThreadPoolExecutor

import pytest

from datatools.db import Database
from datatools.ledger import Conflict
from datatools.platform import Platform
from datatools.reconcile import check_release
from datatools.spec import discover
from tests.test_delivery import stop_at
from tests.test_platform import DAY, setup

NEXT = "2026-12-27"


def test_c23_adjacent_windows_interruption_and_comparison(backend):
    service, path = setup(backend, batch_size=1)
    path.with_name(NEXT + ".csv").write_text("id,ioc\nold,x\nother,z\nrepeat,x\n")
    for day in (DAY, NEXT):
        service.run("cross", day)
    before, today = [service.handoffs.list("cross", d)[0]["id"] for d in (DAY, NEXT)]
    result = [b'{"ioc":"x"}\n{"ioc":"x"}\n']
    with pytest.raises(Conflict):
        service.handoffs.submit(today, "cross", DAY, result, actor="test")
    with ThreadPoolExecutor(2) as pool:
        assert all(
            p["hit_count"] == 1
            for p in pool.map(
                lambda _: service.handoffs.submit(today, "cross", NEXT, result, actor="test"),
                range(2),
            )
        )
    assert service.ledger.status("cross", DAY)["missing"] == ["B"]
    state = service.run("cross", NEXT, fault=stop_at("after_batch_commit"))
    assert state["state"] == "failed"
    with pytest.raises(Conflict):
        check_release(service, "cross", NEXT, [], [])
    assert service.outbox.dispatch(lambda item: item["uid"]) is None

    app = Platform(Database(**backend), discover("topics"), batch_size=2)
    assert app.run("cross", NEXT, fault=stop_at("after_publish_commit"))["state"] == "published"
    with ThreadPoolExecutor(2) as pool:
        assert all(
            s["state"] == "published" for s in pool.map(lambda _: app.run("cross", NEXT), range(2))
        )
    for _ in range(2):
        assert app.handoffs.submit(before, "cross", DAY, [], actor="test")["hit_rate"] == 0
        app.run("cross", DAY)
    old = [
        {"id": "a", "ioc": "x", "labels": []},
        {"id": "b", "ioc": "x", "labels": []},
        {"id": "c", "ioc": "y", "labels": []},
    ]
    current = [
        {"id": "old", "ioc": "x", "labels": ["B库命中"]},
        {"id": "other", "ioc": "z", "labels": []},
        {"id": "repeat", "ioc": "x", "labels": ["B库命中"]},
    ]
    expected = [("B库命中", "x")]
    first = check_release(app, "cross", DAY, old, [])
    second = check_release(app, "cross", NEXT, current, expected)
    assert first["matches"] and second["matches"] and first["batch"] != second["batch"]
    assert app.publisher.trace("cross", DAY, "b")["packages"][0]["id"] == before
    assert app.publisher.trace("cross", NEXT, "repeat")["packages"][0]["id"] == today
    bad = [*current[:-1], dict(current[-1], labels=[])]
    difference = check_release(app, "cross", NEXT, bad, [("B库命中", "z")])
    assert not difference["matches"] and difference["batch"] == second["batch"]
    assert difference["records"]["changed"] == {"repeat": ["labels"]}
    assert difference["missing_alerts"] == [("B库命中", "z")]
    assert difference["unexpected_alerts"] == [("B库命中", "x")]
    receiver = []

    def consume(item):
        receiver.append(item)
        return item["uid"]

    with ThreadPoolExecutor(2) as pool:
        list(pool.map(lambda _: app.outbox.dispatch(consume), range(2)))
    assert [(i["day"], i["rule"], i["ioc"]) for i in receiver] == [(NEXT, "B库命中", "x")]
    assert app.outbox.get(receiver[0]["uid"])["status"] == "acknowledged"


def test_c18_equivalent_inputs_keep_topic_scopes(tmp_path, monkeypatch):
    import json
    import sqlite3
    from contextlib import closing

    import httpx

    from tests.test_inputs import mock_http

    seen = []
    monkeypatch.setenv("DATATOOLS_SOURCE_DEMO", "unit-demo")

    def serve(request):
        assert request.headers["authorization"] == "Bearer unit-demo"
        if request.method == "POST":
            seen.append(json.loads(request.content))
            return httpx.Response(
                200,
                json={
                    "data": {
                        "rows": [
                            {"id": "1", "ioc": "repeat", "priority": "high"},
                            {"id": "2", "ioc": "repeat", "priority": "low"},
                        ]
                    }
                },
            )
        seen.append(dict(request.url.params))
        return httpx.Response(200, content=csv)

    mock_http(monkeypatch, serve)
    csv = b"id,ioc,priority\n1,repeat,high\n2,repeat,low\n"
    (tmp_path / "input.csv").write_bytes(csv)
    with closing(sqlite3.connect(tmp_path / "input.db")) as source:
        source.executescript("""CREATE TABLE sample(id TEXT,ioc TEXT,priority TEXT,business_day TEXT);
            INSERT INTO sample VALUES('1','repeat','high','2026-12-26'),
            ('2','repeat','low','2026-12-26'),('3','another','high','2026-12-25');""")
    http = dict(
        location="https://source.invalid",
        secret_ref="DATATOOLS_SOURCE_DEMO",
        params={"date": "{day}"},
    )
    configs = [
        dict(**http, kind="get", format="csv"),
        dict(**http, kind="post", format="json", records_path="data.rows"),
        dict(kind="sqlite", location=str(tmp_path / "input.db"), table="sample", batch_size=1),
        dict(kind="file", location=str(tmp_path / "input.csv"), format="csv"),
    ]
    for i, config in enumerate(configs):
        app = Platform(Database(tmp_path / str(i)), discover("topics"))
        app.catalog.register("A", config, actor="demo")
        if config["kind"] == "file":
            app.import_history("daily", DAY, "A", actor="demo")
        assert app.run("daily", DAY)["state"] == "published"
        assert app.publisher.records("daily", DAY)["items"] == [
            {"id": "1", "ioc": "repeat", "labels": ["重点关注"]},
            {"id": "2", "ioc": "repeat", "labels": []},
        ]
    assert seen == [{"date": DAY}, {"date": DAY}]
