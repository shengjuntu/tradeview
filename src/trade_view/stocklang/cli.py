from __future__ import annotations

import json
from pathlib import Path
import typer

from trade_view.stocklang.services import StockLanguageEngine

app = typer.Typer(add_completion=False, no_args_is_help=True)


def _parse_symbols(symbols: str | None) -> list[str] | None:
    if not symbols:
        return None
    return [s.strip().zfill(6) for s in symbols.split(",") if s.strip()]


@app.command("init")
def init_cmd(data_dir: str):
    engine = StockLanguageEngine(data_dir)
    engine.paths.ensure()
    typer.echo(f"initialized: {engine.paths.data_dir}")


@app.command("build-features")
def build_features(
    data_dir: str,
    symbols: str | None = None,
    min_history: int = 80,
    workers: int = typer.Option(0, help="并行 worker 数；0 表示自动。"),
    no_progress: bool = typer.Option(False, help="关闭进度条。"),
):
    engine = StockLanguageEngine(data_dir)
    df = engine.build_feature_snapshot(
        symbols=_parse_symbols(symbols),
        min_history=min_history,
        workers=workers,
        show_progress=not no_progress,
    )
    typer.echo(f"built feature snapshot: {len(df)} rows -> {engine.paths.duckdb_path}")


@app.command("build-segments")
def build_segments(
    data_dir: str,
    symbols: str | None = None,
    min_history: int = 80,
    workers: int = typer.Option(0, help="并行 worker 数；0 表示自动。"),
    no_progress: bool = typer.Option(False, help="关闭进度条。"),
):
    engine = StockLanguageEngine(data_dir)
    df = engine.build_segments(
        symbols=_parse_symbols(symbols),
        min_history=min_history,
        workers=workers,
        show_progress=not no_progress,
    )
    typer.echo(f"built segments: {len(df)} rows -> {engine.paths.duckdb_path}")


@app.command("build-signals")
def build_signals(data_dir: str, symbols: str | None = None, as_of_date: str | None = None):
    engine = StockLanguageEngine(data_dir)
    df = engine.build_strategy_signals(symbols=_parse_symbols(symbols), as_of_date=as_of_date)
    typer.echo(f"built strategy signals: {len(df)} rows -> {engine.paths.duckdb_path}")


@app.command("build-profiles")
def build_profiles(data_dir: str, symbols: str | None = None, as_of_date: str | None = None):
    engine = StockLanguageEngine(data_dir)
    df = engine.build_language_profiles(symbols=_parse_symbols(symbols), as_of_date=as_of_date)
    typer.echo(f"built language profiles: {len(df)} rows -> {engine.paths.duckdb_path}")


@app.command("export-schema")
def export_schema(data_dir: str):
    engine = StockLanguageEngine(data_dir)
    engine.export_schema()
    typer.echo(f"exported schema -> {engine.paths.schema_dir}")


@app.command("query")
def query(data_dir: str, text: str, as_of_date: str | None = None, limit: int = 30, as_json: bool = False):
    engine = StockLanguageEngine(data_dir)
    df = engine.search_stocks_by_language(text, as_of_date=as_of_date, limit=limit)
    if as_json:
        typer.echo(df.to_json(orient="records", force_ascii=False, date_format="iso", indent=2))
    else:
        if df.empty:
            typer.echo("no result")
        else:
            view = df.copy()
            view["matched_reasons"] = view["matched_reasons"].apply(lambda x: "；".join(x))
            typer.echo(view.to_string(index=False, max_colwidth=80))


@app.command("stock")
def stock(data_dir: str, symbol: str, as_of_date: str | None = None):
    engine = StockLanguageEngine(data_dir)
    profile = engine.get_stock_profile(symbol, as_of_date=as_of_date)
    typer.echo(json.dumps(profile, ensure_ascii=False, indent=2, default=str))


@app.command("explain-stock")
def explain_stock_cmd(data_dir: str, symbol: str, question: str, as_of_date: str | None = None):
    engine = StockLanguageEngine(data_dir)
    result = engine.explain_stock(symbol, question, as_of_date=as_of_date)
    typer.echo(json.dumps(result, ensure_ascii=False, indent=2, default=str))


@app.command("eval-strategy")
def eval_strategy(data_dir: str, symbol: str, strategy_name: str, as_of_date: str | None = None):
    engine = StockLanguageEngine(data_dir)
    result = engine.evaluate_strategy(symbol, strategy_name, as_of_date=as_of_date)
    typer.echo(json.dumps(result, ensure_ascii=False, indent=2, default=str))


@app.command("screen-strategy")
def screen_strategy(data_dir: str, strategy_name: str, as_of_date: str | None = None, limit: int = 30):
    engine = StockLanguageEngine(data_dir)
    df = engine.screen_by_strategy(strategy_name, as_of_date=as_of_date, limit=limit)
    typer.echo(df.to_json(orient="records", force_ascii=False, date_format="iso", indent=2))


@app.command("readonly-sql")
def readonly_sql(data_dir: str, sql: str):
    engine = StockLanguageEngine(data_dir)
    df = engine.run_sql_readonly(sql)
    typer.echo(df.to_json(orient="records", force_ascii=False, date_format="iso", indent=2))


@app.command("ask")
def ask_alias(data_dir: str, symbol: str, question: str, as_of_date: str | None = None):
    """Deprecated alias; prefer explain-stock."""
    import typer
    typer.echo("[deprecated] use: stocklang explain-stock ...")
    engine = StockLanguageEngine(data_dir)
    result = engine.explain_stock(symbol, question, as_of_date=as_of_date)
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
