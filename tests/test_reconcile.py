from datatools.reconcile import compare


def test_c00_same_count_hides_lost_row():
    rows = [{"id": "r1", "ioc": "x"}, {"id": "r2", "ioc": "x"}]
    assert compare(rows, [rows[0], rows[0]]) == {
        "missing": ["r2"],
        "duplicates": ["r1"],
        "unexpected": [],
        "changed": {},
    }
    assert not any(compare(rows, reversed(rows)).values())


def test_c00_detects_unexpected_and_value_difference():
    expected = [{"id": "a", "labels": ["hit"], "field": None}]
    wrong = [{"id": "a", "labels": []}, {"id": "b"}]
    assert compare(expected, wrong) == {
        "missing": [],
        "duplicates": [],
        "unexpected": ["b"],
        "changed": {"a": ["field", "labels"]},
    }
