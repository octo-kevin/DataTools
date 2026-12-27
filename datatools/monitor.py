"""Execution measurements complement the durable publication and consumption records."""

import resource
import shutil
import sys
from contextlib import contextmanager
from datetime import UTC, datetime
from time import perf_counter

from .engine import Run
from .handoff import summary
from .ledger import record_event, window


@contextmanager
def measure(db, lease, stage, inputs):
    start = perf_counter()
    result = {"outputs": 0, "outcome": "completed"}
    try:
        yield result
    except Exception:
        result["outcome"] = "failed"
        raise
    finally:
        elapsed = round(1000 * (perf_counter() - start))
        with db.tx(write=True) as tx:
            record_event(
                tx, lease.key, stage, inputs, result["outputs"], result["outcome"], elapsed
            )


def _details(tx, row, now):
    key = (row["topic"], row["day"])
    item = window(row)
    packages = [
        summary(p)
        for p in tx.all("SELECT * FROM packages WHERE topic=? AND day=? ORDER BY source", key)
    ]
    release = tx.get(
        """SELECT p.batch,d.written FROM published p JOIN drafts d ON p.batch=d.id
                        WHERE p.topic=? AND p.day=?""",
        key,
    )
    batch = release["batch"] if release else None
    states = {"pending": 0, "unknown": 0, "acknowledged": 0}
    if batch:
        for count in tx.all(
            "SELECT status,COUNT(*) AS n FROM outbox WHERE batch=? GROUP BY status", (batch,)
        ):
            states[count["status"]] = count["n"]
    totals = tx.get(
        """SELECT MIN(CASE WHEN outcome='waiting' THEN at_time END) AS start,
                      COUNT(CASE WHEN outcome='failed' THEN 1 END) AS errors FROM task_events
                      WHERE topic=? AND day=?""",
        key,
    )
    events = tx.all(
        """SELECT attempt,stage,inputs,outputs,outcome,elapsed_ms,at_time FROM task_events
                       WHERE topic=? AND day=? ORDER BY seq DESC LIMIT 100""",
        key,
    )
    seconds = 0
    if any(p["status"] == "waiting" for p in packages):
        start = datetime.fromisoformat(totals["start"] or row["updated_at"])
        seconds = max(0, int((now - start).total_seconds()))
    return dict(
        item,
        packages=packages,
        rows=release["written"] if release else 0,
        batch=batch,
        wait_seconds=seconds,
        events=events[::-1],
        errors=totals["errors"],
        alerts=sum(states.values()),
        **states,
    )


def dashboard(service, day, *, now=None):
    Run(day)
    now = now or datetime.now(UTC)
    with service.db.tx() as tx:
        windows = [
            _details(tx, row, now)
            for row in tx.all("SELECT * FROM windows WHERE day=? ORDER BY topic", (day,))
        ]
    units = 1 if sys.platform == "darwin" else 1024
    resources = dict(
        peak_rss_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * units,
        free_bytes=shutil.disk_usage(service.db.root).free,
    )
    return dict(day=day, windows=windows, sources=service.catalog.list(), resources=resources)


def metrics(service, day):
    """Keep per-day, package, credential and IOC values out of time-series labels."""
    data = dashboard(service, day)
    result = [
        "datatools_process_peak_rss_bytes " + str(data["resources"]["peak_rss_bytes"]),
        "datatools_storage_free_bytes " + str(data["resources"]["free_bytes"]),
    ]
    for w in data["windows"]:
        topic = w["topic"]
        for key in ("rows", "errors", "wait_seconds"):
            result.append(f'datatools_{key}{{topic="{topic}"}} {w[key]}')
        result.append(f'datatools_missing_sources{{topic="{topic}"}} {len(w["missing"])}')
        for status in ("pending", "unknown", "acknowledged"):
            result.append(f'datatools_alerts{{topic="{topic}",status="{status}"}} {w[status]}')
        for pkg in w["packages"]:
            label = f'topic="{topic}",source="{pkg["source"]}"'
            if pkg["hit_rate"] is not None:
                result.append(f"datatools_hit_ratio{{{label}}} {pkg['hit_rate']}")
    return "\n".join(result) + "\n"
