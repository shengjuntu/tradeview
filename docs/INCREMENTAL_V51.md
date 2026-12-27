# 5.1 增量采集与真实台账

## 数据真实性原则

行存在、请求成功、范围完整是不同事实。台账把请求条件（数据集、股票、日期、池、市场等）、最新尝试、最近成功、当前标准库行数、来源及错误分别保留。当前失败不会因旧行还在而变绿，旧文件mtime再新也不能覆盖真实网络失败证据。

逐股证据只支持同一股票和日期；不能由某一股的记录推断全市场某日完整。THS默认五池×三市场，各分区独立；没有明确池/市场的旧文件只作观察，不推断完整。

最早采集记录来自真实采集日志。扫描旧文件只能得到数据日期与文件修改时间，无法确定初次下载时间，界面显示未知。原始文件与数据库可能重复保存同一记录，不将两者行数相加。

## 新增存储

| 位置 | 用途 |
|---|---|
| collection/manifests.sqlite → collection_partition | 每个精确分区的尝试、成功、来源、行数、完整性和错误 |
| runtime/legacy_inventory.json | 最新扫描摘要 |
| runtime/legacy_inventory.sqlite | 所有盘点/接管文件结果、完整分页、独立批次快照 |
| runtime/legacy_adoption.json | 已确认旧日线的SHA256和单位证明 |
| runtime/legacy_backups/daily | 首次有证明的旧日线转换前原件 |
| runtime/legacy_daily_migrations.jsonl | 日线转换、校验和备份记录 |
| runtime/specialized_incremental.sqlite | 财务/公告/知识的逐股请求范围与失败历史 |
| runtime/backups/fundamentals_before_v51 | 财报首次范围合并前原件 |

扫描会写新台账，但不会改源Parquet、原业务表或PDF。接管采用非破坏合并，网络已验证数据优先。重复接管同键已修订的旧数据如与此前接管值冲突，会阻止整文件接管，不更新证明或完成状态。

## 增量规则

- 默认近期5个交易日重查，修复上游修订；可以设0只补待查项。
- 已验证历史分区在当前物理存储仍足够时跳过；台账曾成功但标准库缺行时标记storage_gap重采；失败、中断、未完成分区重试。
- 空结果保存独立状态，范围外按retry_empty_days重查，不能永久当作完整；近期窗口仍复核。
- 股票清单按参考数据TTL刷新；已缓存交易日历不重复下载。计划预览不访问网络；缺失日历在计划中列出依赖。
- 已有股票模式基于已接管标准数据逐股续采。当同一天有许多股票待补时合并为一次全市场日请求，计划显示节省的请求数，官方行数上限仍失败关闭。
- 执行时重算计划，防止过期预览造成重复下载。近期修订、失败、确认空返回均保持可解释的原因。
- 分区完成立即持久化；重启任务明确中断，再提交时跳过已成功分区。预览、状态、列表的limit不能裁掉真实总数或水位。

## 财报与公告

财报九类按实际日期语义分别显示：公告日、报告期、计划披露日不可混用。局部下载与旧原始文件按业务键合并，空返回原文件不变；保留历史修订的适当键与元信息。专用增量的已请求截止日与数据最大日期分开，无新数据时不反复下载旧月份。

历史前缀无完整日志时明确未核验，不因为有max_date就宣布整个历史完整。公告索引续采保留已有PDF路径/状态，缺失文件报告missing_file，不重新下载所有PDF。图谱行业/题材等当前快照型数据只标明刷新策略，不宣称可回填历史状态。研报规范化未实现的接口不在界面冒充可用。

## 新API

均位于 `/api/v1/collection`：

| 方法与路径 | 用途 |
|---|---|
| GET /status | 实际行数/数据边界/最早日志/分区状态计数 |
| GET /coverage/{dataset} | 请求范围与实际观察对照，日期明细和完整性证据 |
| POST /incremental/plan | 无网络预览 |
| POST /incremental/sync | 提交增量作业，参数同plan加可选idempotency_key |
| GET /legacy/inventory | 最新真实扫描摘要，未扫描明确返回not_scanned |
| POST /legacy/scan | 目录盘点作业 |
| POST /legacy/adopt | 已确认格式接管作业 |
| GET /legacy/files | 完整文件台账，可按数据集/结果/scan或adopt/批次分页 |
| GET /specialized/catalog | 专用接口及其真实支持范围 |
| POST /specialized/plan | 逐股续采范围预览 |
| POST /specialized/sync | 以plan提交作业，服务端重新校验 |
| GET /specialized/history | 所有专用请求分页/状态/数据集过滤 |

增量示例：

```json
{"dataset":"daily","params":{"start_date":"20260101","end_date":"20261110"},"universe":"existing_symbols","overlap_days":5,"retry_empty_days":1}
```

逐股模式使用 `universe=requested` 并传 `params.ts_code`。全市场模式没有ts_code，不能用少数股票证据跳过全市场分区。

coverage支持start_date/end_date/ts_code/limit_type/market/exchange/list_status，以及status、limit、offset。状态筛选先作用整个范围，summary仍显示原范围计数，total是筛选结果，unfiltered_total是原范围总数。unknown筛选包含待查，failed包含中断。当前本地行数按相同股票/池/市场过滤。

legacy/files支持dataset/status/operation=scan或adopt/run_id/limit/offset。分页固定一个批次，避免下一页混入新扫描；snapshot_complete仅指遍历结束，不是数据集完整。

## 边界

这是已提供目录结构对应的服务端程序，不是在远程读取Windows硬盘。实际数据行数、起止、缺口与失败要在目标机器扫描后才知道。停牌不能从缺行猜出，空返回不等于停牌；休市仅依据已获取日历。跨数据库/文件写入不是分布式事务，失败部分有独立台账和可重试范围。大规模补采的真实吞吐、账户权限、上游限流仍需在部署环境验收。
