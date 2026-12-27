"""A trusted Python file declares one topic. Loading a definition does no data I/O."""

import hashlib
import json
import re
import runpy
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from graphlib import CycleError, TopologicalSorter
from pathlib import Path
from typing import Any


class DefinitionError(ValueError):
    """Invalid topic, configuration or dependency graph."""


def identifier(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,62}", value):
        raise DefinitionError("invalid identifier")
    return value


def _columns(**fields):
    for name, value in fields.items():
        if not isinstance(value, str) or not value.strip():
            raise DefinitionError(f"invalid {name}")


def _options(values):
    for key, value in values.items():
        if key in {"batch_size", "timeout"}:
            if type(value) is not int or value <= 0:
                raise DefinitionError(f"invalid {key}")
        elif key not in {"format", "records_path", "params"}:
            raise DefinitionError(f"unsupported option {key}")


@dataclass(frozen=True)
class Task:
    name: str
    kind: str
    inputs: tuple[str, ...] = ()
    config: dict[str, Any] = field(default_factory=dict)
    function: Callable | None = None


def order(tasks: Iterable[Task]) -> dict[str, Task]:
    nodes = {}
    for task in tasks:
        if task.kind not in {"source", "clean", "manual", "tag"}:
            raise DefinitionError(f"unknown capability {task.kind}")
        if identifier(task.name) in nodes:
            raise DefinitionError(f"duplicate task {task.name}")
        nodes[task.name] = task
    for task in nodes.values():
        for key in task.inputs:
            if key not in nodes:
                raise DefinitionError(f"unknown dependency {key}")
    graph = TopologicalSorter({key: task.inputs for key, task in nodes.items()})
    try:
        return {key: nodes[key] for key in graph.static_order()}
    except CycleError as exc:
        raise DefinitionError("cycle in task dependencies") from exc


@dataclass(frozen=True)
class Plan:
    name: str
    title: str
    tasks: Mapping[str, Task]
    required: tuple[str, ...]
    output: str
    fingerprint: str

    @property
    def sources(self):
        return tuple(task.name for task in self.tasks.values() if task.kind == "source")


class Topic:
    """Small composition API. Source and manual references are task names."""

    def __init__(self, name: str, title: str):
        self.name, self.title = identifier(name), title
        self._tasks: list[Task] = []
        self._required: tuple[str, ...] = ()
        self._output = None
        self._origin = ""

    def _add(self, task: Task) -> str:
        self._tasks.append(task)
        return task.name

    @property
    def sources(self):
        return tuple(task.name for task in self._tasks if task.kind == "source")

    def source(self, key: str, **options) -> str:
        _options(options)
        return self._add(Task(key, "source", config=options))

    def manual(self, key: str, source: str, *, column="ioc") -> str:
        _columns(column=column)
        return self._add(Task(key, "manual", (source,), {"column": column}))

    def clean(self, source: str, *, id_column="id", ioc_column="ioc", mapper=None) -> str:
        _columns(id_column=id_column, ioc_column=ioc_column)
        return self._add(
            Task(
                f"clean_{len(self._tasks)}",
                "clean",
                (source,),
                dict(id_column=id_column, ioc_column=ioc_column),
                mapper,
            )
        )

    def tag(
        self,
        records: str,
        label: str,
        *,
        matches: str | None = None,
        when=None,
        alert: bool = False,
    ) -> str:
        _columns(label=label)
        if matches is None and when is None:
            raise DefinitionError("tag needs a lookup or predicate")
        inputs = (records,) if matches is None else (records, matches)
        return self._add(
            Task(f"tag_{len(self._tasks)}", "tag", inputs, dict(label=label, alert=alert), when)
        )

    def publish(self, records: str, *, required: Iterable[str]):
        if self._output is not None:
            raise DefinitionError("one output per topic")
        self._required = tuple(dict.fromkeys(required))
        self._output = records

    def compile(self, catalog: Iterable[str], *, defaults=None, modules=None) -> Plan:
        available = set(catalog)
        defaults, modules = defaults or {}, modules or {}
        _options(defaults)
        for kind, values in modules.items():
            if kind not in {"source", "manual", "clean", "tag"}:
                raise DefinitionError(f"unknown capability {kind}")
            _options(values)
        tasks = order(
            replace(t, config={**defaults, **modules.get(t.kind, {}), **t.config})
            for t in self._tasks
        )
        if self._output not in tasks or tasks[self._output].kind not in {"clean", "tag"}:
            raise DefinitionError("missing output")
        for key in self._required:
            if key not in tasks or tasks[key].kind not in {"source", "manual"}:
                raise DefinitionError(f"unknown required source {key}")
        for t in tasks.values():
            if t.kind == "source" and t.name not in available:
                raise DefinitionError(f"unknown source {t.name}")
            if t.kind in {"manual", "clean"} and tasks[t.inputs[0]].kind != "source":
                raise DefinitionError(f"{t.name} needs raw source")
            if t.kind == "tag":
                if tasks[t.inputs[0]].kind not in {"clean", "tag"}:
                    raise DefinitionError(f"{t.name} needs cleaned records")
                if len(t.inputs) > 1 and tasks[t.inputs[1]].kind not in {"manual", "clean"}:
                    raise DefinitionError(f"{t.name} needs a lookup")
            if t.function is not None and not callable(t.function):
                raise DefinitionError(f"{t.name} needs a callable")
        origin = self._output
        while tasks[origin].kind == "tag":
            origin = tasks[origin].inputs[0]
        if tasks[origin].inputs[0] not in self._required:
            raise DefinitionError("primary source must be required")
        signature = [
            self._origin,
            self.name,
            self._required,
            self._output,
            [(t.name, t.kind, t.inputs, t.config) for t in tasks.values()],
        ]
        fingerprint = hashlib.sha256(json.dumps(signature, sort_keys=True).encode()).hexdigest()
        return Plan(self.name, self.title, tasks, self._required, self._output, fingerprint)


def discover(directory: Path) -> dict[str, Topic]:
    topics = {}
    for path in sorted(Path(directory).glob("*.py")):
        if path.name.startswith("_"):
            continue
        item = runpy.run_path(str(path)).get("topic")
        if not isinstance(item, Topic):
            raise DefinitionError(f"{path.name} must export topic")
        if item.name in topics:
            raise DefinitionError(f"duplicate topic {item.name}")
        item._origin = hashlib.sha256(path.read_bytes()).hexdigest()
        topics[item.name] = item
    return topics
