import json
from datetime import UTC, datetime, timedelta

import pytest

from datatools.monitor import dashboard, metrics
from tests.test_platform import DAY, setup


def test_c20_wait_release_and_receipts_are_distinct(backend):
    app, _ = setup(backend)
    app.run("cross", DAY)
    later = datetime.now(UTC) + timedelta(hours=2)
    (w,) = dashboard(app, DAY, now=later)["windows"]
    assert w["missing"] == ["B"] and w["packages"][0]["hit_rate"] is None
    assert w["wait_seconds"] >= 7199 and w["rows"] == 0
    assert w["events"][0]["stage"] == "A" and w["events"][0]["outputs"] == 3
    assert all(e["elapsed_ms"] >= 0 for e in w["events"])
    assert any(e["inputs"] == 3 and e["outcome"] == "waiting" for e in w["events"])
    pid = w["packages"][0]["id"]
    app.handoffs.submit(pid, "cross", DAY, [b'{"ioc":"x"}\n'], actor="op")
    app.run("cross", DAY)
    uid = app.outbox.dispatch(lambda item: None)
    (w,) = dashboard(app, DAY)["windows"]
    assert any(
        e["stage"] == "B" and e["outcome"] == "completed" and e["outputs"] == 1 for e in w["events"]
    )
    assert w["packages"][0]["hit_rate"] == 0.5 and w["wait_seconds"] == 0
    assert w["alerts"] == w["unknown"] == 1 and w["acknowledged"] == w["pending"] == 0
    assert w["rows"] == 3 and w["batch"] == app.outbox.get(uid)["batch"]
    assert any(e["stage"] == "publish" and e["outputs"] == 3 for e in w["events"])
    assert pid not in metrics(app, DAY)
    assert 'datatools_alerts{topic="cross",status="unknown"} 1' in metrics(app, DAY)
    app.outbox.acknowledge(uid, uid)
    status = dashboard(app, DAY)
    assert status["windows"][0]["acknowledged"] == 1
    assert status["resources"]["peak_rss_bytes"] > 0 and status["resources"]["free_bytes"] > 0
    assert "datatools_process_peak_rss_bytes " in metrics(app, DAY)
    with pytest.raises(ValueError):
        dashboard(app, "today")


def test_c20_failure_counts_survive_retry_without_private_input(backend):
    app, path = setup(backend, data="id,ioc\nprivate,secret,extra\n")
    assert app.run("daily", DAY)["state"] == "failed"
    path.write_text("id,ioc\n1,y\n")
    app.run("daily", DAY)
    (w,) = dashboard(app, DAY)["windows"]
    assert w["errors"] == 1 and not w["error"]
    assert w["events"][0]["outcome"] == "failed"
    assert "secret" not in json.dumps(w) and str(path) not in json.dumps(w)
    assert w["attempt"] == 2
