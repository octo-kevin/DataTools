from fastapi.testclient import TestClient

from datatools.web import create_app
from tests.test_api import ACCESS, auth
from tests.test_platform import DAY, setup


def test_c21_api_permissions_and_ready_state(backend):
    svc, path = setup(backend)
    svc.run("cross", DAY)
    with TestClient(create_app(svc, ACCESS)) as web:
        board = f"/api/dashboard?day={DAY}"
        base = "/api/windows/cross/" + DAY
        view, op, admin = (auth(k) for k in "voa")
        assert web.get(board).status_code == 401
        assert web.get("/metrics").status_code == 401
        assert web.get("/api/dashboard?day=bad", headers=view).status_code == 422
        data = web.get(board, headers=view).json()
        assert data["role"] == "viewer" and data["day"] == DAY
        assert str(path) not in str(data)
        (w,) = data["windows"]
        assert w["missing"] == ["B"] and w["rows"] == 0
        assert web.get(base + "/records", headers=view).status_code == 409
        pid = w["packages"][0]["id"]
        for role in (view, op):
            assert (
                web.patch("/api/sources/A", json={"enabled": False}, headers=role).status_code
                == 403
            )
        for body in [{"enabled": True, "location": "file"}, {"enabled": 0}, {}]:
            assert web.patch("/api/sources/A", json=body, headers=admin).status_code == 422
        assert svc.catalog.list()[0]["enabled"]
        assert (
            web.patch("/api/sources/A", json={"enabled": False}, headers=admin).status_code == 200
        )
        assert not svc.catalog.list()[0]["enabled"]
        assert (
            web.get(f"/api/packages/{pid}/download?topic=cross&day={DAY}", headers=op).status_code
            == 200
        )
        reply = web.put(
            f"/api/packages/{pid}/results?topic=cross&day={DAY}",
            content=b"",
            headers=op | {"Content-Type": "application/x-ndjson"},
        )
        assert reply.status_code == 200 and reply.json()["hit_rate"] == 0
        (w,) = web.get(board, headers=view).json()["windows"]
        assert w["state"] == "published" and w["alerts"] == 0
        assert web.get(base + "/records?limit=0", headers=view).status_code == 422
        (item,) = web.get(base + "/records?limit=1&offset=1", headers=view).json()["items"]
        assert item == {"id": "b", "ioc": "x", "labels": []}
        assert web.get(base + "/trace/b", headers=view).status_code == 403
        assert web.get(base + "/trace/absent", headers=op).status_code == 404
        trace = web.get(base + "/trace/b", headers=op).json()
        assert trace["record"]["line"] == 2 and trace["packages"][0]["id"] == pid
        stats = web.get("/metrics?day=" + DAY, headers=view)
        assert stats.status_code == 200 and 'datatools_rows{topic="cross"} 3' in stats.text
        assert "no-store" in stats.headers["cache-control"]
    with svc.db.tx() as tx:
        assert (
            tx.get("SELECT actor FROM audit WHERE event='download' AND target=?", (pid,))["actor"]
            == "olivia"
        )
