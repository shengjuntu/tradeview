from __future__ import annotations

from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / 'src' / 'trade_view' / 'app' / 'cli.py'
text = CLI.read_text(encoding='utf-8')

forbidden_patterns = [
    r'^\s*from\s+trade_view\.server\b',
    r'^\s*import\s+trade_view\.server\b',
    r'^\s*from\s+trade_view\.(stocklang|fundamentals|knowledge|company_graph|shortline|research)\..*\.services\s+import\b',
    r'^\s*from\s+trade_view\.(stocklang|fundamentals|knowledge|company_graph|shortline|research)\s+import\b',
    r'^\s*import\s+duckdb\b',
    r'\bStockLanguageEngine\b',
    r'\bFundamentalsEngine\b',
    r'\bKnowledgeEngine\b',
    r'\bCompanyGraphEngine\b',
    r'\bLimitUpEngine\b',
    r'\bMultibaggerEngine\b',
]

violations: list[tuple[int, str, str]] = []
for i, line in enumerate(text.splitlines(), 1):
    for pat in forbidden_patterns:
        if re.search(pat, line):
            violations.append((i, pat, line.rstrip()))

if violations:
    print('CLI remote-only check FAILED:')
    for line_no, pat, line in violations:
        print(f'  L{line_no}: {line}')
    sys.exit(1)

print('CLI remote-only check passed.')
