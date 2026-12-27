"""Record identity, IOC matching and labels. The existing IOC model plugs in via mapper."""

from collections.abc import Container, Iterable, Iterator

from .spec import Task


class RecordError(ValueError):
    pass


def indicator(value):
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise RecordError("invalid IOC")
    return value.strip()


def clean(task: Task, raw: Iterable[dict]) -> Iterator[dict]:
    source = task.inputs[0]
    for line, row in enumerate(raw, 1):
        try:
            data = task.function(dict(row)) if task.function else row
            key = data[task.config["id_column"]]
            if type(key) not in (str, int) or not str(key).strip() or "\x00" in str(key):
                raise RecordError("invalid identity")
            ioc = indicator(data[task.config["ioc_column"]])
        except (ValueError, TypeError, KeyError) as exc:
            raise RecordError(f"{source} invalid record at {line}") from exc
        yield {
            "id": str(key),
            "ioc": ioc,
            "fields": row,
            "line": line,
            "source": source,
            "labels": [],
            "alerts": [],
        }


def tag(task: Task, rows: Iterable[dict], lookup: Container[str] | None = None) -> Iterator[dict]:
    label = task.config["label"]
    for row in rows:
        match = lookup is None or row["ioc"] in lookup
        if match and (not task.function or task.function(row)):
            alerts = [*row["alerts"], label] if task.config["alert"] else row["alerts"]
            yield {**row, "labels": [*row["labels"], label], "alerts": alerts}
        else:
            yield row
