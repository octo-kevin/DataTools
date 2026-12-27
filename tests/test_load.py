from concurrent.futures import ThreadPoolExecutor

import pytest

from datatools.db import encode
from tests.test_platform import DAY, setup


@pytest.mark.parametrize("size,partitions,workers", [(1, 1, 1), (2, 2, 1), (128, 2, 2)])
def test_c22_skew_partitioned_and_slow_reader(tmp_path, size, partitions, workers, monkeypatch):
    app, path = setup({"root": tmp_path}, batch_size=size)
    expected = [
        dict(id=str(i), ioc="x" if i % 11 else f"{i}.example", labels=[] if i % 5 else ["重点关注"])
        for i in range(73)
    ]
    days = [DAY, "2026-12-27"][:partitions]
    for j, day in enumerate(days):
        path.with_name(day + ".csv").write_text(
            "id,ioc,priority\n"
            + "".join(
                f"{i},{r['ioc']},{'high' if i % 5 == 0 else 'low'}\n"
                for i, r in enumerate(expected)
                if i % partitions == j
            )
        )
    with ThreadPoolExecutor(workers) as pool:
        assert all(r["state"] == "published" for r in pool.map(lambda d: app.run("daily", d), days))
    original = app.publisher.records
    requests = []

    def fetch(*args, **kwargs):
        requests.append(kwargs["limit"])
        return original(*args, **kwargs)

    monkeypatch.setattr(app.publisher, "records", fetch)
    observed = []
    for j, day in enumerate(days):
        requests.clear()
        stream = app.publisher.pages("daily", day, limit=size, max_bytes=180)
        assert requests == []
        first = next(stream)
        assert requests == [size]
        assert first == expected[j : j + len(first) * partitions : partitions]
        observed.extend(first)
        for batch in stream:
            assert 0 < len(batch) <= size and len(encode(batch).encode()) <= 180
            observed.extend(batch)
    assert sorted(observed, key=lambda r: int(r["id"])) == expected
    with pytest.raises(ValueError):
        next(app.publisher.pages("daily", DAY, max_bytes=4))


def test_c22_benchmark_reports_recovery_and_verified_outputs():
    from scripts.benchmark import trial

    result = trial(47, 8, interrupt=True)
    assert result["rows"] == result["verified"] == 47
    assert (
        result["recovery_seconds"] > 0 and result["elapsed_seconds"] >= result["recovery_seconds"]
    )
    assert (
        result["input_bytes"] > 0 and result["peak_rss_bytes"] > 0 and result["rows_per_second"] > 0
    )
    assert result["budget"] == "unset" and result["batch_size"] == 8
