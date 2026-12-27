"""Acquisition-accountability UI contract checks, independent of an actual browser.

The Node fixture executes shipped JavaScript with an isolated DOM and API data;
this validates interaction and evidence rendering, not pixel appearance.
"""
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "src/trade_view/server/web"


class IdParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = []

    def handle_starttag(self, tag, attrs):
        value = dict(attrs).get("id")
        if value:
            self.ids.append(value)


def test_acquisition_controls_have_unambiguous_dom_targets():
    parser = IdParser()
    parser.feed((WEB / "index.html").read_text(encoding="utf-8"))
    duplicates = [value for value, count in Counter(parser.ids).items() if count > 1]
    assert duplicates == [], f"Duplicate DOM IDs break scoped request and status handlers: {duplicates}"
    required = {"page-ledger", "coverage-form", "coverage-dataset", "coverage-start", "coverage-end",
                "coverage-summary", "coverage-table", "coverage-warning", "sync-plan",
                "legacy-scan", "legacy-adopt", "legacy-policy", "legacy-inventory-table",
                "legacy-show-failures", "legacy-file-panel", "legacy-file-table", "legacy-file-next",
                "specialized-history-form", "specialized-history-table", "specialized-history-next",
                "legacy-module-details", "legacy-module-table", "legacy-database-list", "legacy-database-errors"}
    assert required <= set(parser.ids)


def test_acquisition_dom_interactions_and_evidence():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is optional for the server; install it to run the JavaScript DOM contract fixture")
    result = subprocess.run(
        [node, str(ROOT / "tests/console_v51_harness.js")],
        cwd=ROOT, capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert '"ok":true' in result.stdout
