"""Offline counterexamples for R04 and R12. No live endpoint or database credentials."""

import json
import sqlite3
from contextlib import closing
from functools import partial

import httpx
import pytest

from datatools.inputs import InputError, iter_rows, parse_rows, validate_source

DAY = "2025-03-01"
URL = "https://example.invalid/query"
CSV = {"kind": "get", "location": URL, "format": "csv"}
POST = {"kind": "post", "location": URL, "format": "json", "records_path": "data.records"}
RAW = 'id,ioc,note\r\n01,甲 ,"q,""\r\nend"\r\n02,甲 ,\r\n'.encode()
ROWS = [{"id": "01", "ioc": "甲 ", "note": 'q,"\r\nend'}, {"id": "02", "ioc": "甲 ", "note": ""}]


class Stream(httpx.SyncByteStream):
    def __init__(self, chunks):
        self.chunks = chunks

    def __iter__(self):
        yield from self.chunks


def mock_http(monkeypatch, handler):
    client = partial(httpx.Client, transport=httpx.MockTransport(handler))
    monkeypatch.setattr(httpx, "Client", client)


def test_get_csv_and_history_preserve_original_fields(tmp_path, monkeypatch):
    def serve(request):
        assert request.method == "GET"
        assert request.url.params["date"] == DAY
        assert request.headers["authorization"] == "Bearer synthetic"
        chunks = (RAW[i : i + 1] for i in range(len(RAW)))
        return httpx.Response(200, headers={"Content-Length": str(len(RAW))}, stream=Stream(chunks))

    mock_http(monkeypatch, serve)
    assert list(iter_rows(CSV | {"params": {"date": "{day}"}}, DAY, secret="synthetic")) == ROWS
    for fmt, body in (
        ("csv", b"\xef\xbb\xbf" + RAW),
        ("json", json.dumps(ROWS).encode()),
        ("jsonl", "\n".join(map(json.dumps, ROWS)).encode()),
    ):
        path = tmp_path / fmt
        path.write_bytes(body)
        assert list(iter_rows({"kind": "file", "location": str(path), "format": fmt}, DAY)) == ROWS


def test_csv_large_row_and_empty_table():
    long = b"a" * 100_000
    assert list(parse_rows([b"id,ioc\n01,", long], "csv")) == [{"id": "01", "ioc": long.decode()}]
    assert list(parse_rows([b"id,ioc\n"], "csv")) == []


@pytest.mark.parametrize(
    "body",
    [b"", b"\n", b"id, ", b"id,id\n1,2", b"id,ioc\n1", b"id,ioc\n1,2,3", b'id\n"cut', b"id\n\xff"],
)
def test_bad_csv(body):
    with pytest.raises(InputError):
        list(parse_rows([body], "csv"))


@pytest.mark.parametrize("fmt", ["csv", "json", "jsonl"])
def test_oversize_record_stops_upstream(fmt):
    reads = []

    def chunks():
        yield b'ioc\n"' if fmt == "csv" else (b"[" if fmt == "json" else b"") + b'{"ioc":"'
        for _ in range(100):
            reads.append(True)
            yield b"a" * 65536
        yield b'"' if fmt == "csv" else b'"}' + (b"]" if fmt == "json" else b"")

    with pytest.raises(InputError):
        list(parse_rows(chunks(), fmt))
    assert len(reads) < 32


@pytest.mark.parametrize(
    ("status", "headers"),
    [(302, {"Location": URL + "/next"}), (206, {}), (200, {"Content-Length": "999"}), (200, {})],
)
def test_download_requires_complete_response(monkeypatch, status, headers):
    calls = []

    def serve(request):
        calls.append(request.url)
        return httpx.Response(status, headers=headers, stream=Stream([RAW]))

    mock_http(monkeypatch, serve)
    with pytest.raises(InputError):
        list(iter_rows(CSV, DAY))
    assert calls == [httpx.URL(URL)]


def test_interrupted_response_is_not_eof(monkeypatch):
    def broken():
        yield RAW
        raise httpx.ReadError("synthetic private detail")

    def serve(request):
        return httpx.Response(
            200, headers={"Transfer-Encoding": "chunked"}, stream=Stream(broken())
        )

    mock_http(monkeypatch, serve)
    with pytest.raises(InputError) as exc:
        list(iter_rows(CSV, DAY, secret="synthetic"))
    assert "synthetic" not in str(exc.value)


def test_post_nested_array_is_incremental(monkeypatch):
    reads = []
    row = {"id": "01", "ioc": "甲", "extra": [{"f": 1.2, "v": None}]}
    encoded = json.dumps(row, ensure_ascii=False).encode()
    split = encoded.index("甲".encode()) + 1

    def chunks():
        yield b'{"ignored":[{"data": 0}],"data":{"records":['
        yield encoded[:split]
        yield encoded[split:]
        for _ in range(100):
            reads.append(True)
            yield (b"," + encoded) * 64
        yield b']},"tail":true}'

    def serve(request):
        assert request.method == "POST"
        assert json.loads(request.content) == {"from": DAY, "options": {"filters": [DAY, 7]}}
        return httpx.Response(
            200, headers={"Transfer-Encoding": "chunked"}, stream=Stream(chunks())
        )

    mock_http(monkeypatch, serve)
    params = {"from": "{day}", "options": {"filters": ["{day}", 7]}}
    stream = iter_rows(POST | {"params": params}, DAY)
    assert next(stream) == row
    assert len(reads) < 24
    assert list(stream) == [row] * 6400
    assert params["from"] == "{day}"


def test_empty_array_distinct_from_missing_path():
    assert list(parse_rows([b'{"data":{"records":[]}}'], "json", records_path="data.records")) == []


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b'{"data":{}}',
        b'{"data.records":[]}',
        b'{"data":{"records":{}}}',
        b'{"data":{"records":[],"records":[]}}',
        b'{"data":{"records":[1]}}',
        b'{"data":{"records":[{"id":1,"id":2}]}}',
        b'{"data":{"records":[{"id":1}]}',
        b'{"data":{"records":[{"id":1}]}}{}',
    ],
)
def test_invalid_json_never_completes(body):
    with pytest.raises(InputError):
        list(parse_rows([body], "json", records_path="data.records"))


@pytest.mark.parametrize(
    "body", [b"", b"[]", b'{"i":1}\n{', b'{"a":1,"a":2}', b'{"v":NaN}', b"{}\n\n"]
)
def test_invalid_jsonl(body):
    with pytest.raises(InputError):
        list(parse_rows([body], "jsonl"))


@pytest.mark.parametrize(
    "config",
    [
        CSV | {"kind": "unknown"},
        CSV | {"format": "excel"},
        CSV | {"location": "file:///tmp/x"},
        CSV | {"location": "https://me:synthetic@example.invalid"},
        CSV | {"location": URL + "?token=synthetic"},
        CSV | {"params": {"api_key": "synthetic"}},
        CSV | {"password": "synthetic"},
        POST | {"records_path": "data..records"},
        POST | {"batch_size": True},
        {"kind": "file", "location": "", "format": "csv"},
        {"kind": "postgres", "location": "dbname=test password=synthetic", "table": "src"},
        {"kind": "sqlite", "location": "a", "table": "src; DELETE FROM src"},
        {"kind": "sqlite", "location": "a", "table": "src", "day_column": "1=1"},
    ],
)
def test_reject_config_before_io(config):
    with pytest.raises(InputError) as exc:
        validate_source(config)
    assert "synthetic" not in str(exc.value)


def test_bad_day_and_missing_db_cannot_create_files(tmp_path):
    path = tmp_path / "absent.db"
    cfg = {"kind": "sqlite", "location": str(path), "table": "src"}
    for day in ("2025-02-29", DAY):
        with pytest.raises(InputError):
            list(iter_rows(cfg, day))
    assert not path.exists()


@pytest.mark.parametrize("size", [1, 2, 100])
def test_database_snapshot_preserves_ties_and_range(tmp_path, size):
    path = tmp_path / "source ?#.db"
    cfg = {"kind": "sqlite", "location": str(path), "table": "src", "batch_size": size}
    with closing(sqlite3.connect(path, autocommit=True)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("CREATE TABLE src(id TEXT, business_day TEXT, ioc TEXT)")
        db.executemany(
            "INSERT INTO src VALUES (?, ?, ?)",
            [("c", DAY, "乙"), ("b", DAY, "甲"), ("a", DAY, "甲"), ("d", "2025-03-02", "甲")],
        )
        rows = iter_rows(cfg, DAY)
        first = next(rows)
        db.execute("INSERT INTO src VALUES ('e', ?, '丙')", (DAY,))
        db.execute("UPDATE src SET ioc='丁' WHERE id='c'")
        assert [first, *rows] == [
            {"id": "a", "business_day": DAY, "ioc": "甲"},
            {"id": "b", "business_day": DAY, "ioc": "甲"},
            {"id": "c", "business_day": DAY, "ioc": "乙"},
        ]


@pytest.mark.parametrize("column", ["day_column", "key_column"])
def test_unknown_db_columns_never_become_literals(tmp_path, column):
    path = tmp_path / "db"
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE src(id TEXT, business_day TEXT)")
    with pytest.raises(InputError):
        list(
            iter_rows(
                {"kind": "sqlite", "location": str(path), "table": "src", column: "ghost"}, DAY
            )
        )


def test_postgres_snapshot_and_batching():
    import os
    from uuid import uuid4

    import psycopg
    from psycopg.conninfo import conninfo_to_dict, make_conninfo

    dsn = os.getenv("DATATOOLS_TEST_PG")
    if not dsn:
        pytest.skip("requires a disposable PostgreSQL database")
    settings = conninfo_to_dict(dsn)
    secret = settings.pop("password", None)
    table = f"synthetic_{uuid4().hex}"
    cfg = {
        "kind": "postgres",
        "location": make_conninfo(**settings),
        "table": table,
        "day_column": "d",
        "batch_size": 1,
    }
    with psycopg.connect(dsn, autocommit=True) as db:
        db.execute(f"CREATE TABLE {table} (d date, id int primary key, ioc text)")
        try:
            db.execute(
                f"INSERT INTO {table} VALUES ('2025-03-01',2,'甲'), ('2025-03-01',1,'甲'), ('2025-03-02',3,'乙')"
            )
            rows = iter_rows(cfg, DAY, secret=secret)
            first = next(rows)
            db.execute(f"UPDATE {table} SET ioc = '丙' WHERE id=2")
            assert [first, *rows] == [{"d": DAY, "id": i, "ioc": "甲"} for i in (1, 2)]
        finally:
            db.execute(f"DROP TABLE {table}")


def test_request_timeout_and_plain_parameters(monkeypatch):
    def serve(request):
        assert request.extensions["timeout"]["read"] == 8
        assert request.url.params["passenger"] == "01"
        return httpx.Response(200, content=RAW)

    mock_http(monkeypatch, serve)
    assert list(iter_rows(CSV | {"timeout": 8, "params": {"passenger": "01"}}, DAY)) == ROWS
    for bad in (0, False, -1, "inf"):
        with pytest.raises(InputError):
            validate_source(CSV | {"timeout": bad})


def test_json_unicode_across_chunks():
    valid = rb'[{"literal":"\\ud800","pair":"\ud83d\ude00"}]'
    assert list(parse_rows([bytes([b]) for b in valid], "json")) == [
        {"literal": r"\ud800", "pair": "😀"}
    ]
    for bad in (rb'[{"a":"\ud800"}]', rb'[{"a":"\ud800\u1234"}]'):
        with pytest.raises(InputError):
            list(parse_rows([bad], "json"))
