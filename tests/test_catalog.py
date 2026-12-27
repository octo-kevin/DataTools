import json

import pytest

from datatools.catalog import Catalog
from datatools.db import Database
from datatools.ledger import Conflict
from datatools.spec import discover


def test_c19_catalog_references_only_and_audit(backend, monkeypatch):
    db = Database(**backend)
    reg = Catalog(db, discover("topics"))
    secret = "synthetic-credential"
    monkeypatch.setenv("DATATOOLS_SOURCE_DEMO", secret)
    config = dict(
        kind="get",
        location="https://invalid.local",
        format="csv",
        secret_ref="DATATOOLS_SOURCE_DEMO",
    )
    reg.register("A", config, actor="local")
    assert reg.list() == [dict(name="A", kind="get", enabled=True, topics=["cross", "daily"])]
    assert reg.resolve("A", {}) == (config, secret)
    reg.set_enabled("A", False, actor="ops")
    assert not reg.list()[0]["enabled"]
    with pytest.raises(Conflict, match="disabled"):
        reg.resolve("A", {})
    with db.tx() as tx:
        rows = tx.all("SELECT * FROM audit")
        assert {(r["actor"], r["event"]) for r in rows} == {
            ("local", "register"),
            ("ops", "disable"),
        }
        assert secret not in json.dumps(tx.all("SELECT * FROM sources") + rows)
    assert "DEMO" not in json.dumps(reg.list())


def test_c19_invalid_or_missing_credentials_and_no_unrelated_dependency(backend):
    reg = Catalog(Database(**backend), discover("topics"))
    config = dict(kind="get", location="https://invalid.local", format="csv")
    for bad in [
        dict(secret_ref="HOME"),
        dict(enabled=1),
        dict(secret_ref=""),
        dict(password="oops"),
        dict(secret_ref=123),
    ]:
        with pytest.raises(ValueError):
            reg.register("A", config | bad, actor="admin")
    with pytest.raises(Conflict):
        reg.set_enabled("A", True, actor="admin")
    assert not reg.list()
    reg.register("A", config | dict(secret_ref="DATATOOLS_SOURCE_UNSET"), actor="admin")
    with pytest.raises(ValueError):
        reg.resolve("A", {})
    reg.register("Z", config, actor="admin")
    assert reg.list()[1]["topics"] == []
