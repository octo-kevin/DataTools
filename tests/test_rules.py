import pytest

from datatools.rules import RecordError, clean, tag
from datatools.spec import Task


def mapped():
    return Task(
        "map",
        "clean",
        ("A",),
        {"id_column": "id", "ioc_column": "ioc"},
        lambda raw: {**raw, "ioc": raw.get("original")},
    )


def test_c03_preserve_identity_and_raw_fields():
    raw = {"original": " x ", "id": 1, "weight": 0}
    result = list(clean(mapped(), [raw, {"id": 2, "original": "x"}]))
    assert [(r["id"], r["ioc"]) for r in result] == [("1", "x"), ("2", "x")]
    assert result[0]["fields"] == raw
    assert result[0]["source"] == "A" and result[0]["line"] == 1
    assert result[1]["line"] == 2


@pytest.mark.parametrize(
    "value",
    [
        {},
        {"id": "a", "original": ""},
        {"id": "", "original": "x"},
        {"id": None, "original": "x"},
        {"id": "a", "original": ["x"]},
    ],
)
def test_c03_invalid_row(value):
    with pytest.raises(RecordError, match="A.*1"):
        list(clean(mapped(), [value]))


def test_c04_membership_not_join_and_rule_composition():
    raw = [
        {"id": "r1", "original": "x"},
        {"id": "r2", "original": "x"},
        {"id": "r3", "original": "y"},
    ]
    rows = list(clean(mapped(), raw))
    one = Task("t1", "tag", ("map", "B"), dict(label="match", alert=True))
    tagged = list(tag(one, rows, ["x", "x"]))
    assert [(r["id"], r["labels"], r["alerts"]) for r in tagged] == [
        ("r1", ["match"], ["match"]),
        ("r2", ["match"], ["match"]),
        ("r3", [], []),
    ]
    rule = Task(
        "t2", "tag", ("t1",), dict(label="special", alert=False), lambda row: row["id"] == "r2"
    )
    result = list(tag(rule, tagged))
    assert result[1]["labels"] == ["match", "special"] and result[1]["alerts"] == ["match"]
    assert rows[0]["labels"] == [] and tagged[1]["labels"] == ["match"]
