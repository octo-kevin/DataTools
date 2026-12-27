from pathlib import Path

import pytest

from datatools.spec import DefinitionError, Task, Topic, discover, order

SINGLE = """
from datatools.spec import Topic
topic = Topic('public', '独立专题')
a = topic.source('A', batch_size=2)
data = topic.clean(a, id_column='key')
topic.publish(data, required=[a])
"""


def test_c01_single_entry_and_config(tmp_path: Path):
    (tmp_path / "second.py").write_text(SINGLE)
    plan = discover(tmp_path)["public"].compile(
        {"A"},
        defaults={"batch_size": 50, "timeout": 8},
        modules={"source": {"batch_size": 25, "timeout": 10}},
    )
    assert plan.required == ("A",)
    assert list(plan.tasks) == ["A", "clean_1"]
    assert plan.tasks["A"].config == {"batch_size": 2, "timeout": 10}
    assert plan.tasks["clean_1"].inputs == ("A",)
    assert plan.tasks["clean_1"].config["batch_size"] == 50
    with pytest.raises(DefinitionError, match="A"):
        discover(tmp_path)["public"].compile({"B"})
    (tmp_path / "third.py").write_text(SINGLE)
    with pytest.raises(DefinitionError, match="public"):
        discover(tmp_path)


def test_c01_invalid_cycle_or_missing_dependency():
    with pytest.raises(DefinitionError, match="cycl"):
        order([Task("x", "clean", ("y",)), Task("y", "clean", ("x",))])
    with pytest.raises(DefinitionError, match="unknown"):
        order([Task("x", "clean", ("no_such_node",))])
    with pytest.raises(DefinitionError, match="unknown"):
        order([Task("x", "unsupported")])


def test_c01_invalid_required_or_override():
    def spec(**config):
        t = Topic("one", "One")
        a = t.source("A", **config)
        t.publish(t.clean(a), required=["missing"])
        return t

    with pytest.raises(DefinitionError, match="missing"):
        spec().compile({"A"})
    with pytest.raises(DefinitionError, match="secret"):
        spec(secret="never")
    with pytest.raises(DefinitionError, match="batch_size"):
        spec(batch_size=-1)
    with pytest.raises(DefinitionError, match="id_column"):
        t = Topic("one", "One")
        t.clean(t.source("A"), id_column="")
