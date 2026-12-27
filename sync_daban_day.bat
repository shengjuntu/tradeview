@echo off
setlocal EnableExtensions EnableDelayedExpansion
chcp 65001 >nul

REM Sync Tushare 打板专题数据 for one trade date.
REM Usage:
REM   sync_daban_day.bat TRADE_DATE [APIS]
REM Examples:
REM   sync_daban_day.bat 20260426
REM   sync_daban_day.bat 20260426 all
REM   sync_daban_day.bat 20260426 limit_list_ths,limit_step,limit_cpt_list

if "%~1"=="" goto :usage
set "TRADE_DATE=%~1"
set "APIS=%~2"
if "%APIS%"=="" set "APIS=core"

echo.
echo ============================================================
echo [daban sync]
echo   TRADE_DATE = %TRADE_DATE%
echo   APIS       = %APIS%
echo ============================================================
echo.

call trade-view limit-up-sync-daban --trade-date %TRADE_DATE% --apis %APIS%
if errorlevel 1 goto :fail

echo.
echo ============================================================
echo [SUCCESS] daban sync finished for %TRADE_DATE%
echo ============================================================
exit /b 0

:usage
echo Usage:
echo   %~nx0 TRADE_DATE [APIS]
echo.
echo APIS: core, all, or comma list.
exit /b 2

:fail
echo.
echo ============================================================
echo [FAILED] daban sync failed for %TRADE_DATE%
echo ============================================================
exit /b 1
