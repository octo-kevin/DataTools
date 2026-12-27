"""Local development, registered sources, daily execution and the operations console."""

import argparse
import json
import os
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from .db import Database, encode
from .engine import Run, business_day
from .ledger import Conflict
from .monitor import dashboard
from .platform import Platform
from .spec import discover


def access():
    keys = {}
    for role in ("admin", "operator", "viewer"):
        token = os.environ.get(f"DATATOOLS_{role.upper()}_TOKEN")
        if token:
            if token in keys or not token.isascii() or not token.isprintable() or " " in token:
                raise ValueError("invalid token configuration")
            keys[token] = (role, role)
    if not keys:
        raise ValueError("configure at least one access token")
    return keys


def _demo(app, day):
    Run(day)
    folder = app.db.root / "samples"
    config = dict(kind="file", location=str(folder / "{day}" / "A.csv"), format="csv")
    known = app.catalog.configs()
    if known and known != {"A": config}:
        raise Conflict("demo requires isolated data")
    inputs = {
        "A.csv": "id,ioc,priority\na,x.example,low\nb,x.example,high\nc,y.example,low\n",
        "hits.jsonl": '{"ioc":"x.example"}\n' * 2,
        "empty.jsonl": "",
    }
    target = folder / day
    target.mkdir(mode=0o700, parents=True, exist_ok=True)
    for name, text in inputs.items():
        path = target / name
        if path.exists():
            if path.read_text() != text:
                raise Conflict("different demo data already exists")
        else:
            with path.open("x") as f:
                f.write(text)
    if not known:
        app.catalog.register("A", config, actor="demo")
    for topic in ("cross", "daily"):
        app.run(topic, day)
    return dashboard(app, day)


def _parser():
    parser = argparse.ArgumentParser(prog="python -m datatools")
    parser.add_argument("--root", type=Path, default=Path(".datatools"))
    parser.add_argument("--topics", type=Path, default=Path("topics"))
    parser.add_argument("--timezone", default="Asia/Shanghai")
    parser.add_argument("--batch-size", type=int, default=512)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("demo", "status"):
        commands.add_parser(name).add_argument("--day")
    source = commands.add_parser("register")
    source.add_argument("name")
    source.add_argument("config", type=Path)
    for name in ("run", "history"):
        sub = commands.add_parser(name)
        sub.add_argument("topic")
        sub.add_argument("day")
        if name == "history":
            sub.add_argument("source")
    worker = commands.add_parser("worker")
    worker.add_argument("--once", action="store_true")
    worker.add_argument("--interval", type=int, default=60)
    commands.add_parser("serve").add_argument("--port", type=int, default=8765)
    return parser


def _execute(args):
    action = args.command
    dsn = os.getenv("DATATOOLS_DSN")
    if action == "demo" and (dsn or args.topics != Path("topics")):
        raise ValueError("demo requires local defaults")
    topics = discover(args.topics)
    if not topics:
        raise ValueError("no topic definitions")
    app = Platform(
        Database(args.root, dsn=dsn), topics, timezone=args.timezone, batch_size=args.batch_size
    )
    if action == "serve":
        import uvicorn

        from .web import create_app

        uvicorn.run(create_app(app, access()), host="127.0.0.1", port=args.port, access_log=False)
        return 0
    if action == "worker":
        if args.interval <= 0:
            raise ValueError("invalid interval")
        while True:
            states = app.tick(datetime.now(UTC))
            print(encode(states), flush=True)
            if args.once:
                return int(any(s["state"] == "failed" for s in states))
            time.sleep(args.interval)
    if action == "register":
        app.catalog.register(args.name, json.loads(args.config.read_text()), actor="local")
        result = app.catalog.list()
    elif action == "history":
        result = app.import_history(args.topic, args.day, args.source, actor="local")
    elif action == "run":
        result = app.run(args.topic, args.day)
    else:
        day = args.day or business_day(datetime.now(UTC), args.timezone)
        result = _demo(app, day) if action == "demo" else dashboard(app, day)
    print(encode(result))
    return int(
        isinstance(result, dict)
        and (
            result.get("state") == "failed"
            or any(r["state"] == "failed" for r in result.get("windows", []))
        )
    )


def main(argv=None):
    args = _parser().parse_args(argv)
    try:
        return _execute(args)
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        # Do not expose source URLs, filenames, row values or connection strings.
        print(
            f"{args.command} 未完成 ({type(exc).__name__})，请检查配置、权限与窗口状态。",
            file=sys.stderr,
        )
        return 1
