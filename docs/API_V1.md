# API v1

推荐 `/api/v1/...`；旧 `/api/...` 保留兼容且不重复列入 OpenAPI。部分旧业务输入模型为兼容而保留，新采集输入禁止额外字段，所有存储路径由服务端配置持有。

成功：`{"ok":true,"data":...}`。

错误：`{"ok":false,"error":{"code":"...","message":"...","details":...},"request_id":"..."}`，带正确 HTTP 状态和 `X-Request-ID`。响应中的非有限数值转 null。未配置的凭据、上游权限、完整性失败通过任务和清单明确暴露，不生成占位业务结果。

## 管理接口

| 方法 | 路径（均在 /api/v1 下） | 用途 |
|---|---|---|
| GET | /system/health | worker/数据库/队列真实健康 |
| GET | /system/capabilities | 服务版本、能力、任务状态与兼容约定 |
| GET | /system/config-summary | 路径、采集参数、token是否配置；不含token |
| GET | /collection/catalog | 类型、字段、键、参数、原生单位、官方链接 |
| GET | /collection/status | 行数、日期覆盖、最近采集结果 |
| GET | /collection/manifests?limit=100 | 采集批次和分区明细 |
| GET | /collection/data/{dataset}?limit=100&offset=0 | 有界分页；支持股票/日期/状态等过滤 |
| POST | /collection/sync | 提交单数据集采集及研究投影 |
| POST | /collection/pipeline | 提交基础/基础＋短线流程 |
| POST | /collection/materialize | 从已提交标准数据重建研究投影，不访问上游 |
| GET | /jobs/query?limit=100&offset=0 | 任务列表 |
| GET | /jobs/{job_id} | 详情、进度、结果、终态标识 |
| GET | /jobs/{job_id}/items | 步骤和失败项 |
| POST | /jobs/{job_id}/cancel | 排队立即取消/运行中请求协作取消 |

采集提交返回 HTTP 202：`data.job.job_id`。stock_basic 参数无需日期；trade_cal 要 start_date/end_date；其他数据集要单日或完整日期区间。日期 YYYYMMDD，ts_code 推荐完整格式，如 000001.SZ、600000.SH、920001.BJ；板块接口使用 .TI 代码。

```json
{"dataset":"daily","params":{"trade_date":"20261109","ts_code":"000001.SZ"},"idempotency_key":"daily-20261109-000001-attempt1"}
```

```json
{"profile":"market_core","start_date":"20261109","end_date":"20261109","ts_code":"000001.SZ"}
```

profile 为 market_core 或 market_shortline。单次流程区间最多366天；单数据集历史补采上限另由 collection.max_range_days 控制。先完成上游再物化，遇到必要步骤失败即停止后续步骤并显示 stopped_at。

`materialize` 接受与 sync 相同 body，作用范围必须是合法登记数据集参数。用于标准层已经成功、旧投影因单位冲突等失败后重试。不会自动搬走或覆盖未知格式的旧日线。

## 兼容接口

原 fundamentals/company-graph/observe/shortline/stocklang/knowledge/research API 均保留。请求 data_dir 若与服务端配置不同会拒绝，避免写入另一个目录而查询默认库。

研究池详情新增 `as_of_date`，历史查询应显式传入。公告题材返回标准顶层字段，同时提供旧桌面需要的 graph/docs 别名。旧 `/api/jobs` 将 interrupted 映射成 failed 并保留 original_status，避免旧客户端持续等待；v1 保留真实 interrupted。

## 与 News2Douyin 互通

| 方法和路径 | 参数 | 返回 |
|---|---|---|
| `GET /api/v1/interop/market-series` | `symbol`、`start`、`end`。股票代码建议带交易所后缀，例如 `000001.SZ`。 | 日线按交易日升序排列。包含 `symbol`、`frequency=1d`、`source`、`availability` 和 `items`。 |
| `GET /api/v1/interop/news-events` | `start`、`end`、可选 `q`（标题或主题，最多 120 字符）、可选 `limit`（1–100，默认 25）。 | News2Douyin 事件列表，包含最早记录时间、已核对进展日（如有）、原文链接和是否截断。配置浏览器地址后同时包含 `event_url`。 |

两端都使用 `YYYY-MM-DD` 与 `Asia/Shanghai`，首尾包含在内，最多 366 个日期。日线查询优先使用指定区间内的标准化采集记录（`collection.daily`）。该区间内没有标准化记录时，读取观察模块的本地日线（`observe.daily`）。每条行情记录带 `date`、`open`、`high`、`low`、`close`、`volume`、`amount`、供应商来源、复权和单位元数据，未知值为 `null`。窗口没有数据时返回 `availability=no_data` 和空列表。可在数据台账核对交易日覆盖。

跨服务事件查询仅在 Trade View 自身访问密钥、News2Douyin 地址和互通密钥均已配置时启用。News2Douyin 查询失败或超时分别给出 502 和 504。事件查询按最早记录时间 `first_seen_at` 筛选，`reviewed_moment_date` 记录单条已核对的进展日期（如有）。

## 可选访问认证

设置服务进程环境变量 TRADE_VIEW_API_KEY 后，`/api/` 和 `/api/v1/` 请求需要 X-API-Key。WebUI 在连接设置中临时填写该key，仅在当前浏览器会话保存；它与Tushare token不是同一个凭据。旧桌面暂未支持此header时，应保持本机模式或升级客户端。默认绑定127.0.0.1。

## 商品观察

- `GET /api/v1/commodities/series?product_id=copper` 返回已映射且上游实际提供的序列。也可浏览目录，按来源和关键词检索。
- `GET /api/v1/commodities/observations?series_id=ak.fut%3ACU.close&start=2026-01-01&end=2026-01-31` 按统计日期取指定原生序列，保留原频率、单位和缺值。这是示例日期，实际覆盖取决于所连接的 PriceDB。

默认查询内置 PriceDB。兼容外部价格库时可设置 `TRADE_VIEW_PRICEDB_BASE_URL`。可在现有配置的 `commodities.products` 下将商品编号映射到 PriceDB 的来源和品种键。例如 `copper: [ak.fut:CU, ak.spot:CU, wb:copper]`。不同系列分别查询，避免把月均价与日收盘价拼为一条。可选的 `TRADE_VIEW_NEWS2DOUYIN_PUBLIC_URL` 供读者按商品查看已核对的事件。

统计日期区间返回 PriceDB 当前保存的修订值。要求历史时点版本的 `as_of` 查询会明确返回错误。若要检验预测在历史上是否成立，需要保留当时可见的观测版本。

