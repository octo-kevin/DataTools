# DataTools

按专题和业务日处理威胁情报。维护者在[一个文件](topics/cross.py)里组合采集、清洗、人工交接和打标规则。框架负责等待、恢复、血缘与发布。当前是合成数据试点，未连接公司系统。

## 本地体验

在 Linux 或 WSL 项目根目录使用 uv 和 Python 3.12。首次安装需要获取依赖。演示使用独立的 SQLite 目录，服务只监听本机。

```bash
uv sync --locked --python 3.12
.venv/bin/python -m datatools demo
read -rsp '输入临时管理员令牌 ' DATATOOLS_ADMIN_TOKEN
export DATATOOLS_ADMIN_TOKEN
.venv/bin/python -m datatools serve
```

1. 在 [本地控制台](http://127.0.0.1:8765) 输入刚才设置的令牌。默认显示北京时间昨天。
2. 确认「每日线索」已发布，「IOC 交叉核验」缺 B。下载查询包，检查三行中有两行相同。
3. 在「IOC 交叉核验」选择 `.datatools/samples/业务日/hits.jsonl` 并提交。预期命中率 50%，保留三条明细，两条打标，一条告警待确认。演示不发送外部告警。

同一天不能用另一份结果覆盖已入库批次。可运行 `.venv/bin/python -m datatools demo --day 2025-03-01` 并在看板切到该日，用 `empty.jsonl` 验证零命中。

## 开发与验收

- [操作手册](docs/operations.md)介绍来源登记、按日运行、人工回填、查询及恢复。
- [设计索引](docs/README.md)与[维护者示例](docs/topic-example.md)说明框架边界。
- [需求、任务与红绿灯](docs/plan/README.md)关联 13 个需求和 24 组开发任务。
- [合成验收](docs/verification/README.md)给出复跑命令、故障反例、负载报告和真实联调缺口。[GitHub Actions](.github/workflows/tdd.yml) 检查全套回归和 24 组隔离缺陷回放。
