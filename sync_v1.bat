@echo off
REM Refresh stock list
python trade_view_cli.py sync-list

REM Incremental daily sync to today
python trade_view_cli.py sync-daily --mode incremental
