# 新增专题库 · IOC 交叉核验

[初始设计](README.md) · [框架与调度](framework.md)

**本例用合成数据验证流程，真实业务验收后移。** 以下摘自可运行的 [cross.py](../topics/cross.py)。A 由来源登记指定，演示使用本地 CSV。B 由人工交接并通过接口导入 JSONL，真实格式待联调。

示例规则是保留 A 清洗后的全部明细，为命中 B 的记录打标。同一业务日内，每个命中的 IOC 只产生一条复核告警。这条告警规则仅用于本例。

## 维护者编写的全部内容

```python
from datatools.spec import Topic

topic = Topic("cross", "IOC 交叉核验")
a = topic.source("A")
b = topic.manual("B", a, column="ioc")
detail = topic.clean(a)
result = topic.tag(detail, "B库命中", matches=b, alert=True)
topic.publish(result, required=[a, b])
```

## 平台如何执行

变量引用表达任务依赖。平台加载定义时即可看出，清洗 A 和生成查询包都只需要 A。即使人工交接写在清洗之前，等待 B 也不会阻塞清洗 A。

```text
A 源原始记录
├─ 清洗 A → 保留全部明细
└─ 提取原始 IOC 列 → 打包 → 人工交接 → 调用接口成功入库 → 清洗 B

A 明细 + B 命中集 → 打标 → 暂存明细与告警 → 检查发布条件
```

平台负责[交接与恢复](collection.md)、重试、血缘、监控和[按日发布](delivery.md)。维护者无需另行注册任务或手写调度逻辑。若 A 改为 POST 返回 JSON 且解析后的输入结构不变，只需在[来源登记](operations.md#登记来源)调整连接器和解析器，专题定义保持原样。第二个专题 [daily.py](../topics/daily.py) 仅依赖 A，按 priority 打标。已有接口可通过 `topic.clean(a, mapper=函数)` 对接，示例清洗只校验标识与 IOC。

## 用三条合成明细核对结果

设 A 清洗后有三条不同记录，依次为 `r1=甲`、`r2=甲`、`r3=乙`。甲、乙代表两个 IOC。除 B 外，其他发布条件均已满足。

| B 结果入库情况 | 本批命中率 | 对外可见的明细 | 复核告警 |
| --- | --- | --- | --- |
| 未调用，或调用失败回滚 | 暂无 | 「准备中」，不提供明细 | 不发布 |
| 成功入库，返回甲、甲 | 1 / 2 = 50% | 保留三条，`r1` 和 `r2` 打标，`r3` 无匹配 | 仅甲一条 |
| 成功入库，结果为空 | 0 / 2 = 0% | 保留三条，均无匹配 | 零条 |

表中采用[按不同 IOC 计算命中率的建议](collection.md#命中率的建议口径)。同一 IOC 对应的 A 明细保留各自身份，B 重复命中不放大明细。另一个只要求 A 的专题可以独立就绪。
