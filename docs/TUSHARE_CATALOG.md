# Tushare 核心采集目录

核对日期：2026-11-10。本表从本版登记表生成；上游权限、限额以所链接官方文档和实际账号为准。

| 接口 | 业务对象 | 主键 | 单次上限 | 官方文档 |
|---|---|---|---|---|
| stock_basic | 股票基础信息 | ts_code | 6000 | [官方定义](https://tushare.pro/document/2?doc_id=25) |
| trade_cal | 交易日历 | exchange + cal_date | 6000 | [官方定义](https://tushare.pro/document/2?doc_id=26) |
| daily | 未复权日线 | ts_code + trade_date | 6000 | [官方定义](https://tushare.pro/document/2?doc_id=27) |
| adj_factor | 复权因子 | ts_code + trade_date | 6000 | [官方定义](https://tushare.pro/document/2?doc_id=28) |
| daily_basic | 每日指标 | ts_code + trade_date | 6000 | [官方定义](https://tushare.pro/document/2?doc_id=32) |
| stk_limit | 每日涨跌停价 | ts_code + trade_date | 5800 | [官方定义](https://tushare.pro/document/2?doc_id=183) |
| limit_list_d | 涨跌停统计 | ts_code + trade_date + limit | 2500 | [官方定义](https://tushare.pro/document/2?doc_id=298) |
| limit_list_ths | 同花顺涨跌停池 | ts_code + trade_date + limit_type + market | 4000 | [官方定义](https://tushare.pro/document/2?doc_id=355) |
| limit_step | 连板天梯 | ts_code + trade_date | 2000 | [官方定义](https://tushare.pro/document/2?doc_id=356) |
| limit_cpt_list | 涨停板块 | ts_code + trade_date | 2000 | [官方定义](https://tushare.pro/document/2?doc_id=357) |
| top_list | 龙虎榜每日明细 | ts_code + trade_date + reason | 10000 | [官方定义](https://tushare.pro/document/2?doc_id=106) |
| top_inst | 龙虎榜机构明细 | ts_code + trade_date + exalter + side + reason | 10000 | [官方定义](https://tushare.pro/document/2?doc_id=107) |

## 分区与完整性

- stock_basic 按交易所和上市状态分区；单股票查询仍受请求范围验证。
- trade_cal 按交易所和有界时间段获取。其他日期范围先依赖完整交易日历，逐交易日请求。
- THS 默认按五类池（含冲刺涨停）×HS/GEM/STAR三市场分区；显式参数仅采所选范围，市场也参与业务键。涨跌停类型分别请求，防止默认只采到一个池。
- 达到上限不按成功完整数据提交；原始响应仍保留，任务与清单说明需缩小范围。
- 不假定某接口支持未在官方输入中说明的limit/offset。
- 空响应保留既有数据并在分区结果和warnings体现；存在旧数据不代表本批采集已完成。

## 字段与单位

### stock_basic

允许输入：ts_code, list_status, exchange

| 原生字段 | 存储类型 | 单位 |
|---|---|---|
| ts_code | VARCHAR | 保留原生口径 |
| symbol | VARCHAR | 保留原生口径 |
| name | VARCHAR | 保留原生口径 |
| area | VARCHAR | 保留原生口径 |
| industry | VARCHAR | 保留原生口径 |
| fullname | VARCHAR | 保留原生口径 |
| enname | VARCHAR | 保留原生口径 |
| cnspell | VARCHAR | 保留原生口径 |
| market | VARCHAR | 保留原生口径 |
| exchange | VARCHAR | 保留原生口径 |
| curr_type | VARCHAR | 保留原生口径 |
| list_status | VARCHAR | 保留原生口径 |
| list_date | VARCHAR | 保留原生口径 |
| delist_date | VARCHAR | 保留原生口径 |
| is_hs | VARCHAR | 保留原生口径 |
| act_name | VARCHAR | 保留原生口径 |
| act_ent_type | VARCHAR | 保留原生口径 |

附加来源、采集时间、批次和原生payload；日线另附volume_shares、amount_cny。

### trade_cal

允许输入：start_date, end_date, exchange, is_open

| 原生字段 | 存储类型 | 单位 |
|---|---|---|
| exchange | VARCHAR | 保留原生口径 |
| cal_date | VARCHAR | 保留原生口径 |
| pretrade_date | VARCHAR | 保留原生口径 |
| is_open | DOUBLE | 保留原生口径 |

附加来源、采集时间、批次和原生payload；日线另附volume_shares、amount_cny。

### daily

允许输入：trade_date, start_date, end_date, ts_code

| 原生字段 | 存储类型 | 单位 |
|---|---|---|
| ts_code | VARCHAR | 保留原生口径 |
| trade_date | VARCHAR | 保留原生口径 |
| open | DOUBLE | CNY |
| high | DOUBLE | 保留原生口径 |
| low | DOUBLE | 保留原生口径 |
| close | DOUBLE | CNY |
| pre_close | DOUBLE | 保留原生口径 |
| change | DOUBLE | 保留原生口径 |
| pct_chg | DOUBLE | % |
| vol | DOUBLE | 手 |
| amount | DOUBLE | 千元 |

附加来源、采集时间、批次和原生payload；日线另附volume_shares、amount_cny。

### adj_factor

允许输入：trade_date, start_date, end_date, ts_code

| 原生字段 | 存储类型 | 单位 |
|---|---|---|
| ts_code | VARCHAR | 保留原生口径 |
| trade_date | VARCHAR | 保留原生口径 |
| adj_factor | DOUBLE | 保留原生口径 |

附加来源、采集时间、批次和原生payload；日线另附volume_shares、amount_cny。

### daily_basic

允许输入：trade_date, start_date, end_date, ts_code

| 原生字段 | 存储类型 | 单位 |
|---|---|---|
| ts_code | VARCHAR | 保留原生口径 |
| trade_date | VARCHAR | 保留原生口径 |
| close | DOUBLE | CNY |
| turnover_rate | DOUBLE | % |
| turnover_rate_f | DOUBLE | 保留原生口径 |
| volume_ratio | DOUBLE | 保留原生口径 |
| pe | DOUBLE | 保留原生口径 |
| pe_ttm | DOUBLE | 保留原生口径 |
| pb | DOUBLE | 保留原生口径 |
| ps | DOUBLE | 保留原生口径 |
| ps_ttm | DOUBLE | 保留原生口径 |
| dv_ratio | DOUBLE | 保留原生口径 |
| dv_ttm | DOUBLE | 保留原生口径 |
| total_share | DOUBLE | 万股 |
| float_share | DOUBLE | 万股 |
| free_share | DOUBLE | 保留原生口径 |
| total_mv | DOUBLE | 万元 |
| circ_mv | DOUBLE | 万元 |

附加来源、采集时间、批次和原生payload；日线另附volume_shares、amount_cny。

### stk_limit

允许输入：trade_date, start_date, end_date, ts_code

| 原生字段 | 存储类型 | 单位 |
|---|---|---|
| ts_code | VARCHAR | 保留原生口径 |
| trade_date | VARCHAR | 保留原生口径 |
| pre_close | DOUBLE | 保留原生口径 |
| up_limit | DOUBLE | 保留原生口径 |
| down_limit | DOUBLE | 保留原生口径 |

附加来源、采集时间、批次和原生payload；日线另附volume_shares、amount_cny。

### limit_list_d

允许输入：trade_date, start_date, end_date, ts_code, limit_type

| 原生字段 | 存储类型 | 单位 |
|---|---|---|
| ts_code | VARCHAR | 保留原生口径 |
| trade_date | VARCHAR | 保留原生口径 |
| name | VARCHAR | 保留原生口径 |
| industry | VARCHAR | 保留原生口径 |
| first_time | VARCHAR | 保留原生口径 |
| last_time | VARCHAR | 保留原生口径 |
| up_stat | VARCHAR | 保留原生口径 |
| limit | VARCHAR | 保留原生口径 |
| close | DOUBLE | 保留原生口径 |
| pct_chg | DOUBLE | 保留原生口径 |
| amount | DOUBLE | 保留原生口径 |
| limit_amount | DOUBLE | 保留原生口径 |
| float_mv | DOUBLE | 保留原生口径 |
| total_mv | DOUBLE | 保留原生口径 |
| turnover_ratio | DOUBLE | 保留原生口径 |
| fd_amount | DOUBLE | 保留原生口径 |
| open_times | DOUBLE | 保留原生口径 |
| limit_times | DOUBLE | 保留原生口径 |

附加来源、采集时间、批次和原生payload；日线另附volume_shares、amount_cny。

### limit_list_ths

允许输入：trade_date, start_date, end_date, ts_code, limit_type, market

| 原生字段 | 存储类型 | 单位 |
|---|---|---|
| ts_code | VARCHAR | 保留原生口径 |
| trade_date | VARCHAR | 保留原生口径 |
| name | VARCHAR | 保留原生口径 |
| limit_type | VARCHAR | 保留原生口径 |
| market | VARCHAR | 保留原生口径 |
| tag | VARCHAR | 保留原生口径 |
| status | VARCHAR | 保留原生口径 |
| lu_desc | VARCHAR | 保留原生口径 |
| first_lu_time | VARCHAR | 保留原生口径 |
| last_lu_time | VARCHAR | 保留原生口径 |
| price | DOUBLE | 保留原生口径 |
| pct_chg | DOUBLE | 保留原生口径 |
| open_num | DOUBLE | 保留原生口径 |
| limit_order | DOUBLE | 保留原生口径 |
| limit_amount | DOUBLE | 保留原生口径 |
| turnover_rate | DOUBLE | 保留原生口径 |
| free_float | DOUBLE | 保留原生口径 |
| lu_limit_order | DOUBLE | 保留原生口径 |
| limit_up_suc_rate | DOUBLE | 保留原生口径 |
| turnover | DOUBLE | 保留原生口径 |
| rise_rate | DOUBLE | 保留原生口径 |
| sum_float | DOUBLE | 保留原生口径 |

附加来源、采集时间、批次和原生payload；日线另附volume_shares、amount_cny。

### limit_step

允许输入：trade_date, start_date, end_date, ts_code

| 原生字段 | 存储类型 | 单位 |
|---|---|---|
| ts_code | VARCHAR | 保留原生口径 |
| trade_date | VARCHAR | 保留原生口径 |
| name | VARCHAR | 保留原生口径 |
| nums | DOUBLE | 保留原生口径 |

附加来源、采集时间、批次和原生payload；日线另附volume_shares、amount_cny。

### limit_cpt_list

允许输入：trade_date, start_date, end_date, ts_code

| 原生字段 | 存储类型 | 单位 |
|---|---|---|
| ts_code | VARCHAR | 保留原生口径 |
| trade_date | VARCHAR | 保留原生口径 |
| name | VARCHAR | 保留原生口径 |
| up_stat | VARCHAR | 保留原生口径 |
| days | DOUBLE | 保留原生口径 |
| cons_nums | DOUBLE | 保留原生口径 |
| up_nums | DOUBLE | 保留原生口径 |
| pct_chg | DOUBLE | 保留原生口径 |

附加来源、采集时间、批次和原生payload；日线另附volume_shares、amount_cny。

### top_list

允许输入：trade_date, start_date, end_date, ts_code

| 原生字段 | 存储类型 | 单位 |
|---|---|---|
| ts_code | VARCHAR | 保留原生口径 |
| trade_date | VARCHAR | 保留原生口径 |
| name | VARCHAR | 保留原生口径 |
| reason | VARCHAR | 保留原生口径 |
| close | DOUBLE | 保留原生口径 |
| pct_change | DOUBLE | 保留原生口径 |
| turnover_rate | DOUBLE | 保留原生口径 |
| amount | DOUBLE | 保留原生口径 |
| l_sell | DOUBLE | 保留原生口径 |
| l_buy | DOUBLE | 保留原生口径 |
| l_amount | DOUBLE | 保留原生口径 |
| net_amount | DOUBLE | 保留原生口径 |
| net_rate | DOUBLE | 保留原生口径 |
| amount_rate | DOUBLE | 保留原生口径 |
| float_values | DOUBLE | 保留原生口径 |

附加来源、采集时间、批次和原生payload；日线另附volume_shares、amount_cny。

### top_inst

允许输入：trade_date, start_date, end_date, ts_code

| 原生字段 | 存储类型 | 单位 |
|---|---|---|
| ts_code | VARCHAR | 保留原生口径 |
| trade_date | VARCHAR | 保留原生口径 |
| exalter | VARCHAR | 保留原生口径 |
| side | VARCHAR | 保留原生口径 |
| reason | VARCHAR | 保留原生口径 |
| buy | DOUBLE | 保留原生口径 |
| buy_rate | DOUBLE | 保留原生口径 |
| sell | DOUBLE | 保留原生口径 |
| sell_rate | DOUBLE | 保留原生口径 |
| net_buy | DOUBLE | 保留原生口径 |

附加来源、采集时间、批次和原生payload；日线另附volume_shares、amount_cny。
