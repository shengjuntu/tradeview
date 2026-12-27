"""Acquire an official remote or local reference as an immutable raw snapshot."""

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import sleep

import httpx

from . import database

URLS = {
    "HS": "https://comtradeapi.un.org/files/v1/app/reference/HS.json",
    "H6": "https://comtradeapi.un.org/files/v1/app/reference/H6.json",
}
MAX_REFERENCE_BYTES = 32 * 1024 * 1024
RETRYABLE_STATUS = {408, 429, 500, 502, 503, 504}
CHUNK_SIZE = 128 * 1024


def normalize_version(version):
    version = version.strip().upper()
    if version not in URLS:
        raise ValueError(f"Unsupported version: {version}. Supported: {', '.join(URLS)}")
    return version


def _save_snapshot(version, chunks, source):
    raw_dir = database.data_dir() / "raw" / version
    raw_dir.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    size = 0
    temporary = None
    try:
        with NamedTemporaryFile(dir=raw_dir, delete=False) as output:
            temporary = Path(output.name)
            for chunk in chunks:
                size += len(chunk)
                if size > MAX_REFERENCE_BYTES:
                    raise ValueError("Reference file exceeds the 32 MiB limit")
                output.write(chunk)
                digest.update(chunk)
        if not size:
            raise ValueError("Reference file is empty")

        checksum = digest.hexdigest()
        path = raw_dir / f"{checksum}.json"
        # Keep the downloaded bytes even when validation fails, indexed by hash.
        temporary.replace(path)
        try:
            with path.open("rb") as incoming:
                payload = json.load(incoming)
        except (ValueError, UnicodeError, RecursionError) as exc:
            raise ValueError(f"Invalid reference JSON ({path}): {exc}") from exc
        return path, payload, source, checksum, datetime.now(timezone.utc).isoformat()
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def read_local(path, version="H6", *, source=None):
    path = Path(path)
    version = normalize_version(version)
    with path.open("rb") as incoming:
        chunks = iter(lambda: incoming.read(CHUNK_SIZE), b"")
        return _save_snapshot(version, chunks, source or path.resolve().as_uri())


def fetch(version="H6"):
    version = normalize_version(version)
    url = URLS[version]
    with httpx.Client(timeout=httpx.Timeout(45, connect=10), follow_redirects=True) as client:
        for attempt in range(3):
            retry_after = ""
            try:
                with client.stream("GET", url) as response:
                    retry_after = response.headers.get("retry-after", "")
                    response.raise_for_status()
                    return _save_snapshot(version, response.iter_bytes(CHUNK_SIZE), url)
            except (httpx.TransportError, httpx.HTTPStatusError) as exc:
                if attempt == 2 or (isinstance(exc, httpx.HTTPStatusError)
                                    and exc.response.status_code not in RETRYABLE_STATUS):
                    raise
                delay = 1 + attempt
                if len(retry_after) < 5 and retry_after.isascii() and retry_after.isdigit():
                    delay = min(int(retry_after), 8)
                sleep(delay)
