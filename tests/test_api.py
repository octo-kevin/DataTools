from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from datatools.web import create_app
from tests.test_handoff import DAY, pending  # noqa: F401

ACCESS = {
    "a-test": ("anna", "admin"),
    "o-test": ("olivia", "operator"),
    "v-test": ("vin", "viewer"),
}


def auth(key):
    return {"Authorization": f"Bearer {key}-test"}


@pytest.fixture
def web(pending):  # noqa: F811
    h, pid, q = pending
    resumed = []
    service = SimpleNamespace(handoffs=h, run=lambda topic, day: resumed.append((topic, day)))
    with TestClient(create_app(service, ACCESS, upload_limit=60)) as client:
        yield client, pid, q, resumed


def test_c10_access_and_scope(web):
    client, pid, q, resumed = web
    path = f"/api/packages/{pid}"
    params = {"topic": "cross", "day": DAY}
    assert client.get(path + "/download", params=params).status_code == 401
    assert client.get(path + "/download", params=params, headers=auth("v")).status_code == 403
    put = path + "/results"
    for role, date, status in [("v", DAY, 403), ("o", "2026-12-01", 409)]:
        response = client.put(
            put,
            params={"topic": "cross", "day": date},
            content=b"",
            headers=auth(role) | {"content-type": "application/x-ndjson"},
        )
        assert response.status_code == status
    assert not resumed and q.status("cross", DAY)["missing"] == ["B"]
    downloaded = client.get(path + "/download", params=params, headers=auth("o"))
    assert downloaded.status_code == 200 and b" x  " in downloaded.content
    response = client.put(
        put,
        params=params,
        content=b"",
        headers=auth("o") | {"content-type": "application/x-ndjson"},
    )
    assert response.status_code == 200 and response.json()["hit_rate"] == 0
    assert resumed == [("cross", DAY)] and q.status("cross", DAY)["missing"] == []


def test_c10_malformed_and_oversize(web):
    client, pid, q, resumed = web
    for mime, data, status in [
        ("text/html", b"", 415),
        ("application/x-ndjson", b"{BAD", 422),
        ("application/x-ndjson", b"x" * 61, 413),
    ]:
        response = client.put(
            f"/api/packages/{pid}/results",
            params={"topic": "cross", "day": DAY},
            content=data,
            headers=auth("a") | {"content-type": mime},
        )
        assert response.status_code == status
    assert not resumed and q.status("cross", DAY)["missing"] == ["B"]
    assert client.get("/").status_code == 200 and client.get("/static/app.js").status_code == 200


def test_c10_audit_rejected_transport_and_accepted_batch(web):
    client, pid, q, _ = web
    for media, body in [
        ("text/plain", b"ignored"),
        ("application/x-ndjson", b"x" * 61),
        ("application/x-ndjson", b'{"ioc":"x"}'),
    ]:
        client.put(
            f"/api/packages/{pid}/results",
            params={"topic": "cross", "day": DAY},
            content=body,
            headers=auth("o") | {"content-type": media},
        )
    with q.db.tx() as tx:
        attempts = tx.all(
            "SELECT outcome,actor FROM audit WHERE event='import' AND target=?", (pid,)
        )
    assert sorted(a["outcome"] for a in attempts) == ["accepted", "too_large", "unsupported_type"]
    assert {a["actor"] for a in attempts} == {"olivia"}
