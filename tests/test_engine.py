from datetime import UTC, datetime

import pytest

from datatools.engine import Run, advance, business_day
from datatools.spec import Topic


def spec():
    topic = Topic("daily", "核验")
    a = topic.source("A")
    b = topic.manual("B", a)
    clean = topic.clean(a)
    tagged = topic.tag(clean, "match", matches=b, alert=True)
    topic.publish(tagged, required=[a, b])
    return topic.compile({"A"})


def test_c02_wait_does_not_block_other_branch_or_drift_over_midnight():
    plan = spec()
    now = datetime(2026, 1, 1, 16, tzinfo=UTC)
    assert business_day(now, "Asia/Shanghai") == "2026-01-01"
    assert business_day(now, "UTC") == "2025-12-31"
    with pytest.raises(ValueError):
        business_day(now.replace(tzinfo=None))
    run = Run("2026-01-01")
    calls = []

    def execute(task, ctx):
        calls.append((task.name, ctx.day))
        return None if task.name == "B" else task.name

    advance(plan, run, execute)
    assert run.missing == ("B",)
    assert calls == [("A", "2026-01-01"), ("B", "2026-01-01"), ("clean_2", "2026-01-01")]
    assert not run.can_publish

    def resume(task, ctx):
        assert ctx.day == "2026-01-01"
        if task.name == "B":
            assert ctx.inputs == ("A",)
            return ()
        assert task.kind == "tag" and ctx.inputs == ("clean_2", ())
        return "tagged"

    advance(plan, run, resume)
    assert run.can_publish and run.outputs[plan.output] == "tagged"
    advance(plan, run, lambda *_: pytest.fail("already completed tasks ran again"))


def test_c02_error_context_and_retry_only_failed_node():
    plan = spec()
    run = Run("2026-01-01")

    def fail(task, ctx):
        if task.name == "B":
            raise RuntimeError("value must not leak")
        return []

    with pytest.raises(RuntimeError):
        advance(plan, run, fail)
    assert run.failed == "B" and not run.can_publish
    assert "A" in run.outputs
    advance(plan, run, lambda task, ctx: [])
    assert run.failed is None and run.can_publish


def test_c02_storage_uses_same_executor_after_all_required_inputs():
    topic = Topic("daily", "统一任务")
    a = topic.source("A")
    # B gates delivery even when it is not a dependency of the output mapper.
    b = topic.manual("B", a)
    topic.publish(topic.clean(a), required=[a, b])
    plan = topic.compile({"A"})
    calls = []

    def execute(task, ctx):
        calls.append((task.kind, ctx.inputs))
        return None if task.kind == "manual" else task.kind

    run = Run("2026-01-01")
    advance(plan, run, execute, deliver=True)
    assert [kind for kind, _ in calls] == ["source", "manual", "clean"]
    run.outputs["B"] = "receipt"
    advance(plan, run, execute, deliver=True)
    assert calls[3:] == [("stage", ("clean",)), ("publish", ("stage",))]
    advance(plan, run, execute, deliver=True)
    assert len(calls) == 5
