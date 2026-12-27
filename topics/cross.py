"""Synthetic handoff topic. A stays intact even when B has duplicate matches."""

from datatools.spec import Topic

topic = Topic("cross", "IOC 交叉核验")
a = topic.source("A")
b = topic.manual("B", a, column="ioc")
detail = topic.clean(a)
result = topic.tag(detail, "B库命中", matches=b, alert=True)
topic.publish(result, required=[a, b])
