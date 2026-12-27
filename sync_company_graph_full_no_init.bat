@echo off
setlocal EnableExtensions EnableDelayedExpansion
chcp 65001 >nul

REM ============================================================
REM sync_company_graph_full_no_init.bat
REM Full company-graph sync WITHOUT database initialization.
REM
REM Default symbol source:
REM   stock_data\stock_list_tushare.parquet
REM
REM Usage:
REM   sync_company_graph_full_no_init.bat [SYMBOLS_FILE] [PRODUCT_START_DATE] [END_DATE] [ANN_START_DATE] [INDUSTRY_SRC]
REM
REM Examples:
REM   sync_company_graph_full_no_init.bat
REM   sync_company_graph_full_no_init.bat my_symbols.txt
REM   sync_company_graph_full_no_init.bat my_symbols.txt 20220101 20260426 20240101 SW2021
REM
REM Optional environment variables:
REM   SKIP_COMPANY_BASICS=1
REM   SKIP_PRODUCTS=1
REM   SKIP_INDUSTRIES=1
REM   SKIP_THEMES_THS=1
REM   SKIP_THEMES_DC=1
REM   SKIP_ANNS=1
REM   ANNS_DOWNLOAD_PDF=1   Download PDF files during announcement sync
REM   ANNS_OVERWRITE_PDF=1  Re-download existing PDF files
REM   LIMIT_SYMBOLS=100             Export only first N symbols from stock_list_tushare.parquet
REM   STOCK_LIST_PARQUET=...        Override stock list parquet path
REM   ANNS_PROVIDER=cninfo|tushare  Default: cninfo
REM ============================================================

set "SYMBOLS_FILE=%~1"
set "PRODUCT_START_DATE=%~2"
set "END_DATE=%~3"
set "ANN_START_DATE=%~4"
set "INDUSTRY_SRC=%~5"

if "%PRODUCT_START_DATE%"=="" set "PRODUCT_START_DATE=20220101"
if "%ANN_START_DATE%"=="" set "ANN_START_DATE=20240101"
if "%INDUSTRY_SRC%"=="" set "INDUSTRY_SRC=SW2021"
if "%ANNS_PROVIDER%"=="" set "ANNS_PROVIDER=cninfo"
if "%STOCK_LIST_PARQUET%"=="" set "STOCK_LIST_PARQUET=stock_data\stock_list_tushare.parquet"

if "%END_DATE%"=="" (
  for /f %%i in ('powershell -NoProfile -Command "Get-Date -Format yyyyMMdd"') do set "END_DATE=%%i"
)

if "%SYMBOLS_FILE%"=="" (
  set "SYMBOLS_FILE=stock_data\runtime\company_graph_symbols_from_tushare.txt"
  echo.
  echo ------------------------------------------------------------
  echo [RUN] Export symbols from %STOCK_LIST_PARQUET%
  echo ------------------------------------------------------------
  if "%LIMIT_SYMBOLS%"=="" (
    call python scripts\export_tushare_symbols.py --stock-list "%STOCK_LIST_PARQUET%" --output "!SYMBOLS_FILE!"
  ) else (
    call python scripts\export_tushare_symbols.py --stock-list "%STOCK_LIST_PARQUET%" --output "!SYMBOLS_FILE!" --limit %LIMIT_SYMBOLS%
  )
  if errorlevel 1 goto :fail
)

if not exist "%SYMBOLS_FILE%" (
  echo [ERROR] Symbols file not found: %SYMBOLS_FILE%
  goto :fail
)

echo.
set "ANNS_PDF_ARGS="
if "%ANNS_DOWNLOAD_PDF%"=="1" set "ANNS_PDF_ARGS=!ANNS_PDF_ARGS! --download-pdf"
if "%ANNS_OVERWRITE_PDF%"=="1" set "ANNS_PDF_ARGS=!ANNS_PDF_ARGS! --overwrite-pdf"

echo ============================================================
echo [company-graph full sync, no init]
echo   SYMBOLS_FILE       = %SYMBOLS_FILE%
echo   PRODUCT_START_DATE = %PRODUCT_START_DATE%
echo   END_DATE           = %END_DATE%
echo   ANN_START_DATE     = %ANN_START_DATE%
echo   INDUSTRY_SRC       = %INDUSTRY_SRC%
echo   ANNS_PROVIDER      = %ANNS_PROVIDER%
echo ============================================================
echo.

if "%SKIP_COMPANY_BASICS%"=="1" (
  echo [SKIP] Company basics full sync
) else (
  echo.
  echo ------------------------------------------------------------
  echo [RUN] Sync company basics: stock_basic + stock_company
  echo ------------------------------------------------------------
  call trade-view company-graph-sync-company-basics
  if errorlevel 1 goto :fail
)

if "%SKIP_INDUSTRIES%"=="1" (
  echo [SKIP] Full industry sync
) else (
  echo.
  echo ------------------------------------------------------------
  echo [RUN] Full industry classification and membership sync
  echo ------------------------------------------------------------
  call trade-view company-graph-sync-industries --src %INDUSTRY_SRC%
  if errorlevel 1 goto :fail
)

if "%SKIP_THEMES_THS%"=="1" (
  echo [SKIP] Full THS theme sync
) else (
  echo.
  echo ------------------------------------------------------------
  echo [RUN] Full THS theme sync
  echo ------------------------------------------------------------
  call trade-view company-graph-sync-themes --provider ths
  if errorlevel 1 goto :fail
)

if "%SKIP_THEMES_DC%"=="1" (
  echo [SKIP] Full Eastmoney/DC theme sync
) else (
  echo.
  echo ------------------------------------------------------------
  echo [RUN] Full Eastmoney/DC theme sync
  echo ------------------------------------------------------------
  call trade-view company-graph-sync-themes --provider dc
  if errorlevel 1 goto :fail
)

if "%SKIP_PRODUCTS%"=="1" (
  echo [SKIP] Products / main business sync
) else (
  echo.
  echo ------------------------------------------------------------
  echo [RUN] Per-symbol products / main business sync
  echo ------------------------------------------------------------
  set /a PRODUCT_OK=0
  set /a PRODUCT_FAIL=0
  set /a PRODUCT_TOTAL=0
  for /f "usebackq tokens=1 delims=,	 " %%S in ("%SYMBOLS_FILE%") do (
    set "SYM=%%S"
    if not "!SYM!"=="" if not "!SYM:~0,1!"=="#" (
      set /a PRODUCT_TOTAL+=1
      echo.
      echo [PRODUCT] !PRODUCT_TOTAL! symbol=!SYM!
      call trade-view company-graph-sync-products --symbols !SYM! --start-date %PRODUCT_START_DATE% --end-date %END_DATE%
      if errorlevel 1 (
        set /a PRODUCT_FAIL+=1
        echo [WARN] product sync failed for !SYM!
      ) else (
        set /a PRODUCT_OK+=1
      )
    )
  )
  echo.
  echo [PRODUCT SUMMARY] total=!PRODUCT_TOTAL! ok=!PRODUCT_OK! failed=!PRODUCT_FAIL!
)

if "%SKIP_ANNS%"=="1" (
  echo [SKIP] Announcement index sync
) else (
  echo.
  echo ------------------------------------------------------------
  echo [RUN] Per-symbol announcement index sync
  echo ------------------------------------------------------------
  set /a ANNS_OK=0
  set /a ANNS_FAIL=0
  set /a ANNS_TOTAL=0
  for /f "usebackq tokens=1 delims=,	 " %%S in ("%SYMBOLS_FILE%") do (
    set "SYM=%%S"
    if not "!SYM!"=="" if not "!SYM:~0,1!"=="#" (
      set /a ANNS_TOTAL+=1
      echo.
      echo [ANNS] !ANNS_TOTAL! symbol=!SYM!
      call trade-view company-graph-sync-anns --provider %ANNS_PROVIDER% --symbols !SYM! --start-date %ANN_START_DATE% --end-date %END_DATE%
      if errorlevel 1 (
        set /a ANNS_FAIL+=1
        echo [WARN] announcement sync failed for !SYM!
      ) else (
        set /a ANNS_OK+=1
      )
    )
  )
  echo.
  echo [ANNS SUMMARY] total=!ANNS_TOTAL! ok=!ANNS_OK! failed=!ANNS_FAIL!
)

echo.
echo ============================================================
echo [SUCCESS] company-graph full sync finished
echo ============================================================
exit /b 0

:fail
echo.
echo ============================================================
echo [FAILED] company-graph full sync failed
echo ============================================================
exit /b 1
