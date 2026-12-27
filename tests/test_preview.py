import pytest

from datatools.engine import preview
from datatools.rules import RecordError
from datatools.spec import Topic, discover

DAY = "2026-12-26"
A = [{"id": "r1", "ioc": " x "}, {"id": "r2", "ioc": "x"}, {"id": "r3", "ioc": "y"}]


def topics():
    return {name: t.compile({"A"}) for name, t in discover("topics").items()}


def test_c05_readiness_is_per_topic_and_read_only():
    plans = topics()
    blocked = preview(plans["cross"], DAY, {"A": A})
    other = preview(plans["daily"], DAY, {"A": A})
    assert blocked.missing == ("B",) and not blocked.rows and not blocked.alerts
    assert blocked.queries["B"] == [" x ", "x", "y"]
    assert other.can_publish and [r["id"] for r in other.rows] == ["r1", "r2", "r3"]
    assert not other.alerts
    assert preview(plans["cross"], DAY, {}).missing == ("A", "B")


def test_c04_preview_membership_and_zero():
    plan = topics()["cross"]
    zero = preview(plan, DAY, {"A": A, "B": []})
    assert zero.can_publish and len(zero.rows) == 3 and zero.alerts == []
    assert zero.rates["B"] == 0
    match = preview(plan, DAY, {"A": A, "B": [{"ioc": "x"}, {"ioc": "x"}]})
    assert match.rates == {"B": 0.5}
    assert match.alerts == [("B库命中", "x")]
    assert [(r["id"], r["labels"]) for r in match.rows] == [
        ("r1", ["B库命中"]),
        ("r2", ["B库命中"]),
        ("r3", []),
    ]
    assert preview(plan, DAY, {"A": [], "B": []}).rates["B"] is None
    with pytest.raises(RecordError):
        preview(plan, DAY, {"A": A + [A[0]], "B": []})


def test_c05_optional_and_quality():
    t = Topic("test", "Test")
    a = t.source("A")
    t.source("extra")
    t.publish(t.clean(a), required=[a])
    plan = t.compile({"A", "extra"})
    assert preview(plan, DAY, {"A": A}).can_publish
    failed = preview(plan, DAY, {"A": A}, quality=False)
    assert not failed.missing and not failed.can_publish and not failed.rows
