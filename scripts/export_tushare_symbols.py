from __future__ import annotations

import argparse
from pathlib import Path

import pandas as pd


def normalize_symbol(value) -> str:
    text = str(value or '').strip().split('.')[0]
    digits = ''.join(ch for ch in text if ch.isdigit())
    return digits[-6:].zfill(6) if digits else ''


def main() -> int:
    parser = argparse.ArgumentParser(description='Export symbols from stock_list_tushare.parquet to a txt file.')
    parser.add_argument('--stock-list', default='stock_data/stock_list_tushare.parquet')
    parser.add_argument('--output', default='stock_data/runtime/company_graph_symbols_from_tushare.txt')
    parser.add_argument('--limit', type=int, default=0)
    args = parser.parse_args()

    src = Path(args.stock_list)
    if not src.exists():
        raise FileNotFoundError(f'stock list parquet not found: {src}')
    df = pd.read_parquet(src)
    if 'symbol' in df.columns:
        symbols = [normalize_symbol(x) for x in df['symbol'].tolist()]
    elif 'ts_code' in df.columns:
        symbols = [normalize_symbol(x) for x in df['ts_code'].tolist()]
    else:
        raise ValueError(f'cannot find symbol or ts_code column in {src}; columns={list(df.columns)}')
    symbols = sorted({s for s in symbols if s})
    if args.limit and args.limit > 0:
        symbols = symbols[: args.limit]
    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text('\n'.join(symbols) + ('\n' if symbols else ''), encoding='utf-8')
    print(f'exported {len(symbols)} symbols to {out}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
