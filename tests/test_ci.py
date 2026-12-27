import pytest

from scripts.check_ci import verify

POSTGRES = "test_c23_adjacent_windows_interruption_and_comparison[postgres]"
CHROME = "test_c21_live_handoff_through_to_published_records"


@pytest.mark.parametrize("omitted", [POSTGRES, CHROME, "test_postgres_snapshot_and_batching", None])
def test_ci_requires_actual_full_suite(tmp_path, omitted):
    report = tmp_path / "results.xml"

    def write(skip=False):
        cases = "".join(
            f'<testcase name="{n}"></testcase>'
            for n in (POSTGRES, CHROME, "test_postgres_snapshot_and_batching")
            if n != omitted
        )
        if skip:
            cases += '<testcase name="additional"><skipped /></testcase>'
        report.write_text(f"<testsuites><testsuite>{cases}</testsuite></testsuites>")

    write()
    if omitted is not None:
        with pytest.raises(ValueError):
            verify(report)
    else:
        assert verify(report) == 3
        write(skip=True)
        with pytest.raises(ValueError):
            verify(report)
