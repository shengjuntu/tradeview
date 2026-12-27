"""Command-line entry point for HS Catalog Builder."""

import argparse
import json
import sqlite3
import sys
from pathlib import Path

import httpx
import uvicorn

from . import __version__
from .classification import ClassificationUnavailable, classify
from .database import init_db, stats
from .llm import LLMError
from .service import build, search_codes


def page_size(value):
    number = int(value)
    if not 1 <= number <= 500:
        raise argparse.ArgumentTypeError("limit must be between 1 and 500")
    return number


def nonnegative(value):
    number = int(value)
    if number < 0:
        raise argparse.ArgumentTypeError("offset must be nonnegative")
    return number


def product_answer(text):
    key, separator, value = text.partition("=")
    if not separator or not key.strip() or not value.strip():
        raise argparse.ArgumentTypeError("use --answer field=value")
    return key.strip(), value.strip()


def main(argv=None):
    parser = argparse.ArgumentParser(prog="trade-view-hs", description="HS Catalog Builder")
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", required=True)

    collect = commands.add_parser("fetch", help="Download or import a reference catalog")
    collect.add_argument("--version", default="H6")
    collect.add_argument("--file", type=Path, help="Import a local JSON reference")

    search = commands.add_parser("search", help="Search code or description")
    search.add_argument("query")
    search.add_argument("--version", default="H6")
    search.add_argument("--limit", type=page_size, default=100)
    search.add_argument("--offset", type=nonnegative, default=0)

    product = commands.add_parser("classify", help="Find HS 2022 candidates for a product description")
    product.add_argument("description")
    product.add_argument("--answer", action="append", type=product_answer, default=[])

    commands.add_parser("info", help="Show local database info")
    web = commands.add_parser("web", help="Run web UI")
    web.add_argument("--host", default="127.0.0.1")
    web.add_argument("--port", type=int, default=8000)
    web.add_argument("--reload", action="store_true", help="Reload on code changes during development")

    args = parser.parse_args(argv)
    try:
        if args.command == "web":
            uvicorn.run("trade_view.hs_catalog.web:app", host=args.host, port=args.port, reload=args.reload)
        elif args.command == "fetch":
            print(build(args.version, file=args.file))
        else:
            init_db()
            if args.command == "classify":
                result = classify(args.description, dict(args.answer))
                print(json.dumps(result, ensure_ascii=False, indent=2))
            elif args.command == "search":
                rows, total = search_codes(args.query, args.version, args.limit, args.offset)
                for row in rows:
                    print(f"{row['code']}\t{row['description']}")
                if args.offset or total > len(rows):
                    print(f"返回 {len(rows)} 条，起始偏移 {args.offset}，共命中 {total} 条。")
            else:
                versions, counts = stats()
                print([dict(row) for row in versions])
                print(counts)
    except (ValueError, OSError, sqlite3.Error, httpx.HTTPError,
            ClassificationUnavailable, LLMError) as exc:
        print(f"hs: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
