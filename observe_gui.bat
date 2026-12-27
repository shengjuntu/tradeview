@echo off
set PYTHONPATH=%~dp0src
python -m trade_view.app.cli observe-gui --config config/settings.yaml
