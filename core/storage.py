"""Private JSON files shared by the account, credential and history stores."""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Callable
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any, TypeVar

from astrbot.api import logger

_T = TypeVar("_T")


class StorageError(OSError):
    """An existing store could not be safely loaded for an update."""


def read_json(path: Path, *, field: str = "", strict: bool = True) -> dict[str, Any] | None:
    """Only a missing file is safe to initialize. Tolerant reads are for display only."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or (field and not isinstance(data.get(field), dict)):
            raise ValueError("unexpected file structure")
        return data
    except FileNotFoundError:
        return None
    except (OSError, ValueError, RecursionError) as exc:
        logger.warning("读取 %s 失败 (%s)", path.name, type(exc).__name__)
        if strict:
            raise StorageError(path.name) from exc
        return None


def write_json_private(path: Path, data: dict[str, Any], *, pretty: bool = False) -> None:
    """Write a unique 0600 temporary file next to its destination, then atomically replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(
        data, ensure_ascii=False, indent=2 if pretty else None,
        sort_keys=pretty, separators=None if pretty else (",", ":"),
    )
    write_private(path, payload.encode("utf-8"))


def write_private(path: Path, payload: bytes) -> None:
    temporary = None
    try:
        with NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False) as tmp:
            temporary = Path(tmp.name)
            tmp.write(payload)
        os.replace(temporary, path)
        temporary = None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


async def run_write(action: Callable[..., _T], *args: Any) -> _T:
    """Keep the caller's lock until an in-flight worker has finished, even on cancellation."""
    worker = asyncio.create_task(asyncio.to_thread(action, *args))
    cancelled = None
    while not worker.done():
        try:
            await asyncio.shield(worker)
        except asyncio.CancelledError as exc:
            # QR replacement and plugin shutdown can cancel the same task in succession.
            cancelled = exc
    result = worker.result()
    if cancelled is not None:
        raise cancelled
    return result


def remove_file(path: Path) -> bool:
    try:
        path.unlink()
    except FileNotFoundError:
        return False
    return True
