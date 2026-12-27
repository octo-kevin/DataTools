"""An independent topic using only source A."""

from datatools.spec import Topic

topic = Topic("daily", "每日线索")
a = topic.source("A")
detail = topic.clean(a)
result = topic.tag(detail, "重点关注", when=lambda row: row["fields"].get("priority") == "high")
topic.publish(result, required=[a])
