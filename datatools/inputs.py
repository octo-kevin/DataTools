"""Read trusted, registered sources. Rows are provisional until the iterator is exhausted."""

import csv
import json
import math
import re
import sqlite3
from collections.abc import Iterable, Iterator
from contextlib import closing
from datetime import date, time
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import httpx
import ijson
import psycopg
from psycopg.conninfo import conninfo_to_dict

_BLOCK = 64 * 1024
_LIMIT = 1024 * 1024
_COMMON = {"kind", "location", "secret_ref", "enabled", "label", "batch_size", "timeout"}
_FORMATS = ("csv", "json", "jsonl")


class InputError(ValueError):
    """Source validation or read failed. Never include data or connection details."""


def _require(condition, message):
    if not condition:
        raise InputError(message)


def _params(value, day):
    if isinstance(value, dict):
        for key in value:
            _require(
                isinstance(key, str)
                and not re.search(
                    "secret|token|password|^pass$|passwd|api.?key|authorization", key, re.I
                ),
                "请求参数名称不合法或含凭据",
            )
        return {key: _params(v, day) for key, v in value.items()}
    if isinstance(value, list):
        return [_params(v, day) for v in value]
    if isinstance(value, str):
        return value.replace("{day}", day)
    _require(value is None or type(value) in (bool, int, float), "请求参数类型错误")
    _require(not isinstance(value, float) or math.isfinite(value), "请求参数非有限")
    return value


def _path(format, records_path):
    _require(format in _FORMATS, "未知输入格式")
    _require(isinstance(records_path, str), "记录路径类型错误")
    if not records_path:
        return []
    parts = records_path.split(".")
    _require(format == "json" and len(parts) <= 64 and all(parts), "记录路径无效")
    return parts


def validate_source(config: dict) -> None:
    """Check only configuration. No file, socket or database is opened."""
    _require(isinstance(config, dict), "来源配置必须为对象")
    kind, location = config.get("kind"), config.get("location")
    _require(
        isinstance(location, str) and location.strip() and "\0" not in location, "缺少来源地址"
    )
    timeout = config.get("timeout", 10)
    _require(type(timeout) is int and 1 <= timeout <= 300, "连接超时应为 1 至 300 秒")
    size = config.get("batch_size", 512)
    _require(type(size) is int and 1 <= size <= 10000, "批量大小应为 1 至 10000")
    if kind in ("sqlite", "postgres"):
        allowed = _COMMON | {"table", "day_column", "key_column"}
        for key, default in (("table", ""), ("day_column", "business_day"), ("key_column", "id")):
            name = config.get(key, default)
            _require(
                isinstance(name, str) and re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]{0,62}", name),
                "表名或列名无效",
            )
        if kind == "postgres":
            try:
                options = conninfo_to_dict(location)
            except psycopg.Error:
                raise InputError("数据库连接配置错误") from None
            _require(
                options.keys() <= {"host", "port", "dbname", "user", "sslmode", "connect_timeout"},
                "数据库连接参数未允许，请使用凭据引用",
            )
    else:
        _require(kind in ("get", "post", "file"), "未知来源类型")
        _path(config.get("format"), config.get("records_path", ""))
        allowed = _COMMON | {"format", "records_path"}
        if kind != "file":
            allowed.add("params")
            try:
                url = httpx.URL(location)
            except (httpx.InvalidURL, ValueError):
                raise InputError("接口地址无效") from None
            _require(
                url.scheme in ("http", "https")
                and url.host
                and not (url.userinfo or url.query or url.fragment),
                "仅允许无内嵌凭据和参数的 HTTP(S) 地址",
            )
            params = config.get("params", {})
            _require(isinstance(params, dict), "请求参数必须为对象")
            _params(params, "")
            if kind == "get":
                _require(
                    not any(isinstance(v, (dict, list)) for v in params.values()),
                    "GET 仅支持标量参数",
                )
    _require(config.keys() <= allowed, "来源含未知参数")


def _blocks(chunks):
    for chunk in chunks:
        _require(isinstance(chunk, bytes), "输入必须是字节流")
        for i in range(0, len(chunk), _BLOCK):
            yield chunk[i : i + _BLOCK]


def _lines(chunks):
    pending = bytearray()
    for chunk in chunks:
        start = 0
        while start < len(chunk):
            end = chunk.find(b"\n", start) + 1
            pending.extend(chunk[start : end or None])
            _require(len(pending) <= _LIMIT, "单行过长")
            if not end:
                break
            yield pending.decode()
            pending.clear()
            start = end
    if pending:
        yield pending.decode()


def _csv(chunks):
    # Limit the entire logical record, including quoted newlines.
    used = 0

    def lines():
        nonlocal used
        for n, line in enumerate(_lines(chunks)):
            used += len(line)
            _require(used <= _LIMIT, "CSV 记录过长")
            yield line if n else line.removeprefix("\ufeff")

    reader = csv.reader(lines(), strict=True)
    header = next(reader, [])
    _require(
        header and all(k.strip() for k in header) and len(set(header)) == len(header),
        "CSV 表头缺失或无效",
    )
    used = 0
    for fields in reader:
        used = 0
        _require(len(fields) == len(header), "CSV 行宽与表头不符")
        yield dict(zip(header, fields, strict=True))


class _Unique(dict):
    def __setitem__(self, key, value):
        _require(key not in self, "JSON 字段重复")
        super().__setitem__(key, value)


def _pairs(pairs):
    result = _Unique()
    for key, value in pairs:
        result[key] = value
    return result


def _jsonl(chunks):
    seen = False
    for line in _lines(chunks):
        row = json.loads(line, object_pairs_hook=_pairs)
        _require(isinstance(row, dict), "JSONL 行必须是对象")
        json.dumps(row, allow_nan=False, ensure_ascii=False).encode()
        seen = True
        yield row
    _require(seen, "JSONL 输入为空")


class _JsonReader:
    """Cap input between events so a single unterminated token cannot grow indefinitely."""

    def __init__(self, chunks):
        self.chunks = chunks
        self.offset = self.last_event = 0
        self.pending = b""

    def _check_pairs(self, data):
        # YAJL silently replaces an unpaired high surrogate. Check escaped
        # code units before accepting the response, even across chunk edges.
        block = self.pending + data
        self.pending = b""
        i = 0
        while (i := block.find(b"\\", i)) >= 0:
            if data and i + 12 > len(block):
                self.pending = block[i:]
                break
            if re.match(rb"\\u[dD][89abAB]", block[i : i + 4]):
                _require(re.match(rb"\\u[dD][c-fC-F]", block[i + 6 : i + 10]), "JSON 代理对无效")
                i += 12
            else:
                i += 2

    def read(self, size):
        if size == 0:
            return b""
        data = next(self.chunks, b"")
        self._check_pairs(data)
        self.offset += len(data)
        _require(self.offset - self.last_event <= _LIMIT + _BLOCK, "JSON 内容过长")
        return data


def _events(reader):
    depth = 0
    for event, value in ijson.basic_parse(reader, use_float=True):
        reader.last_event = reader.offset
        if event in ("start_array", "start_map"):
            depth += 1
            _require(depth <= 64, "JSON 嵌套过深")
        elif event in ("end_array", "end_map"):
            depth -= 1
        yield event, value


def _consume(events, first, reader, builder=None):
    """Drain exactly one subtree, building only selected records."""
    start = reader.offset
    event, value = first
    depth = 0
    while True:
        if builder is not None:
            _require(reader.offset - start <= _LIMIT, "JSON 记录过长")
            builder.event(event, value)
        if event in ("start_array", "start_map"):
            depth += 1
        elif event in ("end_array", "end_map"):
            depth -= 1
        if not depth:
            return
        event, value = next(events)


def _select(events, path, reader):
    event, _ = next(events)
    if path:
        _require(event == "start_map", "记录路径要求对象")
        found = False
        for event, name in events:
            if event == "end_map":
                break
            if name == path[0]:
                _require(not found, "记录路径重复")
                found = True
                yield from _select(events, path[1:], reader)
            else:
                _consume(events, next(events), reader)
        _require(found, "记录路径不存在")
    else:
        _require(event == "start_array", "记录必须是数组")
        for first in events:
            if first[0] == "end_array":
                break
            _require(first[0] == "start_map", "数组元素必须是对象")
            builder = ijson.ObjectBuilder(map_type=_Unique)
            _consume(events, first, reader, builder)
            yield builder.value


def parse_rows(chunks: Iterable[bytes], format: str, *, records_path: str = "") -> Iterator[dict]:
    """Parse a UTF-8 byte stream; validate even the suffix following the selected array."""
    path = _path(format, records_path)
    blocks = _blocks(chunks)
    try:
        if format == "csv":
            yield from _csv(blocks)
        elif format == "jsonl":
            yield from _jsonl(blocks)
        else:
            reader = _JsonReader(blocks)
            events = _events(reader)
            yield from _select(events, path, reader)
            _require(next(events, None) is None, "JSON 尾部异常")
    except InputError:
        raise
    except (csv.Error, ijson.JSONError, ValueError, OverflowError, RecursionError):
        raise InputError("输入编码、格式或完整性校验失败") from None


def _http(config, day, secret):
    params = _params(config.get("params", {}), day)
    headers = {"Accept-Encoding": "identity"}
    if secret is not None:
        headers["Authorization"] = "Bearer " + secret
    method = config["kind"].upper()
    kwargs = {"params": params} if method == "GET" else {"json": params}
    with (
        httpx.Client(
            timeout=config.get("timeout", 10), trust_env=False, follow_redirects=False
        ) as client,
        client.stream(method, config["location"], headers=headers, **kwargs) as response,
    ):
        _require(response.status_code == 200, f"下载失败，HTTP {response.status_code}")
        _require(
            response.headers.get("content-encoding", "identity") == "identity", "响应不支持压缩"
        )
        length = response.headers.get("content-length")
        transfer = response.headers.get("transfer-encoding", "").lower()
        if length is None:
            _require(transfer == "chunked", "响应缺少完整性边界")
        else:
            _require(not transfer and re.fullmatch("[0-9]+", length), "响应长度头异常")
        total = 0
        for part in response.iter_bytes():
            total += len(part)
            yield part
        _require(length is None or total == int(length), "响应长度不符")


def _database(config, day, secret):
    pg = config["kind"] == "postgres"
    day_col = config.get("day_column", "business_day")
    key = config.get("key_column", "id")
    table = config["table"]
    if pg:
        db = psycopg.connect(
            config["location"], password=secret, connect_timeout=config.get("timeout", 10)
        )
    else:
        uri = Path(config["location"]).resolve().as_uri() + "?mode=ro"
        db = sqlite3.connect(uri, uri=True, timeout=config.get("timeout", 10))
    with closing(db):
        if pg:
            db.read_only = True
            db.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
            cursor = db.cursor(name="source_rows")
        else:
            cursor = db.cursor()
        # One statement fixes the snapshot. Qualified identifiers avoid SQLite's
        # fallback from unknown double-quoted columns to string literals.
        bind = "%s" if pg else "?"
        with closing(cursor):
            cursor.execute(
                f'SELECT s.* FROM "{table}" s WHERE s."{day_col}" = {bind} ORDER BY s."{key}"',
                (day,),
            )
            names = [column[0] for column in cursor.description]
            while rows := cursor.fetchmany(config.get("batch_size", 512)):
                for row in rows:
                    record = dict(zip(names, row, strict=True))
                    for k, value in record.items():
                        if isinstance(value, (date, time)):
                            record[k] = value.isoformat()
                        elif isinstance(value, (Decimal, UUID)):
                            record[k] = str(value)
                    json.dumps(record, allow_nan=False)
                    yield record


def iter_rows(config: dict, day: str, *, secret: str | None = None) -> Iterator[dict]:
    validate_source(config)
    try:
        _require(date.fromisoformat(day).isoformat() == day, "业务日格式无效")
        kind = config["kind"]
        path = config.get("records_path", "")
        if kind in ("sqlite", "postgres"):
            yield from _database(config, day, secret)
        elif kind == "file":
            with Path(config["location"]).open("rb") as source:
                chunks = iter(lambda: source.read(_BLOCK), b"")
                yield from parse_rows(chunks, config["format"], records_path=path)
        else:
            with closing(_http(config, day, secret)) as chunks:
                yield from parse_rows(chunks, config["format"], records_path=path)
    except InputError:
        raise
    except (
        OSError,
        httpx.HTTPError,
        httpx.InvalidURL,
        sqlite3.Error,
        psycopg.Error,
        ValueError,
        TypeError,
    ):
        raise InputError("来源读取失败，请检查业务日、连接与数据格式") from None
