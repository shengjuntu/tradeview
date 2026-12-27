# Observe GUI Query-Only Mode

This version removes all automatic scan/ensure behavior from the GUI.

## Principle
- CLI produces data
- GUI only queries DuckDB and displays existing results

## Recommended workflow
```bash
trade-view sync-daily --mode incremental --end 20260418
trade-view observe-scan-events --all-watch --recent-days 240
trade-view observe-scan-narrative --all-watch
trade-view observe-analyze-narrative --all-watch --provider openai_compatible
trade-view observe-gui
```

## Notes
- If events are not scanned, the detail page will show `未扫描` and a command hint.
- If narrative candidates are not generated, the detail page will show `未生成（请先运行 observe-scan-narrative）`.
- If formal narratives are not generated, the detail page will show `未生成（请先运行 observe-analyze-narrative）`.
- GUI no longer refreshes candidates or narratives, and no longer selects providers.
