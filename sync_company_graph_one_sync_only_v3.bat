@echo off
setlocal EnableExtensions EnableDelayedExpansion
chcp 65001 >nul

REM ============================================================
REM sync_company_graph_one_sync_only_v3.bat
REM Pure sync-only script for one stock's company-graph data.
REM
REM Assumptions:
REM   1. trade-view-server is already running.
REM   2. company-graph-init has already been done.
REM   3. company basics have already been synced.
REM
REM Usage:
REM   sync_company_graph_one_sync_only_v3.bat SYMBOL [PRODUCT_START_DATE] [END_DATE] [ANN_START_DATE] [INDUSTRY_SRC]
REM
REM Example:
REM   sync_company_graph_one_sync_only_v3.bat 300475
REM   sync_company_graph_one_sync_only_v3.bat 300475 20220101 20260426 20240101 SW2021
REM
REM Optional environment variables:
REM   SKIP_PRODUCTS=1
REM   SKIP_INDUSTRIES=1
REM   SKIP_THEMES_THS=1
REM   SKIP_THEMES_DC=1
REM   SKIP_ANNS=1
REM   ANNS_DOWNLOAD_PDF=1   Download PDF files during announcement sync
REM   ANNS_OVERWRITE_PDF=1  Re-download existing PDF files
REM ============================================================

if "%~1"=="" goto :usage

set "SYMBOL=%~1"
set "PRODUCT_START_DATE=%~2"
set "END_DATE=%~3"
set "ANN_START_DATE=%~4"
set "INDUSTRY_SRC=%~5"

if "%PRODUCT_START_DATE%"=="" set "PRODUCT_START_DATE=20220101"
if "%ANN_START_DATE%"=="" set "ANN_START_DATE=20240101"
if "%INDUSTRY_SRC%"=="" set "INDUSTRY_SRC=SW2021"

if "%END_DATE%"=="" (
  for /f %%i in ('powershell -NoProfile -Command "Get-Date -Format yyyyMMdd"') do set "END_DATE=%%i"
)

echo.
set "ANNS_PDF_ARGS="
if "%ANNS_DOWNLOAD_PDF%"=="1" set "ANNS_PDF_ARGS=!ANNS_PDF_ARGS! --download-pdf"
if "%ANNS_OVERWRITE_PDF%"=="1" set "ANNS_PDF_ARGS=!ANNS_PDF_ARGS! --overwrite-pdf"

echo ============================================================
echo [company-graph sync only]
echo   SYMBOL             = %SYMBOL%
echo   PRODUCT_START_DATE = %PRODUCT_START_DATE%
echo   END_DATE           = %END_DATE%
echo   ANN_START_DATE     = %ANN_START_DATE%
echo   INDUSTRY_SRC       = %INDUSTRY_SRC%
echo ============================================================
echo.

if "%SKIP_PRODUCTS%"=="1" (
  echo [SKIP] Products / main business sync
) else (
  echo.
  echo ------------------------------------------------------------
  echo [RUN] Sync products / main business composition
  echo ------------------------------------------------------------
  call trade-view company-graph-sync-products --symbols %SYMBOL% --start-date %PRODUCT_START_DATE% --end-date %END_DATE%
  if errorlevel 1 goto :fail
)

if "%SKIP_INDUSTRIES%"=="1" (
  echo [SKIP] Industry sync
) else (
  echo.
  echo ------------------------------------------------------------
  echo [RUN] Sync industry classification and membership
  echo ------------------------------------------------------------
  call trade-view company-graph-sync-industries --src %INDUSTRY_SRC% --symbols %SYMBOL%
  if errorlevel 1 goto :fail
)

if "%SKIP_THEMES_THS%"=="1" (
  echo [SKIP] THS theme sync
) else (
  echo.
  echo ------------------------------------------------------------
  echo [RUN] Sync THS themes
  echo ------------------------------------------------------------
  call trade-view company-graph-sync-themes --provider ths --symbols %SYMBOL%
  if errorlevel 1 goto :fail
)

if "%SKIP_THEMES_DC%"=="1" (
  echo [SKIP] Eastmoney/DC themes sync
) else (
  echo.
  echo ------------------------------------------------------------
  echo [RUN] Sync Eastmoney/DC themes
  echo ------------------------------------------------------------
  call trade-view company-graph-sync-themes --provider dc --symbols %SYMBOL%
  if errorlevel 1 goto :fail
)

if "%SKIP_ANNS%"=="1" (
  echo [SKIP] Announcement index sync
) else (
  echo.
  echo ------------------------------------------------------------
  echo [RUN] Sync announcement index
  echo ------------------------------------------------------------
  call trade-view company-graph-sync-anns --provider cninfo --symbols %SYMBOL% --start-date %ANN_START_DATE% --end-date %END_DATE%
  if errorlevel 1 goto :fail
)

echo.
echo ============================================================
echo [SUCCESS] company-graph sync finished for %SYMBOL%
echo ============================================================
exit /b 0

:usage
echo.
echo Usage:
echo   %~nx0 SYMBOL [PRODUCT_START_DATE] [END_DATE] [ANN_START_DATE] [INDUSTRY_SRC]
echo.
echo Example:
echo   %~nx0 300475
echo   %~nx0 300475 20220101 20260426 20240101 SW2021
echo.
echo Optional environment variables:
echo   set SKIP_PRODUCTS=1
echo   set SKIP_INDUSTRIES=1
echo   set SKIP_THEMES_THS=1
echo   set SKIP_THEMES_DC=1
echo   set SKIP_ANNS=1
echo.
exit /b 2

:fail
echo.
echo ============================================================
echo [FAILED] company-graph sync failed for %SYMBOL%
echo ============================================================
exit /b 1
