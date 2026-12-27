"""Executable checks for SDD traceability from requirements through fault detection."""

import graphlib
import re
from pathlib import Path

from scripts.verify_faults import CASES

ROOT = Path(__file__).resolve().parents[1]
PLAN = ROOT / "docs" / "plan"


def rows(name, prefix):
    found = {}
    for line in (PLAN / name).read_text().splitlines():
        if re.match(r"^\| " + prefix + r"\d\d\b", line):
            columns = [s.strip() for s in line.strip("|").split("|")]
            key = columns[0][:3]
            assert key not in found and all(columns)
            found[key] = columns
    return found


def test_spec_task_test_and_defect_map():
    req = rows("spec.md", "R")
    tasks = rows("tasks.md", "T")
    checks = rows("tdd.md", "C")
    assert set(req) == {f"R{i:02}" for i in range(1, 14)}
    assert set(tasks) == {f"T{i:02}" for i in range(24)}
    assert set(checks) == {f"C{i:02}" for i in range(24)}
    planned = {(r, t) for r, v in req.items() for t in re.findall(r"T\d\d", v[-1])}
    actual = {(r, t) for t, v in tasks.items() for r in re.findall(r"R\d\d", v[1])}
    assert planned == actual
    assert {r for r, t in planned} == set(req) and {t for r, t in actual} == set(tasks)
    graph = {k: re.findall(r"T\d\d", v[2]) for k, v in tasks.items()}
    assert set(graphlib.TopologicalSorter(graph).static_order()) == set(tasks)
    assert all(parent < child for child, parents in graph.items() for parent in parents)
    assert len(CASES) == len(checks)
    for i, (module, original, _, suite, test) in enumerate(CASES):
        assert f"def {test}" in (ROOT / f"tests/test_{suite}.py").read_text()
        assert (ROOT / f"datatools/{module}.py").read_text().count(original) == 1
        assert f"| C{i:02} " in (ROOT / "docs/verification/README.md").read_text()


def test_local_doc_links():
    pages = {ROOT / "README.md", *(ROOT / "docs").rglob("*.md")}
    for path in pages:
        text = path.read_text()
        for link in re.findall(r"\]\(([^)]+)\)", text):
            if "://" in link:
                continue
            target, _, anchor = link.partition("#")
            dest = (path.parent / target).resolve() if target else path
            assert dest.is_relative_to(ROOT) and dest.is_file(), (path, link)
            if anchor:
                headings = re.findall(r"^#{1,6} (.+)$", dest.read_text(), re.M)
                assert anchor in {
                    re.sub(r"[^\w\- ]", "", s).lower().replace(" ", "-") for s in headings
                }, (path, link)
