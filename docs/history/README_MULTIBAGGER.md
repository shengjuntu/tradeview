
# trade_view.research.multibagger

合并自 bs10x_v2 的研究型多倍股扫描子系统。

- 直接读取 `data_dir/daily/*.parquet`
- 保留 run / scan_result / run_event 的可复现研究模式
- 不再维护独立 ingest / universe 流程

常用命令：

```bash
trade-view multibagger-init
trade-view multibagger-scan --start-date 2018-01-01 --end-date 2026-04-20 --min-gain 10 --min-bars 200 --min-hold-bars 60
trade-view multibagger-runs
trade-view multibagger-results --run-id <run_id>
```
