# Fundamentals V3.6: dividend / audit / disclosure-date extra tables

本版本把三个 Tushare 财务相关接口纳入 `fundamentals` 数据层：

- `dividend`：分红送股数据
- `fina_audit`：财务审计意见
- `disclosure_date`：财报披露计划

## 1. 同步命令

### 分红送股

```bat
trade-view fundamentals-sync --table-name dividend --symbols 300475 --start-date 20200101 --end-date 20260426
```

### 财务审计意见

```bat
trade-view fundamentals-sync --table-name fina_audit --symbols 300475 --start-date 20200101 --end-date 20260426
```

### 财报披露计划

```bat
trade-view fundamentals-sync --table-name disclosure_date --symbols 300475 --start-date 20200101 --end-date 20260426
```

### 全部财务表

`fundamentals-sync-all` 现在会包含以下 9 张表：

```text
income
balancesheet
cashflow
indicator
forecast
express
dividend
fina_audit
disclosure_date
```

```bat
trade-view fundamentals-sync-all --symbols 300475 --start-date 20200101 --end-date 20260426
```

## 2. Raw Parquet 路径

新增 raw 数据会落到：

```text
stock_data/fundamentals/raw/dividend/<symbol>.parquet
stock_data/fundamentals/raw/fina_audit/<symbol>.parquet
stock_data/fundamentals/raw/disclosure_date/<symbol>.parquet
```

## 3. Snapshot 新增字段

`fundamental_snapshot` 新增摘要字段：

```text
latest_div_proc
latest_cash_div_tax
latest_cash_div_tax_after
latest_record_date
latest_ex_date
latest_pay_date
dividend_years

audit_result
audit_agency
audit_fees
audit_sign
audit_risk_flag
audit_risk_score

next_report_end_date
next_report_pre_date
next_report_actual_date
days_to_disclosure
disclosure_changed_flag
```

执行：

```bat
trade-view fundamentals-init
```

会自动补列；已有数据库不用删除。

## 4. 构建 snapshot

同步新表后重新构建：

```bat
trade-view fundamentals-build-snapshot --symbols 300475
```

查询：

```bat
trade-view fundamentals-stock --symbol 300475
trade-view fundamentals-stock --symbol 300475 --raw
trade-view fundamentals-stock --symbol 300475 --text
```

## 5. Explain 新增能力

`fundamentals-explain-stock` 现在会识别这些问题关键词：

- 分红 / 股息 / 派息
- 审计 / 报表
- 披露 / 财报 / 日历

示例：

```bat
trade-view fundamentals-explain-stock --symbol 300475 --question "这家公司分红、审计和财报披露计划怎么样？" --text
```

## 6. 注意事项

- `dividend` 和 `fina_audit` 通常需要 Tushare 2000 积分。
- `disclosure_date` 通常需要较低积分，但不同账号权限可能有差异。
- 当前 V3.6 只把这三类数据纳入同步和 snapshot 摘要；股息率、连续分红年数精细化评分、披露日历事件驱动策略留到后续版本。
