"""C21. Offline assets and synthetic, browser-level API contract tests."""

import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

STATIC = Path(__file__).resolve().parents[1] / "datatools" / "static"
DAY = "2026-01-31"
NEXT = "2026-02-01"
ORIGIN = "http://console.invalid"


def test_console_is_self_contained():
    html = (STATIC / "index.html").read_text()
    assert 'lang="zh-CN"' in html and 'type="password"' in html
    for asset in ("app.js", "style.css"):
        assert f'"/static/{asset}"' in html and (STATIC / asset).stat().st_size
    assert "https://" not in html and "http://" not in html


@pytest.fixture(scope="module")
def browser():
    api = pytest.importorskip("playwright.sync_api")
    with api.sync_playwright() as driver:
        try:
            chrome = driver.chromium.launch()
        except api.Error as error:
            unavailable = (
                "Executable doesn't exist",
                "missing dependencies",
                "error while loading shared libraries",
            )
            if any(marker in str(error) for marker in unavailable):
                pytest.skip("Chromium runtime unavailable")
            raise
        yield chrome
        chrome.close()


class Dashboard:
    """Capture every write. No sockets or credentials are required."""

    def __init__(self):
        self.role = "operator"
        self.expired = False
        self.enabled = True
        self.reject = False
        self.imported = set()
        self.writes = []
        self.reads = []

    def data(self, day):
        done = day in self.imported
        package = dict(
            id=f"pkg-{day}",
            source="B",
            status="waiting",
            query_count=2,
            hit_count=None,
            hit_rate=None,
        )
        if done:
            package.update(status="imported", hit_count=0, hit_rate=0)
        first = dict(
            topic="topic-a",
            title="专题甲",
            updated_at=f"{day}T12:00:00Z",
            required=["A", "B"],
            missing=[] if done else ["B"],
            state="ready" if done else "preparing",
            error=None,
            packages=[package],
            rows=0,
            alerts=0,
            acknowledged=0,
        )
        second = dict(
            first,
            topic="topic-b",
            title="专题乙",
            missing=[],
            required=["A"],
            packages=[],
            state="published",
            rows=1,
            alerts=3,
            acknowledged=1,
        )
        third = dict(
            first,
            topic="topic-c",
            title="专题丙",
            missing=[],
            state="failed",
            error="<b>解析失败</b>",
            packages=[dict(package, id="empty", status="imported", query_count=0, hit_count=0)],
        )
        source = dict(name="A", kind="csv", enabled=self.enabled, topics=["topic-b", "topic-a"])
        return dict(day=day, role=self.role, sources=[source], windows=[first, second, third])

    def respond(self, route):
        req = route.request
        assert req.url.startswith(ORIGIN + "/")
        url = urlsplit(req.url)
        if url.path in {"/", "/static/app.js", "/static/style.css"}:
            return route.fulfill(path=STATIC / (Path(url.path).name or "index.html"))
        assert req.headers.get("authorization") == "Bearer synthetic"
        assert "synthetic" not in req.url
        if self.expired:
            return route.fulfill(status=401, json={"detail": "synthetic"})
        query = parse_qs(url.query)
        day = query.get("day", [DAY])[0]
        if req.method != "GET":
            self.writes.append((req.method, url.path, query, req.post_data_buffer or b""))
            if self.reject:
                return route.fulfill(status=409, json={"detail": "批次已锁定"})
            if req.method == "PATCH":
                self.enabled = req.post_data_json["enabled"]
            else:
                assert req.headers["content-type"] == "application/x-ndjson"
                self.imported.add(day)
            return route.fulfill(json={})
        self.reads.append((url.path, query))
        if url.path == "/api/dashboard":
            return route.fulfill(json=self.data(day))
        if url.path == f"/api/windows/topic-b/{DAY}/records":
            row = dict(id="record-b", ioc="b.invalid", labels=["复核"])
            return route.fulfill(json=dict(items=[row], total=1))
        if url.path == f"/api/packages/pkg-{DAY}/download":
            return route.fulfill(content_type="text/csv", body="ioc\nx\n")
        raise AssertionError(req.url)


@pytest.fixture
def console(browser):
    assert (STATIC / "index.html").is_file()
    server = Dashboard()
    page = browser.new_page(locale="zh-CN")
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.set_default_timeout(3500)
    page.route("**/*", server.respond)
    page.goto(ORIGIN + "/")
    yield page, server
    page.close()
    assert errors == []


def login(page):
    page.get_by_label("访问令牌").fill("synthetic")
    page.get_by_role("button", name="进入控制台").click()
    page.get_by_text("专题甲", exact=True).first.wait_for()


def test_monitor_read_only_and_mobile(console):
    page, server = console
    server.role = "viewer"
    page.set_viewport_size({"width": 360, "height": 800})
    login(page)
    assert page.get_by_label("业务日").input_value() == DAY
    main = page.get_by_role("main")
    assert "缺少 B" in main.inner_text()
    assert "暂无" in main.inner_text() and "0%" not in main.inner_text()
    assert not page.locator('input[type="file"]').count()
    assert not page.get_by_text("下载查询包").count()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.get_by_role("button", name="专题丙").click()
    page.get_by_text("<b>解析失败</b>", exact=True).wait_for()
    assert "不适用" in main.inner_text()
    page.get_by_role("button", name="专题乙").click()
    assert "已确认 1 / 3" in main.inner_text()
    page.get_by_role("button", name="查看明细").click()
    page.get_by_text("b.invalid").wait_for()
    assert "record-b" in main.inner_text() and "复核" in main.inner_text()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.get_by_role("button", name="数据来源").click()
    assert "topic-b" in main.inner_text()
    assert not page.get_by_role("button", name="停用").count()
    page.get_by_role("button", name="退出").click()
    assert page.get_by_label("访问令牌").input_value() == ""
    assert page.evaluate("localStorage.length + sessionStorage.length") == 0
    assert not page.get_by_text("专题甲").count()
    assert not server.writes


def select_file(page, content):
    page.locator('input[type="file"]').set_input_files(
        dict(name="result.jsonl", mimeType="application/octet-stream", buffer=content)
    )


def test_expired_role_discards_data_and_does_not_echo_token(console):
    page, server = console
    login(page)
    page.get_by_role("button", name="数据来源").click()
    assert not page.get_by_role("button", name="停用").count()
    page.get_by_role("button", name="专题看板").click()
    select_file(page, b"x")
    page.get_by_role("button", name="专题乙").click()
    page.get_by_role("button", name="专题甲").click()
    assert page.get_by_role("button", name="提交入库").is_disabled()
    server.expired = True
    page.get_by_role("button", name="刷新").click()
    page.get_by_label("访问令牌").wait_for()
    assert "synthetic" not in page.content() and "pkg-" + DAY not in page.content()
    assert page.get_by_label("访问令牌").input_value() == ""


def test_switch_day_then_replay_old_file_and_confirm_empty(console):
    page, server = console
    login(page)
    assert not page.get_by_role("button", name="停用").count()
    with page.expect_download() as saved:
        page.get_by_role("button", name="下载查询包").click()
    assert saved.value.path().read_bytes() == b"ioc\nx\n"
    assert server.reads[-1][1] == {"topic": ["topic-a"], "day": [DAY]}
    submit = page.get_by_role("button", name="提交入库")
    select_file(page, b'{"ioc":"old"}\n')
    old = submit.element_handle()
    page.get_by_label("业务日").fill(NEXT)
    page.get_by_text("pkg-" + NEXT, exact=True).wait_for()
    assert submit.is_disabled()
    old.evaluate("button => button.click()")
    select_file(page, b"")
    confirmations = []
    page.once("dialog", lambda box: (confirmations.append(box.message), box.dismiss()))
    submit.click()
    assert len(confirmations) == 1
    assert NEXT in confirmations[0] and "零命中" in confirmations[0]
    assert not server.writes
    page.once("dialog", lambda box: box.accept())
    submit.click()
    page.get_by_text("0%", exact=True).wait_for()
    assert server.writes == [
        ("PUT", f"/api/packages/pkg-{NEXT}/results", {"day": [NEXT], "topic": ["topic-a"]}, b"")
    ]
    assert "已就绪" in page.get_by_role("main").inner_text()
    assert not page.locator('input[type="file"]').count()
    page.get_by_label("业务日").fill(DAY)
    page.get_by_text("pkg-" + DAY, exact=True).wait_for()
    assert "0%" not in page.get_by_role("main").inner_text()


def test_rejection_keeps_waiting_and_source_uses_server_state(console):
    page, server = console
    server.role = "admin"
    server.reject = True
    login(page)
    content = b'{"ioc":"x"}\n'
    select_file(page, content)
    page.get_by_role("button", name="提交入库").click()
    page.get_by_text("批次已锁定").first.wait_for()
    assert server.writes[0][-1] == content
    assert "暂无" in page.get_by_role("main").inner_text()
    page.get_by_role("button", name="数据来源").click()
    disable = page.get_by_role("button", name="停用")
    disable.click()
    page.get_by_text("批次已锁定").first.wait_for()
    assert disable.is_visible() and server.enabled
    server.reject = False
    disable.click()
    page.get_by_role("button", name="启用").wait_for()
    assert server.writes[-1][:3] == ("PATCH", "/api/sources/A", {})
    assert json.loads(server.writes[-1][-1]) == {"enabled": False}
    assert server.reads[-1] == ("/api/dashboard", {"day": [DAY]})


def test_c21_live_handoff_through_to_published_records(browser, tmp_path):
    """A real loopback server. The other tests intentionally isolate UI contracts."""
    import os
    import socket
    import threading
    import time
    from datetime import UTC, datetime

    import uvicorn

    from datatools.cli import _demo
    from datatools.db import Database
    from datatools.engine import business_day
    from datatools.platform import Platform
    from datatools.spec import discover
    from datatools.web import create_app

    app = Platform(Database(tmp_path), discover("topics"))
    day = business_day(datetime.now(UTC))
    _demo(app, day)
    service = create_app(app, {"synthetic-token": ("demo", "admin")})
    server = uvicorn.Server(uvicorn.Config(service, log_level="error", access_log=False))
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        page = browser.new_page(viewport={"width": 1320, "height": 920})
        page.set_default_timeout(5000)
        try:
            for _ in range(500):
                if server.started:
                    break
                time.sleep(0.01)
            assert server.started
            page.goto(f"http://127.0.0.1:{port}/")
            page.get_by_label("访问令牌").fill("synthetic-token")
            page.get_by_role("button", name="进入控制台").click()
            page.get_by_text("缺少 B").wait_for()
            assert page.get_by_label("业务日").input_value() == day
            with page.expect_download() as download:
                page.get_by_role("button", name="下载查询包").click()
            assert download.value.path().read_text().splitlines() == [
                "ioc",
                "x.example",
                "x.example",
                "y.example",
            ]
            select_file(page, (tmp_path / "samples" / day / "hits.jsonl").read_bytes())
            page.get_by_role("button", name="提交入库").click()
            page.get_by_text("50%", exact=True).wait_for()
            page.get_by_role("button", name="查看明细").click()
            page.get_by_text("y.example", exact=True).wait_for()
            assert page.get_by_text("B库命中", exact=True).count() == 2
            assert "已确认 0 / 1" in page.locator(".results").inner_text()
            assert "运行明细" in page.locator(".detail").inner_text()
            page.locator("summary").click()
            assert "待发送 1" in page.locator(".timeline").inner_text()
            if folder := os.environ.get("DATATOOLS_SCREENSHOTS"):
                page.screenshot(path=Path(folder) / "console.png", full_page=True)
            page.set_viewport_size({"width": 360, "height": 860})
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            page.get_by_role("button", name="数据来源").click()
            page.get_by_role("button", name="停用").click()
            page.get_by_role("button", name="启用").wait_for()
            assert app.catalog.list()[0]["enabled"] is False
        finally:
            page.close()
            server.should_exit = True
            thread.join(5)
            assert not thread.is_alive()


def test_c13_page_sizes_follow_actual_returned_rows(console):
    page, server = console
    offsets = []

    def small_page(route):
        query = parse_qs(urlsplit(route.request.url).query)
        offset = int(query["offset"][0])
        offsets.append(offset)
        row = dict(id=str(offset), ioc=f"row-{offset}", labels=[])
        route.fulfill(json=dict(items=[row], total=3))

    page.route("**/records?*", small_page)
    login(page)
    page.get_by_role("button", name="专题乙").click()
    page.get_by_role("button", name="查看明细").click()
    page.get_by_text("row-0").wait_for()
    for action, expected in [("下一页", 1), ("下一页", 2), ("上一页", 1), ("上一页", 0)]:
        page.get_by_role("button", name=action).click()
        page.locator("tbody").wait_for()
        page.wait_for_function("document.querySelector('main').inert === false")
        assert offsets[-1] == expected
