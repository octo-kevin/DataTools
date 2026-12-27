"""Wire task capabilities together. No per-topic branches or network access to B."""

import hashlib
from contextlib import suppress
from dataclasses import replace

from .alerts import Outbox
from .artifacts import Objects
from .catalog import Catalog, audit
from .db import Database, encode
from .delivery import Publisher
from .engine import Context, Run, advance, business_day
from .handoff import Handoffs, index
from .inputs import InputError, iter_rows, validate_source
from .ledger import Conflict, Ledger, StaleLease
from .monitor import measure
from .rules import clean, tag
from .spec import DefinitionError, Task, Topic


class Membership:
    def __init__(self, db):
        self.db = db

    def __contains__(self, value):
        return bool(self.db.execute("SELECT 1 FROM keys WHERE ioc=?", (value,)).fetchone())


class Platform:
    def __init__(
        self,
        db: Database,
        topics: dict[str, Topic],
        *,
        defaults=None,
        modules=None,
        batch_size=512,
        timezone="Asia/Shanghai",
    ):
        if type(batch_size) is not int or not 1 <= batch_size <= 10000:
            raise ValueError("invalid batch size")
        self.db = db
        self.topics = topics
        self.defaults, self.modules = defaults, modules
        self.batch_size, self.timezone = batch_size, timezone
        self.catalog = Catalog(db, topics)
        self.ledger = Ledger(db)
        self.objects = Objects(db.root)
        self.publisher = Publisher(db)
        self.handoffs = Handoffs(db)
        self.outbox = Outbox(db)

    def _compile(self, topic):
        if topic not in self.topics:
            raise DefinitionError("unknown topic")
        configs = self.catalog.configs()
        plan = self.topics[topic].compile(configs, defaults=self.defaults, modules=self.modules)
        used = {name: configs[name] for name in plan.sources}
        for name, config in used.items():
            validate_source(config | plan.tasks[name].config)
        signature = hashlib.sha256(encode([plan.fingerprint, used]).encode()).hexdigest()
        return replace(plan, fingerprint=signature), used

    def _fetch(self, task, day, config):
        resolved, secret = self.catalog.resolve(task.name, task.config, expected=config)
        if resolved["kind"] == "file":
            resolved["location"] = resolved["location"].replace("{day}", day)
        return self.objects.put(iter_rows(resolved, day, secret=secret))

    def import_history(self, topic, day, name, *, actor):
        """Read a registered file for one date. A repeat can verify but never replace it."""
        plan, configs = self._compile(topic)
        if name not in configs or configs[name]["kind"] != "file":
            raise ValueError("expected a registered file source")
        lease = self.ledger.claim(plan, day)
        if not lease:
            raise Conflict("window busy or already published")
        try:
            ref = self._fetch(plan.tasks[name], day, configs[name])
            current = self.ledger.steps(topic, day).get(name)
            if not current:
                self.ledger.checkpoint(lease, name, ref)
            elif current != ref:
                raise Conflict("input already bound")
            with self.db.tx(write=True) as tx:
                audit(tx, "history", f"{topic}/{day}/{name}", actor)
            return ref
        finally:
            self.ledger.finish(lease)

    def _transform(self, task: Task, ctx: Context):
        rows = self.objects.rows(ctx.inputs[0])
        if task.kind == "clean":
            return self.objects.put(clean(task, rows))
        if len(ctx.inputs) == 1:
            return self.objects.put(tag(task, rows))
        with index(self.objects.rows(ctx.inputs[1])) as db:
            return self.objects.put(tag(task, rows, Membership(db)))

    def run(self, topic, day, *, publish=True, fault=lambda _: None):
        plan, configs = self._compile(topic)
        lease = self.ledger.claim(plan, day)
        if not lease:
            return self.ledger.status(topic, day)
        state = Run(day, self.ledger.steps(topic, day))
        waiting = []

        def perform(task, ctx):
            with measure(
                self.db, lease, task.name.removeprefix("$"), sum(r["count"] for r in ctx.inputs)
            ) as event:
                ref = execute(task, ctx, event)
                if ref is None:
                    event["outcome"] = "waiting"
                else:
                    event["outputs"] = ref["count"]
                return ref

        def execute(task, ctx, event):
            if task.kind == "stage":
                return self.publisher.stage(lease, batch_size=self.batch_size, fault=fault)
            if task.kind == "publish":
                self.publisher.commit(lease, ctx.inputs[0], fault=fault)
                return ctx.inputs[0]
            if task.kind == "source":
                try:
                    ref = self._fetch(task, day, configs[task.name])
                except (Conflict, InputError) as exc:
                    if task.name in plan.required:
                        if isinstance(exc, Conflict):
                            waiting.append(f"{task.name} 已停用或配置已变更")
                            return None
                        raise
                    event["outcome"] = "skipped"
                    ref = self.objects.put(())
            elif task.kind == "manual":
                if task.name in plan.required:
                    self.handoffs.prepare(lease, task.name, ctx.inputs[0], task.config["column"])
                    return None
                ref = self.objects.put(())
            else:
                ref = self._transform(task, ctx)
            self.ledger.checkpoint(lease, task.name, ref)
            return ref

        try:
            advance(plan, state, perform, deliver=publish)
            if "$publish" not in state.outputs:
                self.ledger.finish(lease, waiting="、".join(waiting) or None)
        except StaleLease:
            raise
        except Exception as exc:
            # A committed release is authoritative even if the response was lost.
            with suppress(StaleLease):
                stage = state.failed or "发布"
                self.ledger.finish(lease, error=f"{stage} 失败 ({type(exc).__name__})")
        return self.ledger.status(topic, day)

    def tick(self, now):
        """A new local day starts yesterday's topics. Revisit earlier unfinished work."""
        day = business_day(now, self.timezone)
        keys = {(name, day) for name in self.topics}
        with self.db.tx() as tx:
            keys.update(
                (r["topic"], r["day"])
                for r in tx.all(
                    "SELECT topic,day FROM windows WHERE state!='published' AND day<=?", (day,)
                )
                if r["topic"] in self.topics
            )
        result = []
        for name, date in sorted(keys, key=lambda k: (k[1], k[0])):
            current = self.ledger.status(name, date)
            if current and (current["state"] == "published" or self._waiting_only(current)):
                result.append(current)
                continue
            try:
                result.append(self.run(name, date))
            except (DefinitionError, InputError, Conflict) as exc:
                result.append(dict(topic=name, day=date, state="failed", error=type(exc).__name__))
        return result

    def _waiting_only(self, current):
        if current["state"] != "preparing" or not current["missing"]:
            return False
        pending = {
            p["source"]
            for p in self.handoffs.list(current["topic"], current["day"])
            if p["status"] == "waiting"
        }
        return set(current["missing"]) <= pending
