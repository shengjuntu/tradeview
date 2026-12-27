
# trade_view.shortline.limit_up

合并自 limit_up_tracker 的短线涨停子系统。

- 直接读取 `data_dir/daily/*.parquet`
- 不再重复把原始日线导入自己的 DuckDB
- 只把派生结果写入 `data_dir/shortline/limit_up/limit_up.duckdb`

常用命令：

```bash
trade-view limit-up-init
trade-view limit-up-build-pool --start-date 2026-04-01 --end-date 2026-04-20
trade-view limit-up-build-next-day-labels --start-date 2026-04-01 --end-date 2026-04-20
trade-view limit-up-list-pool --trade-date 2026-04-20
trade-view limit-up-ladder --trade-date 2026-04-20
```

---

## V3.7 打板专题数据

新增 Tushare 打板专题接口接入。详见 `README_LIMIT_UP_DABAN_V3_7.md`。

常用命令：

```bat
trade-view limit-up-init
trade-view limit-up-sync-daban --trade-date 20260426
trade-view limit-up-sync-daban --trade-date 20260426 --apis all
trade-view limit-up-sync-daban-range --start-date 20260401 --end-date 20260426
trade-view limit-up-daban-day --trade-date 20260426
```
