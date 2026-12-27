# TradeView 贸易分析与 Agent 接入

## 在控制台查看一个产品

1. 打开「全球贸易采集 → 贸易分析」。点「浏览已采商品」搜索产品名称，也可以在「HS 目录与商品归类」选中商品后点「分析这个商品」。编码以字符串保存，例如 `010121`。
2. 选择 1、3、6 或 12 个月。比较对象是上年同期，所有市场使用同一个截止月。留空时，系统从最近一年有本地采集记录的候选截止月中，优先选两期整月台账覆盖报告国最多的一期，同分取较新月份。是否有该商品的有效金额仍需逐月核对。
3. 排名可按进口额、净增额、增幅或供应份额变化排序。基准供应来源默认为中国。点市场名称可看月度金额、供应来源、流向和增长分解，再选另一个进口市场可比较两者的供应结构。流向的宽度表示金额。「最近有数月份」与「可用月份」可以帮助判断覆盖。
4. 展开逐月证据，查看对应任务和文件，或按条件转到「贸易数据」核对原始行。明细可包含同一商品的不同海关程序等多种观测。统计只用符合总项口径的行。在「贸易数据」按同一组条件展开分组统计，可查进口或出口的部分小计与完整合计。

## 中国进出口总览

在「全球贸易采集 → 中国进出口总览」选择「出口」或「进口」，再按商品或贸易伙伴查看。两个方向都使用中国（报告国 156）直接向 UN Comtrade 申报的金额，单位为名义美元。

- **按伙伴看**。出口桑基图从中国流向目的地，进口图从来源地流向中国。按国家或地区查看时，默认把每个有正金额的已报伙伴画成独立流向，图涵盖所有表页。明确上报的零金额留在排名表里。排名表可以跳转，输入精确 HS 编码即可缩小到单个商品。
- **小额尾部**。切换「合并末尾累计 ≤5%」，从金额最小的伙伴起累加，在图中把符合条件的至少两个伙伴合为一项。分母采用可核对的全球合计，缺少可靠全球合计时采用已观测小计。排名表保留各伙伴明细。图中的「未分列差额」是全球合计与已列明细之间的差额。
- **统计区间**。选择单月、近 3 个月、近 6 个月或近 12 个月，含截至月份。月份留空时，优先使用所选方向最近有核验 World 总额的本地月份。系统在同一 HS 版本内逐月累计，显示起止月、核验月数及逐月覆盖。缺报或未核验月份保留未知，桑基图仍可查看已观测小计。所选各月的全球合计经过核对才显示全球份额。
- **伙伴口径**。可按国家或关税区单列，合并欧盟、东盟之一或两者各自合并，也可按大洲查看。集团金额按每个报告月的成员归属处理，英国自 2020 年 2 月起单列，东帝汶自 2025 年 10 月起计入东盟。点区域可展开成员和来源文件。明确重叠的关税区按可核对的较广范围统计。有冲突时取较细的已观测金额，暂停全球份额。[联合国 M49](https://unstats.un.org/unsd/methodology/m49/overview/) · [欧盟成员](https://european-union.europa.eu/principles-countries-history/eu-countries_en) · [东盟成员及加入时间](https://asean.org/about-us/)
- **金额和图片**。线宽使用原始美元金额，图上以整数亿美元显示，可切换两位小数。悬停或查表可读原金额。「下载 PNG」导出当前整张图，含起止月、方向、HS 版本、商品范围、伙伴口径和来源。
- **按商品看**。表格列出 HS 编码、名称和金额，默认显示两位章，支持展开到四位和六位。点商品或伙伴可查看逐月金额和占比，缺报或未核验月留空。商品占比使用中国申报的全部商品全球总额，伙伴占比使用当前商品范围的全球总额。

REST 继续使用 `GET /api/v1/comtrade/china-exports/mix` 与 `GET /api/v1/comtrade/china-exports/trend`。两者支持 `flow_code=X|M`，默认 X。汇总的 `period` 为截至月，`months` 可传 1 至 36，默认 1。响应中的 `period_from`、`period_to` 和 `coverage.by_month` 提供累计范围和证据状态。`value_usd` 是完整核验金额，`observed_value_usd` 包含已落盘的部分观测。累计明细提供 `observed_months`，各月份全球总额的文件索引在 `denominator_evidence_by_month`。分组后的组成地区在 `members_by_group`。

伙伴接口使用 `group_by=destination`，支持 `destination_grouping=country|bloc|eu|asean|continent` 与 `tail_pct`。默认为所有正值伙伴，`tail_pct=5` 启用小额合并。旧客户端仍可显式传 `flow_limit`。正数 `tail_pct` 优先于 `flow_limit`。图表数据位于 `flow.bands`，`flow.mode` 说明使用全球合计（`world`）、已观测小计（`observed`）或无正值（`empty`）。

### 进出口对照与贸易差额

在「贸易流向」选择「进出口对照」。左侧蓝色是进口来源，右侧绿色是出口目的地。两侧共享金额比例尺。点某个伙伴可同时高亮两侧流向，并核对进口额、出口额和差额。下方按差额绝对值排列，正值顺差向右，负值逆差向左。PNG 导出包含当前双向图、全球差额、商品、伙伴口径、月份和来源。

对照按同一中国申报数据集、月份范围、HS 版本和商品计算「出口 − 进口」。自动截至月优先选全部商品进口和出口的 World 合计均已核验的最新本地月份。全球差额采用各月核验后的全球合计。伙伴差额要求两侧在所选各月均有已核验金额，区域对照还要求两侧每月已报成员相同。已报零保留为 0，缺报或核验未通过显示「待核验」。「查看逐月覆盖」列出每侧状态和来源文件。

对照默认逐个显示有正金额的伙伴。启用 5% 合并时，从进出口合计最小的伙伴开始，只合并两侧各自累计均不超过图中基准 5% 的伙伴，两侧使用同一组名单。伙伴差额表保留逐项记录。

REST 路径为 `GET /api/v1/comtrade/china-exports/balance`，MCP 工具为 `china_trade_balance`。共同参数有 `period`（截至月份）、`months`（1 至 36）、`classification_code`、`cmd_code`、`destination_grouping` 和 `tail_pct`。`world` 返回两侧总额、逐月覆盖与总差额。`items` 返回伙伴金额、观察月份数、最近来源文件及差额。`balance_usd=null` 表示待核验。`plot` 提供每个流向节点的两侧金额，并保留「未分列差额」。

### 伙伴详情与商品差额贡献

在进出口对照中点桑基图或差额榜的伙伴，展开双边详情。进口、出口以折线显示，差额以零为基线显示。同比使用上一年相同月份，虚线和空心柱代表上年同期。展开「逐月金额和来源」可核对两期实际日期、已观测金额、核验状态和 Parquet 文件。页面继续使用总览选定的月份、HS 版本和伙伴分组。

商品结构矩形树图可切换进口或出口。面积使用原美元金额，点 HS 章或品目继续下钻。正金额较小的条目可合并显示，贡献表仍逐项列出。分母取所选伙伴和商品范围的核验合计。部分采集或分项不能对账时，图标明「已观测小计」。核验合计与已列分项之间的差额显示为「未分列金额」。

商品贡献等于本期商品差额（出口减进口）减去上年同期商品差额。只有两期各月的两侧金额齐备才计算。区域还要求逐月比较的报告成员范围一致。明确上报的零保留为 0，缺报留空。表格按贡献绝对额排序。「未分解变动」是本范围差额同比变化减去已核验的商品贡献之和。

REST 使用 `GET /api/v1/comtrade/china-exports/partner`，MCP 工具为 `china_trade_partner`。传 `partner`、截至月 `period`、`classification_code` 和 `months`（1 至 12）。区域键需与 `destination_grouping` 相符。`cmd_code` 限定整页商品范围，`product_prefix` 只下钻商品构成和贡献表，伙伴趋势仍按 `cmd_code`。`trend.current` 和 `trend.baseline` 提供两期逐月金额和来源。每项 `contribution_usd` 返回美元贡献，待核验时返回 `null`。

### 市场机会散点图

在「贸易分析」选择一个商品并运行分析。散点图横轴为本期进口额，使用容纳零值的对数刻度。纵轴为进口同比增速，颜色表示所选基准来源的供应份额，默认中国。空心点表示份额待核验。覆盖不足或基期为零的市场仍可在排名表查看，有效散点涵盖所有分页。点一个市场，或用方向键和回车，可查看市场详情。摘要中的市场大小和增长以进口方申报为准。

REST `/api/v1/comtrade/analysis/markets` 和 MCP `rank_import_markets` 接受 `include_scatter=true`，在分页排名外返回 `scatter`。每个点包含报告方、美元进口额、同比和基准来源份额。

### 商品 × 伙伴热力图

在「中国进出口总览 → 进出口对照」展开「商品 × 伙伴热力图」。行和列分别按所选期已观测进出口额排名，每轴最多可显示 6、12 或 20 项。未指定商品时按 HS 两位章，指定章或品目时展示下一级，指定六位商品时展示该商品。点一格进入同一时期、同一版 HS 的双边商品详情。

- **贸易额**是本期进口加出口。**贸易差额**是本期出口减进口。
- **同比增减额**是本期贸易额减上年同期贸易额。两期需使用同一月份范围和 HS 版本，并且区域每月报告成员范围需要可比。
- 格子用中国报告方的记录。已报零额显示为 0。缺报、记录冲突或口径不符以斜纹表示待核验。悬停可看逐期覆盖和部分已观测金额。

REST 路径为 `GET /api/v1/comtrade/china-exports/matrix`，MCP 工具为 `china_trade_matrix`。可传 `period`、`classification_code`、`months`（1 至 12）、`cmd_code`、`destination_grouping` 和 `limit`（每轴 1 至 20，默认 12）。`cells` 返回 `trade_usd`、`balance_usd`、`delta_usd`，以及可用月份数。待核验时对应数值为 `null`。

### 顺逆差瀑布图与商品结构趋势

- **顺逆差瀑布图**在伙伴详情的商品差额区。两端是上年同期和本期差额，中间按绝对值显示最多六个非零商品贡献。剩余已核验贡献合并，未分解的金额单列。点商品柱继续下钻。两期差额不可比时，贡献表保留已观测金额。REST 伙伴详情和 MCP `china_trade_partner` 的 `waterfall` 字段返回 `steps`，包括每一步的起止差额和贡献额。两期未核验时 `waterfall` 为 `null`。
- **商品结构堆叠面积图**从「中国进出口总览 → 查看商品结构趋势」打开。用当前所选月份作为截至月，可选 6、12、24 或 36 个月，切换进口或出口及金额或占比。各月使用固定的主要品类。报告国是中国，伙伴是全球，占比以当月核验合计为分母。斜纹月份表示缺报、核验不通过或在占比模式下分母为零。各月缺报的具体项目保留为空，报告合计与已列金额的差额归为「未分列金额」。逐月表有金额与来源文件。

REST 路径为 `GET /api/v1/comtrade/china-exports/structure-trend`，MCP 工具为 `china_trade_structure`。可传截至月 `period`、`classification_code`、`months`（1 至 36）、`flow_code`、`scope_code`、`hs_level` 和 `limit`。HS 章或品目范围展示下一级，六位子目范围展示该项。默认保留金额最大的六个品类，按月返回 `total_usd`、`values_usd` 及来源编号。

### 贸易伙伴集中度与季节性

- **贸易伙伴集中度趋势**在商品月度趋势下。沿用商品、HS 版本、流向和月度趋势区间，以中国申报的同月、同商品全球贸易额为分母。各月独立计算前 3 与前 5 大伙伴合计占比，点月份查看已列伙伴排名、金额和来源。全球合计大于已列伙伴金额时，空心点表示占比下限。缺报、核验未通过或分母为零时留空。
- **季节性热力图**在商品或单一伙伴的月度趋势下。横轴为 1 到 12 月，纵轴为自然年，可选最近 2、3、5 个年份，并在贸易额和同比之间切换。同比比较同一 HS 版本、商品、报告国、流向及伙伴的上年同月。任一期缺报或待核验、或同期金额为零时，同比留空。点格子查看两期金额和来源。

集中度通过 `GET /api/v1/comtrade/china-exports/concentration` 或 MCP `china_trade_concentration` 查询。参数 `months` 为 1 至 36，`limit` 为各月输出的伙伴排名条数（1 至 50），计算前 3 和前 5 时使用全量已列伙伴。每月 `top3` 和 `top5` 返回 `share_pct` 与 `lower_bound_pct`。

季节性通过 `GET /api/v1/comtrade/china-exports/seasonality` 或 MCP `china_trade_seasonality` 查询。参数 `years` 为 1 至 5，`partner_code=0` 表示全球。每月返回 `value_usd`、上一年同月的 `baseline`、`yoy_pct` 和 `yoy_status`。截至月之后的月份不参与统计。

### 区域贸易弦图

在「全球贸易采集 → 贸易分析」展开「区域贸易弦图」。默认比较中国、美国、欧盟、东盟，可以再选择日本、韩国、印度或澳大利亚。可查全部商品或一个 HS 商品，选定版本，按单月或近 3、6、12 个月累计。自动截至月在最近有完成记录的 12 个月内优先选择报告方覆盖较齐的窗口，也可指定月份。

以出口方申报统计，箭头沿出口方到目的地，两个方向独立。按报告月份汇总欧盟、东盟成员之间的对外流量。右侧采集覆盖按「出口报告方 × 月份」计，明细表的双边月份覆盖按「出口报告方 × 目的伙伴 × 月份」计。虚边按已观测小计绘制，缺报或待核验金额留空，实报的零仍显示在表中。点弦或顺序明细可以追到逐月报告方和来源文件。

REST 路径为 `GET /api/v1/comtrade/analysis/regional-trade`，MCP 工具为 `regional_trade_flows`。共同参数为 `cmd_code`（默认 `TOTAL`）、`classification_code`、`months`（1 至 12）和 `end_period`。区域键为 `china`、`us`、`eu`、`asean`、`japan`、`korea`、`india`、`australia`，REST 的 `regions` 用逗号分隔，MCP 用数组。指定不同的 `origin` 和 `destination` 返回一个方向的 `by_month` 及文件 ID。区间未覆盖齐全时 `value_usd` 为空，`observed_value_usd` 保留已核验文件中的已观测小计。

## 将现有服务升级到 5.21.0

解压源码包，在原 TradeView Python 环境安装并沿用原启动参数、配置和数据目录。原来启用了 Tushare 的部署可执行：

```bash
python -m pip install -e ".[tushare]"
```

保留部署原有的其他可选依赖。按原方式重启 TradeView 进程。分析直接读取内置 UN Comtrade 采集台账及本地 Parquet，无需重新同步已有月份。只代理外部采集服务的部署缺少本地核验条件，分组统计和市场分析会返回 HTTP 409。

## 把 Agent 接进来

支持 Streamable HTTP 的 Agent 填当前 TradeView 地址加 `/mcp`。例如内网服务为 `http://192.168.0.234:8718`，对应地址为 `http://192.168.0.234:8718/mcp`。控制台「配置与诊断」中的连接说明也会显示当前地址。Agent 所在机器需要能连到该内网地址。无须为 Agent 启动另一套采集器或复制数据。

给 Agent 单独分配一个长随机值，在 TradeView 服务的进程环境设为 `TRADE_VIEW_MCP_API_KEY`，重启生效。使用不同的 `TRADE_VIEW_API_KEY` 保护管理接口。只配置 MCP 密钥时，MCP 要求鉴权，原 REST 管理接口继续使用原部署的访问策略。两者均配置时，Agent 使用专用密钥只能调用准许的贸易读取接口。UN Comtrade 订阅密钥仍由服务端采集器使用。

**Codex 接入示例**。在启动 Codex 的环境中设置同一专用密钥，在 Codex 配置中加入：

```toml
[mcp_servers.tradeview]
url = "http://192.168.0.234:8718/mcp"
bearer_token_env_var = "TRADE_VIEW_MCP_API_KEY"
```

更多 Codex 配置示例见官方文档。[Codex MCP 配置](https://developers.openai.com/codex/mcp/)

其他支持 HTTP 的客户端可发送 `Authorization: Bearer <专用密钥>` 或 `X-API-Key: <专用密钥>`。本机名和 IP 地址可直接作为服务地址。通过自定义 DNS 名称或反向代理访问时，在 TradeView 服务环境变量 `TRADE_VIEW_MCP_ALLOWED_HOSTS` 填入对外主机名，多个主机名用逗号分隔，省略协议和端口。

**仅支持 stdio 的 Agent**。在 Agent 机器安装本包，把 `trade-view-mcp` 设为 MCP 启动命令（必要时填其绝对路径），并通过该客户端的子进程环境配置 `TRADE_VIEW_URL=http://192.168.0.234:8718` 和专用密钥 `TRADE_VIEW_MCP_API_KEY`。这里的 URL 填服务根地址。适配器只访问配置的 TradeView，服务与数据继续保留在原机器。

## 十四个只读工具

| MCP 工具 | 可回答的问题 | 主要参数 |
| --- | --- | --- |
| `search_hs` | 产品对应哪些候选编码，本地采到过哪些商品？ | `q`、`classification_code`、`source=imported/observed` |
| `list_trade_reporters` | 本地目录包含哪些报告国或关税区、代码是什么？ | `q` 可填代码、ISO 或源表名称 |
| `list_trade_availability` | 上游为某国某月发布了哪些数据集，声明行数多少？ | `reporter_code`、`period`、`classification_code` |
| `query_trade_records` | 查询一笔本地贸易观测及其来源 | `cmd_code`、版本、流向、报告国、伙伴和月份范围 |
| `trade_statistics` | 某商品每月进口多少、各国出口多少、伙伴各占多少金额？ | 商品、版本、`period_from`、`period_to`、`flow_code=M/X`、`group_by=period/reporter/partner` |
| `rank_import_markets` | 在同一时间窗口，哪些进口市场增量最大？ | `cmd_code`、版本、`months`、可选 `end_period`、`partner_code`、`sort`、`comparable_only`、`include_scatter` |
| `get_import_market` | 某个市场各月从哪里进口，基准来源份额如何变化？ | 与排名使用相同口径，加 `reporter_code` |
| `china_export_products` | 中国进出口商品排名和份额如何？ | `flow_code=X/M`、`period`、`months`、`classification_code`、`hs_level`、`parent_code` |
| `china_export_destinations` | 中国从哪里进口，出口流向哪里？ | `flow_code=X/M`、`period`、`months`、`cmd_code`、`destination_grouping`、`tail_pct` |
| `china_export_trend` | 中国进出口一个商品或一个伙伴的金额和占比如何变化？ | `flow_code=X/M`、`period_from`、`period_to`、版本、可选商品和伙伴 |
| `china_trade_balance` | 中国贸易总顺差或逆差是多少，主要来自哪些伙伴？ | `period`、`months`、`classification_code`、`cmd_code`、`destination_grouping`、`tail_pct` |
| `china_trade_partner` | 哪几个月、哪些商品推动了某伙伴的贸易差额变化？ | `partner`、`period`、`classification_code`、`months`、`cmd_code`、`product_prefix`、`destination_grouping` |
| `china_trade_matrix` | 哪些商品在哪些伙伴市场的贸易额、同比增减或顺逆差突出？ | `period`、`months`、`classification_code`、`cmd_code`、`destination_grouping`、`limit` |
| `china_trade_structure` | 进口或出口的主要商品结构如何逐月变化？ | `period`、`months`、`classification_code`、`flow_code`、`scope_code`、`hs_level`、`limit` |
| `china_trade_concentration` | 贸易是否更集中于前 3 或前 5 大伙伴？ | `period`、`months`、`classification_code`、`cmd_code`、`flow_code`、`limit` |
| `china_trade_seasonality` | 所选商品或伙伴的历年同月贸易额和同比如何？ | `period`、`years`、`classification_code`、`cmd_code`、`partner_code`、`flow_code` |
| `regional_trade_flows` | 比较区域之间的方向、金额、覆盖和来源 | `regions`、`cmd_code`、`classification_code`、`months`、`end_period`、`origin`、`destination` |

MCP 统一用 `cmd_code` 和 `classification_code` 表示商品和版本。月份是六位 `YYYYMM`。先用 `search_hs` 查名称或编码前缀，`source=imported` 查已导入目录，`observed` 查已采商品。报告国/伙伴使用 UN Comtrade 的数字代码，保留原关税区口径。分页工具支持 `page`、`page_size`（至多 100 行）。市场和分组统计使用精确的 2、4 或 6 位编码及 H0–H6 之一；同一编码的不同修订版分别查询。

例如，可以直接对 Agent 说：

> 在 TradeView 已采商品里找电动机，列出候选编码和版本。选定产品后，按上一个可比的 12 个月列出进口增量最大的五个市场，并注明每个市场覆盖了几个月。再查第一名从中国进口的份额变化，给我能回查的月份和来源文件编号。

也可直接调用通用统计。下面的 `850152` 只是查询示例，请按本地数据选择月份、版本与商品。

```json
{
  "cmd_code": "850152",
  "classification_code": "H6",
  "reporter_code": 156,
  "flow_code": "X",
  "period_from": "202501",
  "period_to": "202512",
  "group_by": "period"
}
```

REST 的共同前缀是 `/api/v1/comtrade`，四个 GET 路径分别为 `/observations`、`/statistics`、`/analysis/markets` 和 `/analysis/market/{reporter_code}`。仅 REST 的 `/statistics` 把商品、版本参数命名为 `hs_code`、`hs_version`。可在本机 TradeView 的 `/docs` 查看请求参数。

## 怎样解释结果

- **金额与流向**。金额为上报的 `primaryValue`（名义美元）。进口市场采用进口方申报数据，出口可用通用统计单查。World 伙伴代码为 0。按月或报告国统计时，未指定伙伴就取 World 合计；按伙伴统计默认列出单个国家或关税区。World 与伙伴明细不会重复相加。
- **样本与缺数**。分组范围最长 36 个月。未指定报告国时，样本为所选区间和版本在本地目录中出现的单个报告国或关税区。结果提供预期、已核验及有金额的报告国月份数。缺失月份或没有商品观测时保留未知；明确报零的记录保留 0。只有样本完整才有 `value_usd`，部分观测用 `observed_value_usd`。
- **份额和增长**。份额以同一报告国、商品和期间的 World 进口额为分母。零分母、矛盾金额或缺报的比例为空。若两期数据齐全，基准来源的进口增量分解为「基期份额 × 市场进口增量」和「本期市场进口额 × 份额变化」之和，计算时份额取 0 至 1 之间的比例。此项是算术分解。
- **可追溯性**。明细提供任务与文件编号。市场详情逐月给出 World 和所选来源的对应编号，分组统计每组最多返回 8 个证据样本。查看金额时同时保留版本、流向、月份、覆盖和编号，可以复核每一步。当地已有一个完整月份时即可查该月明细与统计，尚缺上年同期的同比指标显示为空。
