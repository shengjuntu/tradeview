"""Load and cache official UN Comtrade commodity reference tables."""

from http.client import HTTPException
import json
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from threading import Lock
from time import monotonic
from urllib.request import urlopen


VALID_VERSIONS = {
    "H0": "HS 1992",
    "H1": "HS 1996",
    "H2": "HS 2002",
    "H3": "HS 2007",
    "H4": "HS 2012",
    "H5": "HS 2017",
    "H6": "HS 2022",
}
REFERENCE_BASE = "https://comtradeapi.un.org/files/v1/app/reference"
_MAX_BYTES = 8 * 1024 * 1024
_MAX_DOWNLOAD_SECONDS = 30
_LOCKS = {edition: Lock() for edition in VALID_VERSIONS}
_CODE = re.compile(r"[A-Z0-9]{1,20}")


class ReferenceUnavailable(RuntimeError):
    """The official reference is unavailable or does not identify its expected edition."""


def _parse_reference(raw: bytes, edition: str) -> tuple[tuple[str, str], ...]:
    if len(raw) > _MAX_BYTES:
        raise ReferenceUnavailable("HS 参考目录文件超出大小限制。")
    try:
        payload = json.loads(raw)
    except (ValueError, RecursionError) as exc:
        raise ReferenceUnavailable("HS 参考目录不是有效的 JSON 文件。") from exc
    if (
        not isinstance(payload, dict)
        or payload.get("classCode") != edition
        or payload.get("more")
        or not isinstance(payload.get("results"), list)
    ):
        raise ReferenceUnavailable("HS 参考目录版本不匹配或内容不完整。")

    rows = {}
    for item in payload["results"]:
        if not isinstance(item, dict):
            continue
        code = item.get("id")
        description = item.get("text")
        if not isinstance(code, str) or not _CODE.fullmatch(code) or not isinstance(description, str):
            continue
        description = description.removeprefix(f"{code} - ").strip()
        if description:
            rows.setdefault(code, description)
    if not rows:
        raise ReferenceUnavailable("HS 参考目录文件没有可用的商品记录。")
    return tuple(rows.items())


def _cached_reference(path: Path, edition: str) -> tuple[tuple[str, str], ...] | None:
    try:
        with path.open("rb") as source:
            raw = source.read(_MAX_BYTES + 1)
        return _parse_reference(raw, edition)
    except (OSError, ReferenceUnavailable):
        return None


def _download_reference(edition: str) -> bytes:
    url = f"{REFERENCE_BASE}/{edition}.json"
    deadline = monotonic() + _MAX_DOWNLOAD_SECONDS
    try:
        with urlopen(url, timeout=15) as response:
            raw = bytearray()
            for chunk in iter(lambda: response.read1(64 * 1024), b""):
                if monotonic() > deadline:
                    raise ReferenceUnavailable("下载 UN Comtrade HS 参考目录超时。")
                if len(raw) + len(chunk) > _MAX_BYTES:
                    raise ReferenceUnavailable("HS 参考目录文件超出大小限制。")
                raw.extend(chunk)
    except (OSError, HTTPException) as exc:
        raise ReferenceUnavailable("无法连接 UN Comtrade HS 参考目录。") from exc
    return bytes(raw)


def _write_cache(path: Path, raw: bytes) -> None:
    temporary = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=path.parent, suffix=".download", delete=False) as target:
            temporary = Path(target.name)
            target.write(raw)
        temporary.replace(path)
    except OSError as exc:
        raise ReferenceUnavailable("无法写入本地 HS 参考目录缓存。") from exc
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def load_reference(classification_code: str, cache_dir: Path) -> tuple[tuple[str, str], ...]:
    """Read a local edition, or download it once through the public reference endpoint."""
    edition = classification_code.strip().upper()
    if edition not in VALID_VERSIONS:
        raise ReferenceUnavailable("可查询的 HS 参考目录版本为 H0 至 H6。")
    path = cache_dir / f"{edition}.json"
    with _LOCKS[edition]:
        cached = _cached_reference(path, edition)
        if cached is not None:
            return cached
        raw = _download_reference(edition)
        rows = _parse_reference(raw, edition)
        _write_cache(path, raw)
        return rows
