@echo off
setlocal EnableExtensions EnableDelayedExpansion
chcp 65001 >nul

REM Usage:
REM   run_strategy_1to2_optimize.bat [START_DATE] [END_DATE] [CONFIG]
REM Example:
REM   run_strategy_1to2_optimize.bat 20250101 20260426 config/strategies/1to2_v1.yaml

set "START_DATE=%~1"
set "END_DATE=%~2"
set "CONFIG=%~3"
if "%START_DATE%"=="" set "START_DATE=20250101"
if "%END_DATE%"=="" (
  for /f %%i in ('powershell -NoProfile -Command "Get-Date -Format yyyyMMdd"') do set "END_DATE=%%i"
)
if "%CONFIG%"=="" set "CONFIG=config/strategies/1to2_v1.yaml"

echo.
echo ============================================================
echo [1to2 strategy optimize]
echo   START_DATE = %START_DATE%
echo   END_DATE   = %END_DATE%
echo   CONFIG     = %CONFIG%
echo ============================================================
echo.

call trade-view limit-up-strategy-optimize ^
  --strategy 1to2_v1 ^
  --start-date %START_DATE% ^
  --end-date %END_DATE% ^
  --config %CONFIG% ^
  --sort-by total_return_pct ^
  --top-n 20

if errorlevel 1 (
  echo.
  echo [FAILED] optimize failed
  exit /b 1
)

echo.
echo [SUCCESS] optimize finished
exit /b 0
