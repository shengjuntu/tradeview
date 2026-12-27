from __future__ import annotations

import argparse


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description='TradeView server process')
    parser.add_argument('--config', default=None, help='Path to server settings.yaml')
    sub = parser.add_subparsers(dest='command', required=True)

    p_run = sub.add_parser('run', help='Run TradeView REST server; this process owns DuckDB/Parquet writes')
    p_run.add_argument('--config', dest='command_config', default=None, help='Path to server settings.yaml')
    p_run.add_argument('--host', default=None)
    p_run.add_argument('--port', type=int, default=None)
    p_run.add_argument('--reload', action='store_true')

    p_doctor = sub.add_parser('doctor', help='Print server runtime configuration summary')
    p_doctor.add_argument('--config', dest='command_config', default=None, help='Path to server settings.yaml')
    p_doctor.add_argument('--json', action='store_true')

    p_init = sub.add_parser('init-runtime', help='Create runtime directories from server config')
    p_init.add_argument('--config', dest='command_config', default=None, help='Path to server settings.yaml')
    return parser


def _load_server_cfg(config_path: str | None):
    from trade_view.common.config import load_config
    from trade_view.common.paths import ensure_runtime_dirs
    from trade_view.common.logging_utils import configure_logging

    cfg = load_config(config_path)
    ensure_runtime_dirs(cfg)
    configure_logging(cfg.outputs_dir / 'logs', level=cfg.raw.get('logging', {}).get('level', 'INFO'))
    return cfg


def _config_arg(args) -> str | None:
    return getattr(args, 'command_config', None) or getattr(args, 'config', None)


def run_server(args) -> None:
    import uvicorn
    from trade_view.server.app import create_app

    cfg = _load_server_cfg(_config_arg(args))
    host = args.host or cfg.raw.get('server', {}).get('host', '127.0.0.1')
    port = int(args.port or cfg.raw.get('server', {}).get('port', 8718))
    if args.reload:
        raise SystemExit('--reload is not supported by this single-owner data server; restart the process after code changes')
    app = create_app(_config_arg(args))
    print(f'TradeView console: http://{host}:{port}/console')
    print(f'API documentation: http://{host}:{port}/docs')
    uvicorn.run(app, host=host, port=port)


def run_doctor(args) -> None:
    import json
    import os
    from trade_view import __version__
    cfg = _load_server_cfg(_config_arg(args))
    summary = {
        'version': __version__,
        'data_dir': str(cfg.data_dir),
        'outputs_dir': str(cfg.outputs_dir),
        'observe_db_path': str(cfg.observe_db_path),
        'server': cfg.raw.get('server', {}),
        'tushare_configured': bool(os.environ.get((cfg.raw.get('collection') or {}).get('token_env', 'TUSHARE_TOKEN'))),
    }
    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        for k, v in summary.items():
            print(f'{k}: {v}')


def run_init_runtime(args) -> None:
    cfg = _load_server_cfg(_config_arg(args))
    print(f'Runtime dirs ready: data_dir={cfg.data_dir}, outputs_dir={cfg.outputs_dir}')


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    if args.command == 'run':
        run_server(args)
    elif args.command == 'doctor':
        run_doctor(args)
    elif args.command == 'init-runtime':
        run_init_runtime(args)
    else:
        parser.error(f'Unknown command: {args.command}')


if __name__ == '__main__':
    main()
