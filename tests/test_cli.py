import json
from datetime import UTC, datetime

import pytest

from datatools.cli import access, main
from datatools.engine import business_day


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    for k in ["DSN", "ADMIN_TOKEN", "OPERATOR_TOKEN", "VIEWER_TOKEN", "ACCESS_JSON"]:
        monkeypatch.delenv("DATATOOLS_" + k, raising=False)


def test_cli_demo_status_and_safe_restart(tmp_path, capsys):
    args = ["--root", str(tmp_path)]
    assert main(args + ["demo", "--day", "2025-03-01"]) == 0
    demo = json.loads(capsys.readouterr().out)
    assert demo["day"] == "2025-03-01"
    assert [r["state"] for r in demo["windows"]] == ["preparing", "published"]
    pid = demo["windows"][0]["packages"][0]["id"]
    assert (tmp_path / "samples/2025-03-01/hits.jsonl").is_file()
    assert main(args + ["demo", "--day", "2025-03-01"]) == 0
    capsys.readouterr()
    assert main(args + ["status", "--day", "2025-03-01"]) == 0
    assert json.loads(capsys.readouterr().out)["windows"][0]["packages"][0]["id"] == pid
    assert main(args + ["demo"]) == 0
    assert json.loads(capsys.readouterr().out)["day"] == business_day(datetime.now(UTC))
    assert main(args + ["worker", "--once"]) == 0
    assert json.loads(capsys.readouterr().out)[0]["state"] == "preparing"


def test_cli_no_unintended_demo_writes_and_redacted_errors(tmp_path, monkeypatch, capsys):
    args = ["--root", str(tmp_path)]
    source = tmp_path / "source.json"
    source.write_text('{"kind":"file","location":"private","format":"csv"}')
    assert main(args + ["register", "A", str(source)]) == 0
    assert main(args + ["demo"]) == 1
    assert main(args + ["run", "daily", "2026-12-01"]) == 1
    source.write_text('{"password":"synthetic-key"}')
    assert main(args + ["register", "A", str(source)]) == 1
    monkeypatch.setenv("DATATOOLS_DSN", "synthetic-password")
    assert main(args + ["demo"]) == 1
    out = capsys.readouterr()
    assert not any(s in out.err + out.out for s in ("private", "synthetic"))
    assert not (tmp_path / "samples").exists()


def test_cli_access_missing_or_ambiguous(monkeypatch):
    with pytest.raises(ValueError):
        access()
    monkeypatch.setenv("DATATOOLS_ADMIN_TOKEN", "test-access")
    assert access() == {"test-access": ("admin", "admin")}
    monkeypatch.setenv("DATATOOLS_VIEWER_TOKEN", "test-access")
    with pytest.raises(ValueError):
        access()
