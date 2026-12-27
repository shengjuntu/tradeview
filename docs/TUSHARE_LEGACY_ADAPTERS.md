# Tushare 旧版专用适配器核对记录

核对日期：2026-11-10。依据仅为各接口的 Tushare 官方文档，链接见下表。未使用真实账户调用，也未据账户积分推断实际权限或频次。

v5.7 的「季度财报」新增了按报告期采集全市场的独立入口，用途和数据位置见 [README](../README.md)。下文描述旧版逐股路径。

## 本轮边界

v5.0.0 的统一采集目录覆盖 12 个核心接口：`stock_basic`、`trade_cal`、`daily`、`adj_factor`、`daily_basic`、`stk_limit`、`limit_list_d`、`limit_list_ths`、`limit_step`、`limit_cpt_list`、`top_list`、`top_inst`。

财务、公司图谱等已有专用采集接口继续保留。它们尚未全部迁移到 `collection` 的统一目录、分区计划、原始快照和采集状态中，不能将“核心 12 项对齐”理解为已覆盖全部 Tushare API。

财务旧版路径：`src/trade_view/fundamentals/adapters.py`。服务调用路径：`FundamentalsEngine.sync_table()` → 下表中的 `fetch_*()` → Tushare 同名接口。保留返回的原生字段与数值单位；此适配层不统一修改财务金额单位。

## 九个财务接口的官方约定

“未注明”表示核对的官方接口页面没有给出单次行数限制；不表示没有限制，也不构成历史数据完整性保证。下表列出的“上限”是文档中的单次返回行数限制，未额外发送未经这些页面确认的 `limit` / `offset` 参数。

| 旧版方法 / Tushare 接口 | 官方输入参数 | 日期语义 | 官方单次上限 | 官方依据 |
| --- | --- | --- | --- | --- |
| `fetch_income` / `income` | 必填 `ts_code`；可选 `ann_date,f_ann_date,start_date,end_date,period,report_type,comp_type` | `start_date/end_date` 按公告日期；`period` 是季度报告期 | 未注明 | [利润表](https://tushare.pro/document/2?doc_id=33) |
| `fetch_balancesheet` / `balancesheet` | 必填 `ts_code`；可选 `ann_date,start_date,end_date,period,report_type,comp_type` | `start_date/end_date` 按公告日期；`period` 是季度报告期 | 未注明 | [资产负债表](https://tushare.pro/document/2?doc_id=36) |
| `fetch_cashflow` / `cashflow` | 必填 `ts_code`；可选 `ann_date,f_ann_date,start_date,end_date,period,report_type,comp_type,is_calc` | `start_date/end_date` 按公告日期；`period` 是季度报告期 | 未注明 | [现金流量表](https://tushare.pro/document/2?doc_id=44) |
| `fetch_indicator` / `fina_indicator` | 必填 `ts_code`；可选 `ann_date,start_date,end_date,period` | `start_date/end_date` 按**报告期**；不是公告日期 | 100 条 | [财务指标](https://tushare.pro/document/2?doc_id=79) |
| `fetch_forecast` / `forecast` | `ts_code/ann_date` 二选一；可选 `start_date,end_date,period,type` | `start_date/end_date` 按公告日期 | 3500 条 | [业绩预告](https://tushare.pro/document/2?doc_id=45) |
| `fetch_express` / `express` | 必填 `ts_code`；可选 `ann_date,start_date,end_date,period` | `start_date/end_date` 按公告日期 | 未注明 | [业绩快报](https://tushare.pro/document/2?doc_id=46) |
| `fetch_dividend` / `dividend` | `ts_code,ann_date,record_date,ex_date,imp_ann_date` 至少一个非空 | 各日期均为精确日期筛选；页面未列范围参数 | 2000 条 | [分红送股](https://tushare.pro/document/2?doc_id=103) |
| `fetch_fina_audit` / `fina_audit` | 必填 `ts_code`；可选 `ann_date,start_date,end_date,period` | `start_date/end_date` 按公告日期 | 未注明 | [财务审计意见](https://tushare.pro/document/2?doc_id=80) |
| `fetch_disclosure_date` / `disclosure_date` | 可选 `ts_code,end_date,pre_date,ann_date,actual_date` | 上游 `end_date` 是**财报周期**；其余日期各指计划、最新公告、实际披露日期 | 6000 条 | [财报披露计划](https://tushare.pro/document/2?doc_id=162) |

上述普通利润表、资产负债表、现金流量表、指标、预告和快报接口的官方说明均区分了单股历史与季度全市场的 VIP 接口。现有适配器只按单股调用，未自动切换 VIP、未合并多股票参数。

## 已修正的调用与保护

1. `fina_audit` 按官方支持的公告日期范围传递 `start_date/end_date`，不再无条件下载全量后本地截取。
2. `dividend` 不发送上游未列出的范围参数；按单股获取响应后，旧适配器的范围参数明确对应本地 `ann_date`。
3. `disclosure_date` 不把范围终点错传为上游 `end_date`；旧适配器仍按单股调用，范围参数明确对应本地 `pre_date`。这用于筛选计划披露日，不代表“当时已经知道的计划”；历史可知性仍应由公告时间控制。
4. 对官方已知上限，**先检查原始返回行数，再做任何本地筛选**。达到或超过上限即抛出 `IncompleteFinancialResponse`，不把可能截断的结果交给后续存储，也不将筛选后的空结果报告为完整成功。
5. 日期统一接受 `YYYYMMDD` 或 `YYYY-MM-DD`，发送上游时使用 `YYYYMMDD`；无效日期或反向区间在发起请求前失败。
6. 对请求了本地范围的接口，缺少指定日期字段、或该字段存在无法判定的日期时直接失败，不偷偷退回报告期等其他字段。
7. 非 DataFrame 响应（包括 `None`）按错误处理；返回明确属于其他股票的数据也会失败。

## 仍需明确的限制

- 达到已知上限时，本轮选择停止该项同步。应使用官方支持的更窄日期或报告期继续采集，不能通过猜测 `offset` 参数绕过。
- `dividend`、`disclosure_date` 的范围为本地筛选；达到上限时会在筛选前停止。当前公开方法未提供精确日/报告期分区规划，因此没有宣称能完整获取任意长度历史。
- 官方页面未注明上限的五个接口，当前仍为一次单股范围请求；没有总数校验或独立完整性证明。下一轮迁入统一采集目录时，应补充受控日期/报告期分区、分区清单及重试。
- API 行数未达到已知上限，也不能证明数据不存在缺失；权限、字段变更、上游历史修订、日期口径都需要结合采集结果检查。
- `fina_indicator` 的范围是报告期，其他多数财务接口范围是公告期。共享 UI 中的同一日期区间并不意味着各表具有相同时间语义，查询与历史快照必须分别处理。

回归测试位于 `tests/test_legacy_financial_contracts_v5.py`，以替代客户端验证参数、上限检测时机、无效响应与本地日期范围；没有使用真实行情或测试 token。
