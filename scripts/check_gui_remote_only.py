from __future__ import annotations

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GUI_ROOT = ROOT / "src" / "trade_view_gui"

BANNED_IMPORT_PREFIXES = (
    "trade_view.server",
    "trade_view.shortline.limit_up.db",
    "trade_view.shortline.limit_up.services",
    "trade_view.shortline.limit_up.daban",
    "trade_view.fundamentals",
    "trade_view.company_graph",
    "trade_view.knowledge",
    "trade_view.observe.db",
    "duckdb",
    "tushare",
    "akshare",
    "baostock",
)


def _iter_imports(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    imports: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                imports.append(node.module)
    return imports


def main() -> int:
    if not GUI_ROOT.exists():
        print("OK: standalone shortline GUI is not bundled in the server package.")
        return 0
    violations: list[tuple[Path, str]] = []
    for py in sorted(GUI_ROOT.rglob("*.py")):
        for imp in _iter_imports(py):
            if any(imp == banned or imp.startswith(banned + ".") for banned in BANNED_IMPORT_PREFIXES):
                violations.append((py.relative_to(ROOT), imp))
    if violations:
        print("GUI remote-only check failed:")
        for path, imp in violations:
            print(f"  {path}: banned import {imp}")
        return 1
    print("OK: trade_view_gui imports only GUI/client-safe modules.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
