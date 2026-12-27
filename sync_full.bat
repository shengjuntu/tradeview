@echo off
REM Refresh stock list
REM python trade_view_cli.py sync-list  --provider tushare --token f7fd0c107efc69fa36d1e83522c83ea7a67253b0f75a117b294cca47

REM Incremental daily sync to today
python trade_view_cli.py sync-daily --mode full --provider tushare --token 7bfb800e83be19b344664c16a570c8c3d7678914bacfb26d473518aa
