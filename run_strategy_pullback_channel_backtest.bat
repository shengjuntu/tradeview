@echo off
setlocal EnableExtensions
chcp 65001 >nul

set START_DATE=%~1
set END_DATE=%~2
set MIN_SCORE=%~3
if "%START_DATE%"=="" set START_DATE=20250101
if "%END_DATE%"=="" (
  for /f %%i in ('powershell -NoProfile -Command "Get-Date -Format yyyyMMdd"') do set END_DATE=%%i
)
if "%MIN_SCORE%"=="" set MIN_SCORE=65

echo [RUN] pullback_channel_v1 backtest %START_DATE% - %END_DATE%, min_score=%MIN_SCORE%
trade-view limit-up-strategy-backtest ^
  --strategy pullback_channel_v1 ^
  --start-date %START_DATE% ^
  --end-date %END_DATE% ^
  --min-score %MIN_SCORE% ^
  --config config/strategies/pullback_channel_v1.yaml
