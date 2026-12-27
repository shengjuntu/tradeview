# 架构与核心数据模型

## 职责边界

- WebUI / CLI / 独立桌面：提交请求、查看状态、展示数据。
- HTTP API：校验边界、统一响应、请求编号和可选认证。
- JobManager：单进程后台执行、幂等提交、状态、取消与中断处理。
- CollectionService：登记接口、分区计划、上游请求、完整性验证、落库和清单。
- CollectionOperations：组织基础/短线流程，并把标准数据物化给现有研究模块。
- 现有业务 Engine：观察池、基本面、公司图谱、StockLang、短线与回测；专用接口继续保留。

新采集入口与旧专用采集入口并存。12 个核心接口已经统一；财务、公司图谱和知识接口尚未全部搬到 CollectionService，不宣称已覆盖整个 Tushare 产品目录。旧适配器本版统一股票代码，并对已知截断、日期参数和部分失败作保护。

## 存储布局

```text
stock_data/
  collection/
    canonical.duckdb          标准核心数据，按数据集建类型表
    manifests.sqlite          采集批次、参数、逐项结果、schema登记
    raw/<dataset>/<run_id>/   原生响应Parquet，按批次留存
  runtime/jobs.sqlite         任务运行状态
  daily/<symbol>.parquet      旧研究模块消费的日线投影
  stock_list_tushare.parquet  股票清单投影
  fundamentals/              原财务数据与历史快照
  company_graph/             原公司关系与公告
  shortline/limit_up/         原打板事实与研究池
  observe/                   原观察池业务
```

原始层保留上游字段和单位，标准层保留原生列并附加来源、采集时间、批次；研究投影层进行明确换算。原始响应不可直接解释为经过验证的完整数据，必须同时检查 manifest。

## 核心键与时间

| 对象 | 键 | 时间口径 |
|---|---|---|
| 股票 | ts_code，兼容六位 symbol | 上市/退市日期是业务字段，采集时间另存 |
| 日线、指标、因子、限价 | ts_code + trade_date | 交易日 |
| 交易日历 | exchange + cal_date | 自然日及开闭市状态 |
| THS 池 | ts_code + trade_date + limit_type | 同一股票可属于多个池 |
| 龙虎榜 | 股票/日期 + reason；机构榜再含 exalter/side | 防止一股多原因/多席位被覆盖 |
| 财务快照 | symbol + as_of_date | 当时已公告可获取的数据；报告期不等于公开日 |
| 任务 | job_id；可选 job_type + idempotency_key | 运行状态时间 |
| 采集批次 | run_id + partition | 采集完成时间和请求范围 |

每个标准记录附 `source`、`ingested_at`、`data_version`；原生未知列保留在 payload。schema 定义登记在 collection_schema。新增字段/主键变化应升级 schema 并显式迁移，不能仅凭自动建表认为完成数据迁移。

## 单位与复权

- `collection_daily.vol/amount` 保留上游的手/千元。
- `volume_shares/amount_cny` 是显式派生的股/元。
- 研究投影 `daily.volume/amount` 从 schema 2 起统一为股/元，并附 provider、adjustment、单位和版本。
- Tushare daily 为未复权；因子独立存储。本版不把最新前复权价格偷偷覆盖成历史时点价格，也不自动混合不同数据源。
- `daily_basic.circ_mv/total_mv` 保留原生万元，字段不能按日线成交额的换算再次处理。

## 写入规则与并发

标准采集按验证成功的请求分区事务写入，空/失败/达到行数上限的响应不能清掉旧数据。清单记录这种保留行为，不把保留旧值称作新批次完整成功。现有业务仓库使用同数据库路径共享锁，完整替换操作由事务保护；Parquet 按文件锁覆盖整个读改写过程并用唯一临时文件原子替换。

这是单进程数据所有权模型。请不要多 worker 或多个独立服务同时持有同一数据目录。跨库和跨文件流程不是分布式事务：已完成步骤保留，失败步骤可显式重跑，任务中心展示各步状态。

## 任务语义

终态为 success/partial/failed/cancelled/interrupted。重启后不自动重放写入任务，将遗留 queued/running 标成 interrupted，检查清单后重新提交。幂等键相同且参数相同返回旧任务；要重试失败任务应使用新键。运行中取消是协作式，不能中断已经发出的阻塞 HTTP 请求。

## 研究输出

当前规则分数与数据完整性要分开解释。两条旧回测先保留单股样本表现，`metrics_kind=sample_statistics`，组合累计收益/最大回撤为 null。完整的资金、并发持仓和成交约束回测属于后续研究层工作，不应以本版旧样本统计替代。
