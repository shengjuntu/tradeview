@echo off
setlocal EnableExtensions EnableDelayedExpansion
chcp 65001 >nul

REM ============================================================
REM sync_shortline_lifecycle_day.bat
REM Sync daban data, build canonical facts, update research-pool membership, and run daily model evaluation.
REM
REM Usage:
REM   sync_shortline_lifecycle_day.bat TRADE_DATE [APIS]
REM
REM Examples:
REM   sync_shortline_lifecycle_day.bat 20260426
REM   sync_shortline_lifecycle_day.bat 20260426 all
REM ============================================================

if "%~1"=="" goto :usage
set "TRADE_DATE=%~1"
set "APIS=%~2"
if "%APIS%"=="" set "APIS=core"

echo.
echo ============================================================
echo [shortline lifecycle day]
echo   TRADE_DATE = %TRADE_DATE%
echo   APIS       = %APIS%
echo ============================================================
echo.

echo.
echo ------------------------------------------------------------
echo [RUN] Sync Tushare daban raw data
echo ------------------------------------------------------------
call trade-view limit-up-sync-daban --trade-date %TRADE_DATE% --apis %APIS%
if errorlevel 1 goto :fail

echo.
echo ------------------------------------------------------------
echo [RUN] Build canonical facts
echo ------------------------------------------------------------
call trade-view limit-up-build-canonical --trade-date %TRADE_DATE%
if errorlevel 1 goto :fail

echo.
echo ------------------------------------------------------------
echo [RUN] Update research pool membership
echo ------------------------------------------------------------
call trade-view limit-up-update-research-pool --trade-date %TRADE_DATE%
if errorlevel 1 goto :fail

echo.
echo ------------------------------------------------------------
echo [RUN] Evaluate research pool state model
echo ------------------------------------------------------------
call trade-view limit-up-evaluate-research-pool --trade-date %TRADE_DATE% --lookback 120
if errorlevel 1 goto :fail

echo.
echo ------------------------------------------------------------
echo [RUN] Show active research pool
echo ------------------------------------------------------------
call trade-view limit-up-research-pool --trade-date %TRADE_DATE% --active-only --limit 80
if errorlevel 1 goto :fail

echo.
echo ============================================================
echo [SUCCESS] shortline lifecycle finished for %TRADE_DATE%
echo ============================================================
exit /b 0

:usage
echo Usage:
echo   %~nx0 TRADE_DATE [APIS]
echo.
echo Example:
echo   %~nx0 20260426
echo   %~nx0 20260426 all
exit /b 2

:fail
echo.
echo ============================================================
echo [FAILED] shortline lifecycle failed for %TRADE_DATE%
echo ============================================================
exit /b 1
