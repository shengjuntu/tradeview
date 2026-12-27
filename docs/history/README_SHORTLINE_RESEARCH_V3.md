# trade_view shortline + research v3

新增内容：
- limit_up 支持导入题材映射 CSV：`trade-view limit-up-import-theme-csv --csv path.csv`
- limit_up 梯队图支持 `--group-by theme`
- limit_up 增加 `limit-up-daily-run`，可在一个滚动窗口里同时构建涨停池与次日标签
- multibagger 增加 `--max-latest-from-peak-drop-pct` 与 `--min-gain-to-latest` 过滤
- multibagger 增加 `multibagger-events` 查看 run 过程事件
