"""Only trusted local operators register connections. Topic files reference them by name."""

import json
import os
import re
from uuid import uuid4

from .db import Database, encode, timestamp
from .inputs import InputError, validate_source
from .ledger import Conflict
from .spec import Topic, identifier


def audit(tx, event, target, actor, outcome="success"):
    tx.execute(
        "INSERT INTO audit VALUES(?,?,?,?,?,?)",
        (uuid4().hex, event, target, actor, outcome, timestamp()),
    )


class Catalog:
    def __init__(self, db: Database, topics: dict[str, Topic]):
        self.db, self.topics = db, topics

    def register(self, name, config, *, actor):
        identifier(name)
        validate_source(config)
        config = dict(config)
        if "enabled" in config and type(config["enabled"]) is not bool:
            raise ValueError("invalid enabled flag")
        enabled = config.pop("enabled", None)
        if "secret_ref" in config:
            key = config["secret_ref"]
            if (
                not isinstance(key, str)
                or not re.fullmatch(r"DATATOOLS_SOURCE_[A-Z0-9_]+", key)
                or config["kind"] not in {"get", "post", "postgres"}
            ):
                raise ValueError("invalid secret reference")
        with self.db.tx(write=True) as tx:
            current = tx.get("SELECT enabled FROM sources WHERE name=?", (name,))
            if enabled is None:
                enabled = current["enabled"] if current else True
            tx.execute(
                """INSERT INTO sources VALUES(?,?,?,?) ON CONFLICT(name) DO UPDATE SET
                kind=excluded.kind,config=excluded.config,enabled=excluded.enabled""",
                (name, config["kind"], encode(config), int(enabled)),
            )
            audit(tx, "register", name, actor)

    def list(self):
        with self.db.tx() as tx:
            rows = tx.all("SELECT name,kind,enabled FROM sources ORDER BY name")
        return [
            dict(
                name=r["name"],
                kind=r["kind"],
                enabled=bool(r["enabled"]),
                topics=sorted(t.name for t in self.topics.values() if r["name"] in t.sources),
            )
            for r in rows
        ]

    def set_enabled(self, name, enabled, *, actor):
        if type(enabled) is not bool:
            raise ValueError("expected boolean")
        with self.db.tx(write=True) as tx:
            result = tx.execute("UPDATE sources SET enabled=? WHERE name=?", (int(enabled), name))
            if not result.rowcount:
                raise Conflict("unknown source")
            audit(tx, "enable" if enabled else "disable", name, actor)

    def configs(self):
        with self.db.tx() as tx:
            return {r["name"]: json.loads(r["config"]) for r in tx.all("SELECT * FROM sources")}

    def resolve(self, name, options, *, expected=None):
        with self.db.tx() as tx:
            row = tx.get("SELECT * FROM sources WHERE name=?", (name,))
        if not row or not row["enabled"]:
            raise Conflict("source disabled or unavailable")
        saved = json.loads(row["config"])
        if expected is not None and saved != expected:
            raise Conflict("source has changed")
        config = saved | options
        validate_source(config)
        secret = None
        if "secret_ref" in config:
            secret = os.environ.get(config["secret_ref"])
            if not secret:
                raise InputError("missing credentials")
        return config, secret
