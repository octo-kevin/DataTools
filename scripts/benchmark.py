"""Run with python -m scripts.benchmark. Synthetic data, isolated stores, independent checks."""

import argparse
import json
import os
import platform
import resource
import sqlite3
import statistics
import subprocess
import sys
import tempfile
from pathlib import Path
from time import perf_counter

import duckdb

from datatools.db import Database
from datatools.platform import Platform
from datatools.spec import discover

DAY = "2026-01-31"


def trial(rows, batch_size, interrupt=False):
    if rows <= 0:
        raise ValueError("positive size required")
    with tempfile.TemporaryDirectory(prefix="datatools-bench-") as tmp:
        root = Path(tmp)
        path = root / "input.csv"
        with path.open("w") as f:
            f.write("id,ioc,priority\n")
            for i in range(rows):
                key = "x.example" if i % 10 else f"u{i}.example"
                priority = "low" if i % 5 else "high"
                f.write(f"{i},{key},{priority}\n")
        topics = discover(Path(__file__).resolve().parents[1] / "topics")
        app = Platform(Database(root), topics, batch_size=batch_size)
        app.catalog.register(
            "A", dict(kind="file", location=str(path), format="csv"), actor="bench"
        )
        recovery = 0
        checkpoint = 0

        def fault(step):
            if interrupt and step == "after_batch_commit":
                raise InterruptedError

        start = perf_counter()
        result = app.run("daily", DAY, fault=fault)
        if interrupt:
            if result["state"] != "failed":
                raise RuntimeError("expected interruption")
            with app.db.tx() as tx:
                checkpoint = tx.get("SELECT written FROM drafts")["written"]
                if checkpoint != min(batch_size, rows) or tx.get("SELECT * FROM published"):
                    raise RuntimeError("invalid recovery checkpoint")
            resume = perf_counter()
            app = Platform(Database(root), topics, batch_size=batch_size)
            result = app.run("daily", DAY)
            recovery = perf_counter() - resume
        elapsed = perf_counter() - start
        if result["state"] != "published":
            raise RuntimeError("unfinished window")
        count = 0
        for page in app.publisher.pages("daily", DAY):
            for item in page:
                expected = {
                    "id": str(count),
                    "ioc": f"u{count}.example" if count % 10 == 0 else "x.example",
                    "labels": ["重点关注"] if count % 5 == 0 else [],
                }
                if item != expected:
                    raise AssertionError(f"difference at position {count}")
                count += 1
        if count != rows:
            raise AssertionError("missing rows")
        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return dict(
            rows=rows,
            input_bytes=path.stat().st_size,
            batch_size=batch_size,
            elapsed_seconds=elapsed,
            rows_per_second=rows / elapsed,
            verified=count,
            peak_rss_bytes=rss * (1 if sys.platform == "darwin" else 1024),
            interrupted=interrupt,
            checkpoint=checkpoint,
            recovery_seconds=recovery,
            budget="unset",
        )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--rows", type=int, default=10000)
    parser.add_argument("--batches", type=int, nargs="+", default=[128, 512])
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--single", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--interrupt", action="store_true", help=argparse.SUPPRESS)
    opts = parser.parse_args()
    if opts.single:
        print(json.dumps(trial(opts.rows, opts.batches[0], opts.interrupt)))
        return
    report = {
        "environment": dict(
            python=platform.python_version(),
            os=platform.platform(),
            cores=os.cpu_count(),
            sqlite=sqlite3.sqlite_version,
            duckdb=duckdb.__version__,
        ),
        "groups": [],
    }
    for batch in opts.batches:
        command = [
            sys.executable,
            "-m",
            "scripts.benchmark",
            "--single",
            "--rows",
            str(opts.rows),
            "--batches",
            str(batch),
        ]
        runs = [json.loads(subprocess.check_output(command)) for _ in range(opts.repeats)]
        recovery = json.loads(subprocess.check_output([*command, "--interrupt"]))
        rates = [r["rows_per_second"] for r in runs]
        report["groups"].append(
            dict(
                batch_size=batch,
                runs=runs,
                recovery=recovery,
                mean_rate=statistics.mean(rates),
                rate_stdev=statistics.pstdev(rates),
            )
        )
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
