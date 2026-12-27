# 试点操作手册

[设计索引](README.md) · [三步体验](../README.md) · [验收证据](verification/README.md)

## 运行条件

在 Linux 或 WSL 中从仓库根目录启动。所有命令共用同一个 `--root`、`--topics` 和数据库。默认值为 `.datatools` 和 `topics`。演示用 SQLite，设置 `DATATOOLS_DSN` 后使用 PostgreSQL 的 `datatools` schema。PostgreSQL 与文件目录需一一对应，所有 Worker 和 API 都要能读写同一份持久文件。首次启动自动建表，数据库角色须有相应权限。不要用生产库跑演示或测试。

按 D1 选择受信任的 Python 文件。只需复制 [daily.py](../topics/daily.py)，修改专题名、来源引用、规则和必需来源，然后重启 Worker 与 API。发现器读取每个非下划线开头的 Python 文件导出的 `topic`。加载会执行代码，只允许受信任者写入。规则仅处理本业务日，示例告警按专题、日期、规则、IOC 去重。

## 登记来源

平台管理连接。业务定义只用来源标识。准备一个不提交到 Git 的 JSON 文件，下面任选一个对象作为配置。业务日可在 HTTP 参数和文件路径内使用 `{day}`。授权信息只提供环境变量名，值由运行环境注入，HTTP 作为 Bearer，PostgreSQL 作为密码。

```json
{"kind":"get","location":"https://data.example/export","format":"csv","params":{"day":"{day}"},"secret_ref":"DATATOOLS_SOURCE_A"}
```

```json
{"kind":"post","location":"https://data.example/search","params":{"date":"{day}"},"format":"json","records_path":"data.rows"}
```

```json
{"kind":"postgres","location":"host=db.example dbname=sample user=reader sslmode=verify-full","table":"events","day_column":"business_day","key_column":"id","secret_ref":"DATATOOLS_SOURCE_PG","batch_size":512}
```

```json
{"kind":"file","location":"/srv/import/{day}.csv","format":"csv"}
```

使用受信任的本机 CLI 登记。以下示例假定 `/srv/import/source.json` 为上面的文件配置，CSV 含 `id,ioc,priority`。历史导入只登记该日 A 的不可变输入，随后执行窗口。

```bash
.venv/bin/python -m datatools --root .datatools/pilot register A /srv/import/source.json
.venv/bin/python -m datatools --root .datatools/pilot history daily 2025-03-01 A
.venv/bin/python -m datatools --root .datatools/pilot run daily 2025-03-01
.venv/bin/python -m datatools --root .datatools/pilot status --day 2025-03-01
```

登记会更新指定来源的连接。更改连接或专题逻辑前，应处理完旧窗口。定义或来源配置的指纹变化会阻止旧窗口混用新输入。启停独立生效，停用阻止新采集，已入库的批次仍可完成。指定同日相同历史数据可重放，不能更换已绑定输入或覆盖已发布窗口。文件完成后再放到登记路径，不能根据格式正确推断业务行是否齐全。

## 调度与人工回填

- `worker --once` 推进前一业务日及已有未完窗口。去掉 `--once` 默认每 60 秒检查一次。默认时区为 Asia/Shanghai，可在子命令前设置 `--timezone`。未启动期间完全未建的业务日须显式用 `run 专题 YYYY-MM-DD` 补跑。等待人工时不占用 Worker。
- `serve` 提供看板，和 Worker 分进程运行。用环境变量 `DATATOOLS_VIEWER_TOKEN`、`DATATOOLS_OPERATOR_TOKEN`、`DATATOOLS_ADMIN_TOKEN` 分别配置不同的本机访问令牌，至少设置一个。看板只读角色可看状态和已发布明细，操作员另可交接与追溯，管理员还可启停。CLI 用本机受信任身份。演示角色共用身份，正式部署须换成独立账号和权限策略。
- 下载包只含 A 的原始 IOC 列，保留重复和原始空格。交接人员在外部系统完成查询。按当前合成契约，每行一个 JSON 对象，至少包含字符串 `ioc`。同一文件允许重复命中。**0 字节表示本批确认零命中**，空白行或损坏结构会被拒绝。成功后缺失项按未匹配处理。系统不能辨别格式合法的部分结果或仅凭 IOC 推断同日错包，交接时需核对包标识和日期。
- B 入库、批次记录、命中统计、完成事件和就绪更新同事务提交。只有接口提交成功才放行。无需额外确认或外部查询回执。若响应丢失，可重传相同结果。已提交但后续处理被中断的窗口可用 Worker 恢复。

## API 与可见性

API 使用 `Authorization: Bearer <令牌>`，默认只监听 `127.0.0.1:8765`。示例标识 `pid` 来自看板。所有日期采用 YYYY-MM-DD。

| 方法和路径 | 作用 |
| --- | --- |
| `GET /api/dashboard?day=日期` | 来源、窗口、待办、命中率、最近 100 条步骤记录、等待秒数、发布批次和告警统计 |
| `PATCH /api/sources/A` | 仅管理员，可提交 `{"enabled":false}`。不允许在线修改连接 |
| `GET /api/packages/{pid}/download?topic=cross&day=日期` | 操作员或管理员下载该包 CSV |
| `PUT /api/packages/{pid}/results?topic=cross&day=日期` | 以 `application/x-ndjson` 提交整包 JSONL，默认上限 64 MiB。方法返回入库结果，发布情况另查窗口 |
| `GET /api/windows/cross/{day}/records?offset=0&limit=50` | 仅已发布明细。按实际返回条数推进 offset，单页最多 1000 条，投影数组默认上限 4 MiB |
| `GET /api/windows/cross/{day}/trace/{id}` | 操作员或管理员按原始行 ID 追溯业务日、包、原字段、步骤摘要和归档 |
| `GET /metrics?day=日期` | 需令牌，Prometheus 文本。默认看前一业务日，不在指标标签中写入 IOC、业务日或包标识 |

## 发现阻塞时

1. 看 `missing` 和 `error`。B 为等待时核对包。停用则核对来源开关。来源损坏、清洗错误或质量检查失败均拒绝发布。修复未绑定的读取失败后可重跑同日。
2. 在「运行明细」看步骤、输入输出、耗时与累计异常。数据库保存审计和任务事件，API 资源项为当前服务进程峰值内存和数据盘可用空间。日志和指标均不能取代发布清单。
3. 进程异常退出后默认租约 600 秒到期，后继执行者沿用已完成步骤和已提交批次。恢复前保留元数据库与 `objects` 整体副本。摘要异常应隔离并从可信备份恢复，不能直接改完成标记。没有自动清理孤立文件或修正已发布历史的机制。
4. 待投递、结果未知、已确认分别对应 `pending`、`unknown`、`acknowledged`。对接点为 `Outbox.dispatch(sender)`，模拟见[验收用例](../tests/test_acceptance.py)。确认只接受相同告警标识，只有明确支持幂等的接收端才可重试未知投递。试点不自动发送外部消息。
