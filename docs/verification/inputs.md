# 输入读取验证

对应 [R04、R12](../plan/spec.md) 和 [C07、C15、C16](../plan/tdd.md)。仅使用合成数据。覆盖历史文件解析，重复导入和发布保护由 C17 验证。

## 运行记录

1. 红灯。先写 `tests/test_inputs.py`，运行 `.venv/bin/python -m pytest -q tests/test_inputs.py`，因缺少 `datatools.inputs` 收集失败。
2. 绿灯。实现连接器和共享解析器后原命令通过 54 项，跳过 PostgreSQL 1 项。
3. 补测。`-k 'timeout or unicode'` 新增两项均失败。普通参数 passenger 被误判为凭据，孤立的 Unicode 高代理码被 YAJL 静默替换。修正参数检查、接入超时配置并检查跨块转义后，全部离线用例通过。
4. 隔离检出。每次在独立 Python 进程中仅替换内存中的一个表达式，用 `pytest.main` 指定下表的 `-k` 选择器和 `-x`。十个错误均命中目标断言，磁盘实现保持不变。

| 用例选择器 | 回放的错误 | 实际失败 |
| --- | --- | --- |
| get_csv_and_history、bad_csv、download_requires_complete | 逐物理行去空白、接受重复列名、忽略响应长度差 | 引号内换行失真，后两项漏报 InputError |
| post_nested | 先读完整字节流 | 仅取第一条已预读 100 块，要求少于 24 块 |
| invalid_json_never、json_unicode | 吞掉截断、放过缺失路径、移除代理对检查 | 三项均漏报 InputError |
| database_snapshot、bad_day_and_missing | 同日只留一条、日期等号换成大于等于、允许创建数据库 | 缺记录、混入次日、出现多余文件 |

恢复后复跑原命令通过 56 项，跳过 1 项。`.venv/bin/ruff check datatools/inputs.py tests/test_inputs.py` 与相同路径的 `ruff format --check` 均通过。

## 边界与待验

- HTTP 使用 MockTransport。限受信配置、HTTP 200、原始编码和长度或 chunked 定界。必须耗尽迭代器后才可提交，无法从格式正确的文件推断上游是否漏发整行。
- UTF-8 输入按最多 64 KiB 分块。CSV 和 JSONL 单物理行限 1 MiB，CSV 另受 Python 默认字段限制。JSON 逐条构建，最大深度 64，按块跟踪单条记录约 1 MiB 的上限。JSON 数字采用 ijson 的浮点模式，精确标识应由来源提供字符串。
- SQLite 单次按日查询，在 WAL 下穿插写入，批量 1、2、100 均与手写全量记录一致。要求来源提供稳定唯一键。未验证跨连接共用快照。PostgreSQL 需单独以 `DATATOOLS_TEST_PG` 指向可建删合成表的隔离库并运行同一命令，离线结果不含该项。本轮在本机临时 PostgreSQL 18.6 上另跑该项，已通过。
