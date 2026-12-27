"""Replay isolated counterexamples against the same assertions as the green suite."""

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# source, unique original, injected defect, test module, target assertion name
CASES = [
    ("reconcile", "duplicates.add(key)", "pass", "reconcile", "test_c00_same_count"),
    (
        "spec",
        "**defaults, **modules.get(t.kind, {}), **t.config",
        "**t.config, **modules.get(t.kind, {}), **defaults",
        "spec",
        "test_c01_single_entry",
    ),
    (
        "engine",
        "        invoke(task)\n",
        "        invoke(task)\n        if task.name not in run.outputs: break\n",
        "engine",
        "test_c02_wait",
    ),
    ("rules", '"line": line,', '"line": line+1,', "rules", "test_c03_preserve"),
    ("rules", 'lookup is None or row["ioc"] in lookup', "True", "rules", "test_c04_membership"),
    (
        "engine",
        "allowed = run.can_publish and quality",
        "allowed = run.can_publish",
        "preview",
        "test_c05_optional",
    ),
    ("ledger", 'row["expires"] <= at', "False", "ledger", "test_c06_stale_without"),
    (
        "inputs",
        "length is None or total == int(length)",
        "True",
        "inputs",
        "test_download_requires_complete",
    ),
    (
        "handoff",
        '{"ioc": row.get(column)}',
        '{"ioc": row.get(column).strip()}',
        "handoff",
        "test_c08_original",
    ),
    (
        "handoff",
        'lookup.execute("SELECT count(*) FROM keys WHERE matched=1").fetchone()[0]',
        'result["count"]',
        "handoff",
        "test_c09_lost_response",
    ),
    ("web", "if roles and role not in roles:", "if False:", "api", "test_c10_access"),
    (
        "delivery",
        "SELECT * FROM read_json",
        "SELECT * REPLACE ('wrong' AS id) FROM read_json",
        "delivery",
        "test_c11_stage_recovers",
    ),
    (
        "delivery",
        "self._verify_draft(ticket, draft, inputs)",
        "pass",
        "delivery",
        "test_c12_equal_counts",
    ),
    (
        "delivery",
        '"record": json.loads(detail["record"]),',
        '"record": dict(json.loads(detail["record"]),line=0),',
        "delivery",
        "test_c13_read_lineage",
    ),
    (
        "alerts",
        "SET status='unknown',attempts=",
        "SET status='acknowledged',attempts=",
        "alerts",
        "test_c14_sending",
    ),
    (
        "inputs",
        "blocks = _blocks(chunks)",
        "blocks = iter(list(_blocks(chunks)))",
        "inputs",
        "test_post_nested_array",
    ),
    (
        "inputs",
        's."{day_col}" = {bind}',
        's."{day_col}" >= {bind}',
        "inputs",
        "test_database_snapshot",
    ),
    ("platform", "elif current != ref:", "elif False:", "platform", "test_c17_explicit"),
    (
        "rules",
        "if match and (not task.function or task.function(row)):",
        "if match:",
        "platform",
        "test_c18_daily_independence",
    ),
    (
        "catalog",
        'if not row or not row["enabled"]:',
        "if not row:",
        "catalog",
        "test_c19_catalog_references",
    ),
    (
        "monitor",
        "seconds = max(0, int((now - start).total_seconds()))",
        "seconds = 0",
        "monitor",
        "test_c20_wait_release",
    ),
    (
        "web",
        'actor, _ = require(request, "admin")',
        "actor, _ = require(request)",
        "operations",
        "test_c21_api_permissions",
    ),
    ("delivery", "if size > max_bytes:", "if False:", "load", "test_c22_skew_partitioned"),
    ("reconcile", "if fields:", "if False:", "acceptance", "test_c23_adjacent"),
]


def verify(case):
    module, before, after, suite, name = case
    with tempfile.TemporaryDirectory(prefix="fault-") as temp:
        work = Path(temp)
        for folder in ("datatools", "tests", "topics"):
            shutil.copytree(
                ROOT / folder, work / folder, ignore=shutil.ignore_patterns("__pycache__")
            )
        path = work / "datatools" / (module + ".py")
        src = path.read_text()
        if src.count(before) != 1:
            raise ValueError(f"{name}: fault source moved")
        changed = src.replace(before, after)
        compile(changed, str(path), "exec")
        path.write_text(changed)
        env = {
            k: v for k, v in os.environ.items() if not k.startswith(("DATATOOLS_", "PYTHONPATH"))
        }
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "-xq",
                "--tb=short",
                f"tests/test_{suite}.py",
                "-k",
                name,
            ],
            cwd=temp,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            env=env,
            timeout=60,
        )
        matched = f"FAILED tests/test_{suite}.py::{name}" in result.stdout
        evidence = any(
            marker in result.stdout for marker in ("AssertionError", "DID NOT RAISE", "assert ")
        )
        if result.returncode != 1 or not matched or "ERROR " in result.stdout or not evidence:
            raise RuntimeError(f"{name}: target did not catch defect\n{result.stdout[-1200:]}")
        print(f"detected  {name} ({module})", flush=True)


if __name__ == "__main__":
    for fault in CASES:
        verify(fault)
    print(f"{len(CASES)} defects detected")
