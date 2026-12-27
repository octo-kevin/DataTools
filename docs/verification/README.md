# 合成验收记录

[设计索引](../README.md) · [需求](../plan/spec.md) · [测试设计](../plan/tdd.md) · [开发过程](../plan/implementation.md) · [操作手册](../operations.md)

**范围**为单机试点，使用合成记录、模拟 HTTP、隔离 SQLite 与 PostgreSQL、真实 DuckDB 和本机 Chromium。D4 真实业务验收后移。不会直连 B、向外部发送告警或切换生产流量。

## 复跑

```bash
uv sync --locked --python 3.12
.venv/bin/ruff check
.venv/bin/ruff format --check
.venv/bin/python -m pytest -q
.venv/bin/python -m scripts.verify_faults
```

默认验证 SQLite。PostgreSQL 用 `DATATOOLS_TEST_PG` 指向一次性测试库，测试会创建并删除随机 schema 和合成表。禁止指向生产库。API 和浏览器测试需要本机回环通信。首次安装浏览器和依赖需要网络。

```bash
uv sync --locked --python 3.12 --group browser
.venv/bin/python -m playwright install chromium --only-shell
.venv/bin/python -m pytest -q
.venv/bin/python -m pytest -q tests/test_acceptance.py tests/test_operations.py tests/test_console.py
```

2026-12-27（北京时间）本机合并运行 PostgreSQL 18.6、SQLite 和 Chromium，核心验收 165 项，加上四项 CI 检查后 **169 项通过，零跳过**。Ruff 检查与格式通过。24 组隔离缺陷均被目标测试检出。缺少 Chromium 时浏览器场景会跳过，未配置测试库时持久化套件只参数化 SQLite。检查跳过清单和环境，不能只看退出码。 [输入验证](inputs.md)、[控制台验证](console.md)和[基准报告](benchmark.md)单列证据。

## 红灯、绿灯和检出证据

每个编号对应同号任务。前期红灯主要是缺接口，随后为集成发现的具体行为错误补红灯。每次先运行目标测试，补齐行为后对同一断言复跑。下表是可重复的反例，执行 `python -m scripts.verify_faults` 会将框架、专题和测试复制到临时目录，每次只注入一个错误。脚本要求命中指定失败测试和断言，不能用测试收集或环境错误代替。

| 编号 | 首次红灯或新增反例 | 绿灯行为和已检出的错误 | 对应测试文件 |
| --- | --- | --- | --- |
| C00 | 缺逐条比较器 | 总数相同，漏报重复行会失败 | test_reconcile |
| C01 | 缺专题定义接口 | 任务覆盖模块和全局，颠倒优先级会失败 | test_spec |
| C02 | 缺执行器，后补统一交付调度 | 等待 B 时仍清洗 A，按顺序遇等待就停会失败 | test_engine |
| C03 | 缺清洗能力 | 保留原始行身份，错一行即失败 | test_rules |
| C04 | 缺标签能力 | 保留未命中明细，给所有行打标会失败 | test_rules |
| C05 | 缺离线窗口预演 | 质量检查失败时禁止输出，绕过检查会失败 | test_preview |
| C06 | 缺持久租约 | 相同日期只允许当前所有者写入，跳过过期检查会失败 | test_ledger |
| C07 | 缺采集接口 | 拒绝损坏下载，忽略长度差会失败 | test_inputs |
| C08 | 缺查询包 | 原始 IOC 不经清洗，删除原始空格会失败 | test_handoff |
| C09 | 缺结果提交 | 失败回滚和成功空结果分开，按返回行计数会失败 | test_handoff |
| C10 | 缺交接 API，后补传输拒绝审计 | 错批与越权不放行，绕过角色检查会失败 | test_api |
| C11 | 缺暂存与归档 | 恢复后核对 Parquet 内容，改写归档 ID 会失败 | test_delivery |
| C12 | 缺发布提交，后发现等量篡改可漏检 | 复核行摘要、身份及告警集合，跳过复核会失败 | test_delivery |
| C13 | 缺已发布结果和血缘查询 | 追溯原始行，替换明细行号会失败 | test_delivery |
| C14 | 缺投递和回执 | 无确认时保持未知，发出即确认会失败 | test_alerts |
| C15 | 缺 POST 大 JSON 解析 | 慢读时按需取数，预读完整响应会失败 | test_inputs |
| C16 | 缺数据库游标 | 同日同值保留各行，混入次日会失败 | test_inputs |
| C17 | 缺历史导入 | 只接受相同日期和相同内容的未发布重放，忽略冲突会失败 | test_platform |
| C18 | 缺跨专题运行入口 | 甲等待时乙能发布，忽略乙的独立规则会失败 | test_platform |
| C19 | 缺来源登记与启停 | 不显示凭据，跳过停用判断会失败 | test_catalog |
| C20 | 缺监控汇总，后补 B 完成事件 | 关联等待、异常与回执，等待时长固定为零会失败 | test_monitor |
| C21 | 缺静态资源和看板路由，短页翻页漏行 | 端到端验证角色与回填，允许非管理员改来源会失败 | test_operations、test_console |
| C22 | 缺分批消费和基准入口 | 1、2、128 行批次和 180 字节预算，取消字节上限会失败 | test_load |
| C23 | 缺发布对账 | 按行和告警分别比较，忽略字段差异会失败 | test_acceptance |

## 人工核查重点

1. 按[体验说明](../../README.md)启动。先看「每日线索」已发布，再核对「IOC 交叉核验」缺 B。等候期间下载的文件仍有重复原始行。
2. 回填重复命中，预期三个原始 ID、两条标签、一条待确认告警。另一业务日回填空文件，预期三条明细、零命中、零告警。对错误包或损坏内容重试时不应改变原窗口。
3. [跨日对账](../../tests/test_acceptance.py)独立给出相邻日期的预期行和告警。先更新次日再更新前一日，中途模拟写入中断和发布成功后丢失响应。另给等量错标数据，检查差异精确指向 `repeat.labels`，同时验证模拟接收端只有一次效果。

## 待真实联调

需核对 A 和 B 真实字段、时区与触发点、公司 IOC 模型和业务告警规则、账户与下游回执、数据保留及容量预算。当前诊断包含事件、审计、看板和 Prometheus 文本，未部署 Grafana、集中日志或生产告警。跨机器文件系统故障、断电、数据库主备切换及备份恢复演练均未验证。


## GitHub Actions

[DataTools TDD](../../.github/workflows/tdd.yml) 在推送、拉取请求和手动触发时运行。只读代码权限，不接收任何业务凭据。使用临时 PostgreSQL 18.6、Python 3.12 锁定环境及 Chromium。静态校验工具为 actionlint 1.7.12，修正动态端口索引后通过。

1. 开发中先运行新反例，记录红灯原因，补实现再对同一断言复跑。工作流针对提交的正确版本做回归。性能基准保留为独立指令，避免用共享运行器的波动判断吞吐。
2. `pytest` 生成 JUnit XML，[报告检查](../../scripts/check_ci.py)拒绝跳过、错误、缺浏览器或缺 PostgreSQL 的结果。新增四个测试覆盖报告缺项和正常通过。
3. 回归成功后运行 [24 个隔离错误](../../scripts/verify_faults.py)，任一错误未被目标断言检出都会使工作流失败。注入仅发生在临时目录，不提交故意损坏的代码。

```bash
.venv/bin/python -m pytest -q --junitxml=test-results/pytest.xml
.venv/bin/python -m scripts.check_ci test-results/pytest.xml
.venv/bin/python -m scripts.verify_faults
```
