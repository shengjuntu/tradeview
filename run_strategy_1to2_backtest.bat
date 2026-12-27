@echo off
setlocal EnableExtensions EnableDelayedExpansion
chcp 65001 >nul

REM V4.0 1to2 strategy quick backtest
REM Usage:
REM   run_strategy_1to2_backtest.bat START_DATE END_DATE [MIN_SCORE]
REM Example:
REM   run_strategy_1to2_backtest.bat 20250101 20260426 65

if "%~1"=="" goto :usage
if "%~2"=="" goto :usage
set "START_DATE=%~1"
set "END_DATE=%~2"
set "MIN_SCORE=%~3"
if "%MIN_SCORE%"=="" set "MIN_SCORE=65"

echo.
echo ============================================================
echo [1to2_v1 backtest]
echo   START_DATE = %START_DATE%
echo   END_DATE   = %END_DATE%
echo   MIN_SCORE  = %MIN_SCORE%
echo ============================================================
echo.

call trade-view limit-up-strategy-backtest --strategy 1to2_v1 --start-date %START_DATE% --end-date %END_DATE% --min-score %MIN_SCORE%
if errorlevel 1 goto :fail

echo.
echo [recent runs]
call trade-view limit-up-strategy-backtest-runs --strategy 1to2_v1
exit /b 0

:usage
echo Usage:
echo   %~nx0 START_DATE END_DATE [MIN_SCORE]
echo Example:
echo   %~nx0 20250101 20260426 65
exit /b 2

:fail
echo.
echo [FAILED] 1to2 backtest failed.
exit /b 1
