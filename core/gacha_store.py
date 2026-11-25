"""Per-account persistence for gacha records (with summon-history sync state) and account snapshots."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import time
from pathlib import Path
from typing import Any

from astrbot.api import logger

from .gacha import carries_positions, loose_identity, record_dedup_key, record_digest

PLUGIN_DIR_NAME = "astrbot_plugin_chaldea"

_RICHER_FIELDS: tuple[str, ...] = ("banner_id", "is_new", "row")


def default_root() -> Path:
    from astrbot.core.utils.astrbot_path import get_astrbot_plugin_data_path

    return Path(get_astrbot_plugin_data_path()) / PLUGIN_DIR_NAME


def account_file_stem(owner: str, account_key: str) -> str:
    """Opaque per-user filename stem so one account file never collides across users."""
    return hashlib.sha1(f"{owner}|{account_key}".encode("utf-8")).hexdigest()[:20]


def write_json_private(path: Path, data: dict[str, Any]) -> None:
    """Atomically write ``data`` as UTF-8 JSON with ``0600`` permissions."""
    _atomic_write_json(path, data)


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(payload)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def _read_json(path: Path) -> dict[str, Any] | None:
    """Load a storage file; ``None`` when absent (normal before the first write) or unreadable."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        logger.warning("读取 %s 失败 (%s)，已回退为空", path.name, exc)
        return None
    return data if isinstance(data, dict) else None


def _normalize_banners(mapping: Any) -> dict[str, int]:
    """``{gacha_id: game-side summon counter}``; anything that is not a non-negative integer is dropped."""
    banners: dict[str, int] = {}
    for key, value in (mapping.items() if isinstance(mapping, dict) else []):
        try:
            banners[str(key)] = max(0, int(value))
        except (TypeError, ValueError):
            continue
    return banners


def _int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _record_sort_key(record: dict[str, Any]) -> tuple[int, int, str]:
    """Oldest first; inside one second the order the cards came out in (``n``).

    Records from before positions were kept all carry ``n = 0`` (except repeated copies of
    one item), so for those the order inside a multi stays arbitrary, as it was when stored.
    """
    try:
        ts = int(record.get("ts") or 0)
    except (TypeError, ValueError):
        ts = 0
    try:
        position = int(record.get("n") or 0)
    except (TypeError, ValueError):
        position = 0
    return (ts, position, record_digest(record))


class GachaStore:
    """Atomic 0600 JSON storage holding one de-duplicated gacha history per account."""

    def __init__(self, root: Path | None = None) -> None:
        self.root: Path | None = Path(root) if root is not None else None
        self._lock = asyncio.Lock()

    def _dir(self) -> Path:
        if self.root is None:
            self.root = default_root()
        return self.root / "gacha"

    def _path(self, owner: str, account_key: str) -> Path:
        return self._dir() / f"{account_file_stem(owner, account_key)}.json"

    @staticmethod
    def _normalize(data: dict[str, Any] | None) -> dict[str, Any]:
        records = [r for r in ((data or {}).get("records") or []) if isinstance(r, dict)]
        for record in records:
            try:
                record["n"] = int(record.get("n") or 0)
            except (TypeError, ValueError):
                record["n"] = 0
        sync = (data or {}).get("sync") or {}
        sync = sync if isinstance(sync, dict) else {}
        return {
            "updated_at": int((data or {}).get("updated_at") or 0),
            "records": sorted(records, key=_record_sort_key),
            "sync": {
                "banners": _normalize_banners(sync.get("banners")),
                "updated_at": _int(sync.get("updated_at")),
                "order": _int(sync.get("order")),
            },
        }

    async def get(self, owner: str, account_key: str) -> dict[str, Any]:
        """Return ``{'updated_at': int, 'records': [...], 'sync': {...}}` with records oldest first."""
        async with self._lock:
            return await asyncio.to_thread(self._normalize, _read_json(self._path(owner, account_key)))

    async def set_sync(
        self, owner: str, account_key: str, banners: dict[str, int], *, order: int = 0
    ) -> None:
        """Store which banner histories were fetched, with the game counter they were fetched for.

        ``order`` is the layout version the stored card positions follow (0 = positions not kept).
        """
        async with self._lock:
            path = self._path(owner, account_key)
            current = self._normalize(_read_json(path))
            current["sync"] = {
                "banners": _normalize_banners(banners),
                "updated_at": int(time.time()),
                "order": max(0, _int(order)),
            }
            await asyncio.to_thread(_atomic_write_json, path, current)

    async def merge(self, owner: str, account_key: str, records: list[dict[str, Any]]) -> tuple[int, int]:
        """Merge records into the account history and return ``(added, total)``.

        A pull is recognised by what was pulled and when, never by its position alone: the
        same multi imported again with real card positions (:func:`carries_positions`) has
        those positions written onto the stored pulls instead of being added a second time.
        """
        async with self._lock:
            path = self._path(owner, account_key)
            current = self._normalize(_read_json(path))
            added = 0
            by_key = {record_dedup_key(r): r for r in current["records"]}
            by_digest: dict[str, list[dict[str, Any]]] = {}
            loose: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
            for existing in current["records"]:
                by_digest.setdefault(record_digest(existing), []).append(existing)
                loose.setdefault(loose_identity(existing), []).append(existing)
            claimed: set[int] = set()
            trusted = carries_positions(records)
            for record in records:
                key = record_dedup_key(record)
                # an exact match is this very pull again (re-import, or a line pasted twice): never added twice
                existing = by_key.get(key)
                if existing is None:
                    # the same pull stored under another position (re-synced or re-ordered history)
                    for candidate in by_digest.get(record_digest(record), ()):
                        if id(candidate) in claimed or record_dedup_key(candidate) == key:
                            continue
                        existing = candidate
                        if id(record) in trusted:
                            # the candidate may share its old key with a twin that was filed first
                            by_key.pop(record_dedup_key(existing), None)
                            existing["n"] = int(record.get("n") or 0)
                            by_key[record_dedup_key(existing)] = existing
                        break
                if existing is None:
                    existing = self._find_loose_match(record, loose, claimed)
                if existing is None:
                    stored = dict(record)
                    by_key[key] = stored
                    by_digest.setdefault(record_digest(stored), []).append(stored)
                    loose.setdefault(loose_identity(stored), []).append(stored)
                    claimed.add(id(stored))
                    added += 1
                    continue
                claimed.add(id(existing))
                self._enrich(existing, record)
            merged = {
                "updated_at": int(time.time()),
                "records": sorted(by_key.values(), key=_record_sort_key),
                "sync": current["sync"],
            }
            await asyncio.to_thread(_atomic_write_json, path, merged)
            return added, len(merged["records"])

    @staticmethod
    def _find_loose_match(
        record: dict[str, Any],
        loose: dict[tuple[Any, ...], list[dict[str, Any]]],
        claimed: set[int],
    ) -> dict[str, Any] | None:
        """Same batch slot and base name as an unresolved (or resolving) stored pull."""
        for candidate in loose.get(loose_identity(record), []):
            if id(candidate) in claimed:
                continue
            if not candidate.get("svt_id") or not record.get("svt_id"):
                return candidate
        return None

    async def replace(self, owner: str, account_key: str, records: list[dict[str, Any]]) -> int:
        """Overwrite the account history with exactly ``records`` (the sync state is kept)."""
        async with self._lock:
            path = self._path(owner, account_key)
            sync = self._normalize(_read_json(path))["sync"]
            data = self._normalize({"records": records, "updated_at": int(time.time()), "sync": sync})
            await asyncio.to_thread(_atomic_write_json, path, data)
            return len(data["records"])

    async def clear(self, owner: str, account_key: str) -> bool:
        """Delete the account's local gacha history."""
        async with self._lock:
            path = self._path(owner, account_key)
            try:
                existed = path.exists()
                path.unlink(missing_ok=True)
            except OSError as exc:
                logger.warning("删除抽卡记录失败 (%s): %s", path.name, exc)
                return False
            return existed

    @staticmethod
    def _enrich(existing: dict[str, Any], incoming: dict[str, Any]) -> None:
        """Fill blanks in an already stored record from a re-imported one."""
        if not existing.get("svt_id") and incoming.get("svt_id"):
            existing["svt_id"] = incoming["svt_id"]
            existing["name"] = incoming.get("name") or existing.get("name")
            existing["class_name"] = incoming.get("class_name") or existing.get("class_name")
            existing["rarity"] = incoming.get("rarity") or existing.get("rarity")
        if (not existing.get("time_exact")) and incoming.get("time_exact"):
            existing["time_exact"] = True
        for field in _RICHER_FIELDS:
            if existing.get(field) in (None, 0, "") and incoming.get(field) not in (None, ""):
                existing[field] = incoming[field]


class SnapshotStore:
    """Atomic 0600 JSON storage keeping the latest account snapshot per account."""

    def __init__(self, root: Path | None = None) -> None:
        self.root: Path | None = Path(root) if root is not None else None
        self._lock = asyncio.Lock()

    def _dir(self) -> Path:
        if self.root is None:
            self.root = default_root()
        return self.root / "snapshots"

    def _path(self, owner: str, account_key: str) -> Path:
        return self._dir() / f"{account_file_stem(owner, account_key)}.json"

    async def get(self, owner: str, account_key: str) -> dict[str, Any] | None:
        async with self._lock:
            return await asyncio.to_thread(_read_json, self._path(owner, account_key))

    async def put(self, owner: str, account_key: str, snapshot: dict[str, Any]) -> None:
        async with self._lock:
            await asyncio.to_thread(_atomic_write_json, self._path(owner, account_key), snapshot)

    async def clear(self, owner: str, account_key: str) -> bool:
        async with self._lock:
            path = self._path(owner, account_key)
            try:
                existed = path.exists()
                path.unlink(missing_ok=True)
            except OSError as exc:
                logger.warning("删除账号快照失败 (%s): %s", path.name, exc)
                return False
            return existed


def safe_label(text: Any, fallback: str = "account") -> str:
    """Sanitize a user-supplied label for use in file names."""
    cleaned = re.sub(r"[^\w\-]+", "_", str(text or "").strip(), flags=re.UNICODE)
    return cleaned[:40] or fallback
