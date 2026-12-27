#!/usr/bin/env sh
set -eu
cd "$(dirname "$0")"
exec python -m trade_view.server.cli run --config config/settings.yaml
