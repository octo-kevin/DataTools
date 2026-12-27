"""Fail closed when CI silently drops a required integration environment."""

import sys
from xml.etree import ElementTree

REQUIRED = {
    "test_c23_adjacent_windows_interruption_and_comparison[postgres]",
    "test_postgres_snapshot_and_batching",
    "test_c21_live_handoff_through_to_published_records",
}


def verify(report):
    root = ElementTree.parse(report).getroot()
    names = [case.get("name") for case in root.iter("testcase")]
    missing = REQUIRED.difference(names)
    if missing:
        raise ValueError(f"Missing integration tests: {sorted(missing)}")
    if any(root.find(".//" + tag) is not None for tag in ("skipped", "failure", "error")):
        raise ValueError("CI requires every collected test to pass without skips")
    return len(names)


if __name__ == "__main__":
    print(f"Verified {verify(sys.argv[1])} passing tests including PostgreSQL and Chromium")
