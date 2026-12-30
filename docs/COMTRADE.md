# Trade-View 内置价格库与全球贸易采集

从项目根目录启动一个 Trade-View 服务即可。以下 PowerShell 命令使用现有 Windows 数据目录配置。

```powershell
python -m pip install -e ".[prices,tushare]"
trade-view-server run --config config/settings.existing-windows.yaml
```

价格数据源依赖在 prices 扩展中。只读本地价格和使用贸易采集可安装基础包。新部署在首次保存 UN Comtrade API Key 前，给 Trade-View 进程配置固定、私有的 TRADE_VIEW_APP_SECRET_KEY 并重启。此值用于本地加密；UN Comtrade 订阅密钥在控制台填写。使用原采集库时，沿用旧服务 .env 中 APP_SECRET_KEY 的原值。

| 功能 | 控制台入口 | 默认持久化位置 |
| --- | --- | --- |
| AKShare 期货、现货基差、上金所行情，世界银行商品价格 | 商品观察 → 管理本地价格源，可执行增量或全量同步 | 配置数据目录下的 pricedb/pricedb.duckdb、pricedb/cache |
| 查询、比较、CSV 和 Excel 导出 | 商品观察 → 多序列价格查询 | 同一个 DuckDB |
| UN Comtrade 月度 HS 统计 | 全球贸易 → 贸易统计 → 持续同步 | 配置数据目录下的 comtrade/collector.db、comtrade/raw、comtrade/parquet |
| 浏览已采的贸易明细 | 全球贸易 → 贸易统计 → 贸易数据 | 台账登记的现有 Parquet |
| 查看中国进出口结构、贸易伙伴及月度趋势 | 全球贸易 → 贸易统计 → 中国进出口总览 | 同一份采集台账与本地 Parquet |
| 比较商品进口市场、供应份额与流向 | 全球贸易 → 贸易统计 → 贸易分析，或在 HS 目录点「分析这个商品」 | 同一份采集台账与已核验 Parquet |

同一套查询也通过 `/mcp` 对 Agent 开放。[贸易分析与 MCP 使用说明](TRADE_ANALYSIS_MCP.md)

## 开启持续同步

打开 `/console#comtrade`，选择「贸易统计」。从贸易数据或分析页可以携带六位 HS 编码去查政策和关税。点击浏览器返回键可以回到上次查询。如果「Comtrade API Key」显示 **已保存**，直接点 **开启持续同步**。首次使用时，先在密钥框粘贴并保存订阅密钥。点眼睛可核对已保存的值，再点一次会隐藏。离开该页面或显示 20 秒后也会隐藏。若提示无法解密，请核对启动服务时使用的原加密配置。配置了 Trade-View 访问密钥时，在控制台连接设置中填写；未配置访问密钥时，明文查看仅供受信任的本机或局域网使用者。

一次开启会覆盖月度 HS 目录中的全部报告国和地区、所有可用月份。已有目录可立即建队，首次空库会先下载目录。中国优先，其次美国。其余按世界银行 2025 年名义 GDP（当年美元）降序。没有该年数据的报告国和地区排在末尾。每个报告国先采最新月份，再补历史。同一排名内，到期重试和新任务交替调度。等待重试冷却的任务让出队列。用于排序的快照随发行包提供。[世界银行 GDP 指标](https://data.worldbank.org/indicator/NY.GDP.MKTP.CD)

每 6 小时检查新发布和修订，复用已完成的任务与分片。升级时服务自动为旧台账补齐报告国排名，沿用已有采集结果。关闭网页后继续采集，服务重启后自动续采。点 **暂停同步** 后，已发出的请求可以完成，暂停状态会保留到下次点 **继续同步**。

首页的进度是已核对整份数据集占目录总数的比例。已采报告国、已核对贸易记录、最新已采月份均基于整份核验结果。当前任务单独显示报告国、月份、执行阶段和耗时。分片期间可看到已核验的分片和行数。展开「同步详情与采集台账」可以看最近阶段事件、错误、重试时间和已写文件。实时阶段事件保留在本次服务运行中，持久台账保留任务结果与重试状态。点「贸易数据」可直接查已登记的明细。

## 查看已采数据

打开「全球贸易 → 贸易统计 → 贸易数据」，可按报告国、伙伴国、贸易流向、HS 版本、商品编码和月份筛选。伙伴国代码填 `0` 可筛选「世界」合计。商品编码按原字符串精确匹配，保留前导零。表格显示贸易金额（美元）、净重（千克）、数量及数量单位，点文件编号可下载该行的来源文件。

商品编码可以留空，查询其他条件匹配的记录。「浏览 HS 编码」提供两个目录。

| 目录 | 内容 |
| --- | --- |
| 标准目录 | UN Comtrade 的 HS 1992 至 2022 各版编码，可空白浏览，或按编码前缀、英文商品名搜索。常见中文关键词如「电动机」「锂离子电池」「轴承」也可用于查找候选编码。 |
| 已采到的编码 | 根据当前报告国、伙伴国、流向和月份，从本地可查询的 Parquet 提取实际出现的编码和版本。 |

标准目录无需订阅密钥。首次打开某个版本时从 UN Comtrade 下载，之后读取贸易数据目录下的 `reference/H6.json` 等缓存文件。离线部署可把官方对应版本的 JSON 放到同一路径。目录中有某条编码，只代表这个编码在该版中存在。用于查询时会带入编码及其版本。[UN Comtrade 标准参考表](https://comtrade.un.org/en/reference-tables) · [HS 2022 JSON](https://comtradeapi.un.org/files/v1/app/reference/H6.json)

## 从旧版升级内置采集器

停止旧服务，启动新版时沿用原 `comtrade/collector.db`、数据目录和原加密配置。首次启动会从现存目录补齐 API 查询码，保留 H0 至 H6 修订版用于展示。对目录有数据、旧任务却返回零行的情况，程序会撤销空文件的完整标记，将根任务放回队列。已手动修复且记录数与目录一致的结果会保留。旧文件仍可从台账追溯。

升级后的首次启用会根据本地目录和台账补齐缺少的任务；目录中的总数或发布日期有修订时会重新核对相应任务。

| 台账信息 | 如何核验 |
| --- | --- |
| 查询码、HS 版本 | 月度 HS 目录记录可以同时显示 API 查询码 `HS` 和上报版本，例如 `H3`。 |
| 完整月份 | 未加流向、伙伴国或商品筛选时，任务行数与目录 `totalRecords` 核对。先按既有 `classic` 口径采集，必要时在 `plus` 口径重新核对。任务行内显示口径。 |
| 数据分片 | 目录行数明确超过单次上限时，先按流向建立分片。子查询达到上限后继续按商品层级和精确商品码拆分。所有分片结束且合计等于目录总数时，才确认整月完整。单个流向与商品仍超限时显示「待细分」。 |
| 失败与空结果 | 网络异常和上游临时失败按间隔自动重试，连续失败多次后每 24 小时再试。子范围确实无记录时单列为空，且不写空文件。目录与全量数据不一致时显示具体原因。 |
| 文件与行数 | 确认文件时核对 JSON 的 `count`、`data` 长度和 Parquet 行数。两个文件分别登记 SHA-256 与行数。贸易数据页只读取已登记、可核对的 Parquet。 |

以塞拉利昂（694）201602 为例，你可以在台账核对该月完整任务，再到「贸易数据」选择报告国 694、起止月份均为 2016-02。流向留空可查全月，设为 X 可查该月出口。目录总数用于核对全月，出口行数是其中一个子集。商品编码留空即可查看所有匹配商品。

### 慢链路与配额

| 环境变量 | 默认值 | 作用 |
| --- | ---: | --- |
| `TRADE_VIEW_COMTRADE_MAX_RECORDS` | 50000 | 单次数据请求上限，降低后可能需要更多分片 |
| `TRADE_VIEW_COMTRADE_TIMEOUT_SECONDS` | 120 | HTTP 读取等待时间（秒），按连续无数据间隔计算 |
| `TRADE_VIEW_COMTRADE_CONNECT_TIMEOUT_SECONDS` | 30 | HTTP 连接等待时间（秒），读取等待更短时采用较短值 |
| `TRADE_VIEW_COMTRADE_MAX_RESPONSE_BYTES` | 268435456 | 单次响应允许的解压后体积（字节） |
| `TRADE_VIEW_MAX_TASK_ATTEMPTS` | 5 | 临时错误的短间隔尝试次数，此后每 24 小时再试 |
| `TRADE_VIEW_COMTRADE_CATALOG_REFRESH_SECONDS` | 21600 | 目录刷新成功后，至下次自动检查的间隔（秒） |
| `TRADE_VIEW_COMTRADE_HTTP_ATTEMPTS` | 3 | 公开目录请求的最多尝试次数。队列中的计费请求每次尝试只发一次数据请求 |
| `TRADE_VIEW_COMTRADE_DAILY_LIMIT` / `TRADE_VIEW_COMTRADE_SAFETY_RESERVE` | 500 / 20 | 队列的每日调用预算与预留数，按 UTC 日期记录 |

调度器在首次任务与已到期的重试之间交替取任务。遇到账号级限流，所有国家一起等待；达到本地预算后，次日 UTC 零时（北京时间 08:00）恢复。上游拒绝密钥时会显示原因，保存有效密钥后继续。目录下载使用独立后台队列，失败也会自动重试。

HTTP 请求支持 gzip，实际压缩取决于上游响应。大月份按分片执行，会消耗多次 API 调用；已完成的分片可跨日保留。`classic` 和 `plus` 的维度说明见 [UN Comtrade 查询文档](https://uncomtrade.org/docs/data/)。

## 使用 HS 目录与商品归类

点击主控制台侧栏的「HS 目录与商品归类」，或直接打开 `/console#hs-catalog`。该页和「全球贸易采集」共用侧栏、连接设置与页面刷新。原书签 `/hs-catalog/` 会转到这个入口。

1. 在「HS 商品目录」选择 H6，再点「下载并构建」，或导入已有的官方 H6 JSON。构建复用「浏览 HS 编码」下载的 H6 文件，并写入本地 SQLite，供关键词搜索、分类树和商品归类查用。
2. 在「产品归类」输入商品名称、用途和规格，按提示补充会影响归类的参数，查看候选编码和依据。
3. 在目录条目或归类候选中点「查贸易数据」，主控制台会切换至「全球贸易 → 贸易统计 → 贸易数据」并按选中的编码和版本查已采明细。从贸易页带入的报告国、伙伴国、流向和月份一并保留，浏览器后退可回到刚才的目录或归类结果。

目录默认保存在 Trade-View 数据目录的 `hs_catalog` 子目录。已有 HS Catalog Builder 数据时，把 `HS_CATALOG_HOME` 指向包含 `hs_catalog.db` 和 `raw` 的旧目录。Web 工作台使用同一 Trade-View 服务和连接设置。

产品归类基于已构建的 HS 2022（H6）目录。可在 Trade-View 服务进程中设置 `HS_LLM_BASE_URL` 和 `HS_LLM_MODEL`，连接 OpenAI 兼容模型服务。服务需要密钥时设置 `HS_LLM_API_KEY`。商品归类页会标明候选及待复核状态。

## 接回已有数据

停止独立 PriceDB 和旧采集器，确认后台任务已经结束。将以下变量设置为真实旧目录，再启动 Trade-View。价格目录应包含 pricedb.duckdb，贸易目录应包含 collector.db、raw 和 parquet。服务会直接使用这些文件。如果原来通过 Docker 采集，旧记录中的 /app/data/ 下载路径会映射到指定贸易目录。

```powershell
$env:TRADE_VIEW_PRICEDB_DATA_DIR = "D:\data\pricedb\data"
$env:TRADE_VIEW_COMTRADE_DATA_DIR = "D:\data\global-trade-collector\data"
```

v5.4 环境若设置了 TRADE_VIEW_COMTRADE_URL 或 TRADE_VIEW_PRICEDB_BASE_URL，请在切换到内置模式前清除相应变量。保留前者会让全球贸易采集页面继续连接旧服务。保留后者会让商品观察的序列和报价继续使用旧服务；「管理本地价格源」始终管理本地价格库。

沿用旧配额时，把原 COMTRADE_DAILY_LIMIT、COMTRADE_SAFETY_RESERVE、COMTRADE_REQUESTS_PER_SECOND 等变量加上 TRADE_VIEW_ 前缀。按单个 Trade-View 服务进程运行，以保证同一目录由一个采集队列管理。价格图表页使用 ECharts CDN。

## 接口

- `GET /api/v1/comtrade/sync/status` 返回同步状态与覆盖进度。使用 `POST /api/v1/comtrade/sync/start` 开启或继续，使用 `POST /api/v1/comtrade/sync/pause` 暂停。控制台提交空 JSON 对象。
- 仅主动查看密钥时，控制台才请求 `POST /api/v1/comtrade/settings/api-key/reveal`。明文响应禁止缓存。
- 手工触发目录刷新可用 `POST /api/v1/comtrade/metadata/availability/sync/jobs`，同路径的 `GET` 可查询最近任务。外置采集器若缺少持续同步接口，页面会提示升级。
- /api/v1/comtrade 保留 v5.4 路径。目录、任务、进度、文件和下载在内置模式直接访问本地数据库。
- GET /api/v1/comtrade/observations 按条件分页读取内置采集器的本地贸易明细。使用独立旧采集器的部署可按「接回已有数据」中的配置切换到内置模式。
- GET /api/v1/comtrade/hs-catalog 支持 `mode=reference`（标准目录）及 `mode=observed`（本地已采编码），按关键字 `q` 和版本分页查询。
- /pricedb/api 提供原 PriceDB 的 sources、series、wide、sync、sync/status 和 export 等接口。
- /api/v1/commodities 保留按商品映射查询的接口，内置模式直接调用 PriceDB。
- 设置 TRADE_VIEW_API_KEY 后，上述接口均要求 X-API-Key。浏览器沿用控制台连接设置。
