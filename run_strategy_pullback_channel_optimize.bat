@echo off
setlocal EnableExtensions
chcp 65001 >nul

set START_DATE=%~1
set END_DATE=%~2
if "%START_DATE%"=="" set START_DATE=20250101
if "%END_DATE%"=="" (
  for /f %%i in ('powershell -NoProfile -Command "Get-Date -Format yyyyMMdd"') do set END_DATE=%%i
)

echo [RUN] pullback_channel_v1 optimize %START_DATE% - %END_DATE%
trade-view limit-up-strategy-optimize ^
  --strategy pullback_channel_v1 ^
  --start-date %START_DATE% ^
  --end-date %END_DATE% ^
  --config config/strategies/pullback_channel_v1.yaml
