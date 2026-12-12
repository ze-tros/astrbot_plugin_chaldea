"""Per-account persistence for gacha records (with summon-history sync state) and account snapshots."""

from __future__ import annotations

import asyncio
import hashlib
import re
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

from .gacha import (
    batch_key,
    carries_positions,
    loose_identity,
    record_dedup_key,
    record_digest,
)
from .storage import StorageError, read_json, remove_file, run_write, write_json_private

PLUGIN_DIR_NAME = "astrbot_plugin_chaldea"

_RICHER_FIELDS: tuple[str, ...] = ("banner_id", "is_new", "row")


def default_root() -> Path:
    from astrbot.core.utils.astrbot_path import get_astrbot_plugin_data_path

    return Path(get_astrbot_plugin_data_path()) / PLUGIN_DIR_NAME


def account_file_stem(owner: str, account_key: str) -> str:
    """Opaque per-user filename stem so one account file never collides across users."""
    return hashlib.sha1(f"{owner}|{account_key}".encode("utf-8")).hexdigest()[:20]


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

    @classmethod
    def _load(cls, path: Path) -> dict[str, Any]:
        data = read_json(path)
        if data is not None:
            records = data.get("records")
            if not isinstance(records, list) or not all(isinstance(r, dict) for r in records):
                raise StorageError(path.name)
        try:
            return cls._normalize(data)
        except (TypeError, ValueError, OverflowError) as exc:
            raise StorageError(path.name) from exc

    async def get(self, owner: str, account_key: str) -> dict[str, Any]:
        """Return ``{'updated_at': int, 'records': [...], 'sync': {...}}` with records oldest first."""
        async with self._lock:
            return await asyncio.to_thread(self._load, self._path(owner, account_key))

    async def set_sync(
        self, owner: str, account_key: str, banners: dict[str, int], *, order: int = 0
    ) -> None:
        """Store which banner histories were fetched, with the game counter they were fetched for.

        ``order`` is the layout version the stored card positions follow (0 = positions not kept).
        """
        async with self._lock:
            path = self._path(owner, account_key)
            current = await asyncio.to_thread(self._load, path)
            current["sync"] = {
                "banners": _normalize_banners(banners),
                "updated_at": int(time.time()),
                "order": max(0, _int(order)),
            }
            await run_write(write_json_private, path, current)

    async def merge(self, owner: str, account_key: str, records: list[dict[str, Any]]) -> tuple[int, int]:
        """Merge records into the account history and return ``(added, total)``.

        A pull is recognised by what was pulled and when, never by its position alone: the
        same multi imported again with real card positions (:func:`carries_positions`) has
        those positions written onto the stored pulls instead of being added a second time.
        """
        async with self._lock:
            path = self._path(owner, account_key)
            return await run_write(self._merge, path, records)

    def _merge(self, path: Path, records: list[dict[str, Any]]) -> tuple[int, int]:
        current = self._load(path)
        stored = current["records"]
        added = 0
        timestamps = {batch_key(r)[0] for r in records}
        by_key = {}
        # Index only pre-existing pulls at relevant timestamps. Reverse lists let us
        # take the earliest unclaimed copy in constant time without a deque per key.
        candidates = defaultdict(list)
        for row in reversed(stored):
            ts, banner_id = batch_key(row)
            if ts not in timestamps:
                continue
            by_key[record_dedup_key(row)] = row
            digest, base = record_digest(row), loose_identity(row)
            for banner in (banner_id, None):
                candidates[digest, banner].append(row)
                candidates[base, banner, bool(row.get("svt_id"))].append(row)
        claimed: set[int] = set()

        def take(key: tuple[Any, ...]) -> dict[str, Any] | None:
            queue = candidates.get(key)
            while queue:
                row = queue.pop()
                if id(row) not in claimed:
                    return row
            return None

        trusted = carries_positions(records)
        for record in records:
            key = record_dedup_key(record)
            existing = by_key.get(key)
            if existing is None:
                # Two distinct known banners never match. A missing banner can be filled in.
                banner = batch_key(record)[1]
                digest = record_digest(record)
                existing = take((digest, banner)) or take((digest, 0 if banner else None))
                if existing is None:
                    base = loose_identity(record)
                    for scope in (banner, 0 if banner else None):
                        existing = take((base, scope, False))
                        if existing is None and not record.get("svt_id"):
                            existing = take((base, scope, True))
                        if existing is not None:
                            break
            if existing is None:
                row = dict(record)
                by_key[key] = row
                stored.append(row)
                added += 1
                continue
            claimed.add(id(existing))
            old_key = record_dedup_key(existing)
            if id(record) in trusted:
                existing["n"] = int(record.get("n") or 0)
            self._enrich(existing, record)
            by_key.pop(old_key, None)
            by_key[record_dedup_key(existing)] = existing

        stored.sort(key=_record_sort_key)
        current["updated_at"] = int(time.time())
        write_json_private(path, current)
        return added, len(stored)

    async def replace(self, owner: str, account_key: str, records: list[dict[str, Any]]) -> int:
        """Overwrite the account history with exactly ``records`` (the sync state is kept)."""
        async with self._lock:
            path = self._path(owner, account_key)
            sync = (await asyncio.to_thread(self._load, path))["sync"]
            data = self._normalize({"records": records, "updated_at": int(time.time()), "sync": sync})
            await run_write(write_json_private, path, data)
            return len(data["records"])

    async def clear(self, owner: str, account_key: str) -> bool:
        """Delete the account's local gacha history."""
        async with self._lock:
            path = self._path(owner, account_key)
            return remove_file(path)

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
            return await asyncio.to_thread(read_json, self._path(owner, account_key), strict=False)

    async def put(self, owner: str, account_key: str, snapshot: dict[str, Any]) -> None:
        async with self._lock:
            await run_write(write_json_private, self._path(owner, account_key), snapshot)

    async def clear(self, owner: str, account_key: str) -> bool:
        async with self._lock:
            path = self._path(owner, account_key)
            return remove_file(path)


def safe_label(text: Any, fallback: str = "account") -> str:
    """Sanitize a user-supplied label for use in file names."""
    cleaned = re.sub(r"[^\w\-]+", "_", str(text or "").strip(), flags=re.UNICODE)
    return cleaned[:40] or fallback
