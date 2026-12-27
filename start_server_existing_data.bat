@echo off
cd /d "%~dp0"
python -m trade_view.server.cli run --config config/settings.existing-windows.yaml
