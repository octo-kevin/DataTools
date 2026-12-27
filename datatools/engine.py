"""Task scheduling independent of data transport, execution and storage."""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from .rules import RecordError, clean, indicator, tag
from .spec import Plan, Task


def business_day(now: datetime, timezone="Asia/Shanghai") -> str:
    if now.utcoffset() is None:
        raise ValueError("scheduled time needs a timezone")
    return (now.astimezone(ZoneInfo(timezone)).date() - timedelta(days=1)).isoformat()


@dataclass(frozen=True)
class Context:
    day: str
    inputs: tuple[Any, ...]


@dataclass
class Run:
    day: str
    outputs: dict[str, Any] = field(default_factory=dict)
    failed: str | None = None
    missing: tuple[str, ...] = ()
    can_publish: bool = False

    def __post_init__(self):
        if date.fromisoformat(self.day).isoformat() != self.day:
            raise ValueError("expected YYYY-MM-DD")


def advance(plan: Plan, run: Run, execute: Callable[[Task, Context], Any], *, deliver=False) -> Run:
    """None means waiting. An empty dataset is a completed input."""
    run.failed = None
    run.can_publish = False

    def invoke(task):
        if task.name in run.outputs or not all(k in run.outputs for k in task.inputs):
            return
        ctx = Context(run.day, tuple(run.outputs[k] for k in task.inputs))
        try:
            output = execute(task, ctx)
        except Exception:
            run.failed = task.name
            raise
        if output is not None:
            run.outputs[task.name] = output

    for task in plan.tasks.values():
        invoke(task)
    run.missing = tuple(k for k in plan.required if k not in run.outputs)
    run.can_publish = not run.missing and plan.output in run.outputs
    if deliver and run.can_publish:
        # Reserved keys cannot clash with names in a topic file.
        invoke(Task("$stage", "stage", (plan.output,)))
        invoke(Task("$publish", "publish", ("$stage",)))
    return run


@dataclass
class Preview:
    missing: tuple[str, ...]
    can_publish: bool
    rows: list[dict]
    alerts: list[tuple[str, str]]
    queries: dict[str, list]
    rates: dict[str, float | None]


def preview(plan: Plan, day: str, inputs: dict, *, quality=True) -> Preview:
    """Offline inspection for small fixtures. Missing imports differ from empty results."""
    queries = {}
    rates = {}

    def perform(task: Task, ctx: Context):
        if task.kind == "source":
            return inputs.get(task.name, None if task.name in plan.required else [])
        rows = ctx.inputs[0]
        if task.kind == "manual":
            values = queries[task.name] = [row[task.config["column"]] for row in rows]
            if task.name not in inputs:
                return None if task.name in plan.required else []
            keys = {indicator(v) for v in values}
            hits = {indicator(row["ioc"]) for row in inputs[task.name]} & keys
            rates[task.name] = len(hits) / len(keys) if keys else None
            return [{"ioc": key} for key in hits]
        if task.kind == "clean":
            return list(clean(task, rows))
        lookup = {row["ioc"] for row in ctx.inputs[1]} if len(ctx.inputs) > 1 else None
        return list(tag(task, rows, lookup))

    run = advance(plan, Run(day), perform)
    allowed = run.can_publish and quality
    rows = run.outputs[plan.output] if allowed else []
    if len({row["id"] for row in rows}) != len(rows):
        raise RecordError("duplicate record id")
    alerts = sorted({(rule, row["ioc"]) for row in rows for rule in row["alerts"]})
    return Preview(run.missing, allowed, rows, alerts, queries, rates)
