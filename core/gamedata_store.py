"""Snapshot storage for Atlas Academy game data: bundled fallback, disk cache and refresh.

The banner supplement shipped beside the bundle (``gacha_extra_<REGION>.json``) is merged into
every snapshot when it is indexed, so it survives the refresh that replaces the Atlas Academy data.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path
from typing import Any

import httpx
from astrbot.api import logger

from .gamedata import (
    DEFAULT_REGION,
    DATASET_KEYS,
    GameData,
    build_snapshot,
    is_valid_snapshot,
    merge_extra_banners,
    parse_banner_fills,
    parse_extra_banners,
)

ATLAS_EXPORT_BASE = "https://api.atlasacademy.io/export"
DEFAULT_TTL = 24 * 3600
DOWNLOAD_TIMEOUT = 240.0
REFRESH_RETRY_SECONDS = 30 * 60
"""Automatic retries are paused for this long after a failed download."""
USER_AGENT = "astrbot-plugin-chaldea/0.1"

DATASET_FILES: dict[str, str] = {
    "servants": "basic_servant.json",
    "equips": "basic_equip.json",
    "command_codes": "basic_command_code.json",
    "items": "nice_item.json",
    "gachas": "nice_gacha.json",
}


def snapshot_path(directory: Path, region: str) -> Path:
    return Path(directory) / f"gamedata_{str(region).upper()}.json"


def read_snapshot(path: Path) -> dict[str, Any] | None:
    """Load a snapshot file, returning ``None`` when missing or malformed."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if is_valid_snapshot(data) else None


def extra_banners_path(directory: Path, region: str) -> Path:
    return Path(directory) / f"gacha_extra_{str(region).upper()}.json"


def read_banner_supplement(path: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """``(extra banners, fills)`` of a supplement file; both empty when it is missing or malformed."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return [], []
    if not isinstance(data, dict):
        return [], []
    return parse_extra_banners(data.get("gachas")), parse_banner_fills(data.get("filled"))


def write_snapshot(path: Path, data: dict[str, Any]) -> None:
    """Atomically write a snapshot with ``0600`` permissions."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(payload)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


class GameDataStore:
    """Load one region's snapshot from cache or bundle and refresh it from Atlas Academy.

    The banner supplement of the bundle directory is indexed together with every snapshot.
    """

    def __init__(
        self,
        cache_dir: Path,
        bundled_dir: Path,
        *,
        region: str = DEFAULT_REGION,
        ttl: int = DEFAULT_TTL,
        base_url: str = ATLAS_EXPORT_BASE,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.region = str(region).upper() or DEFAULT_REGION
        self.ttl = max(0, int(ttl))
        self.base_url = base_url.rstrip("/")
        self._cache_path = snapshot_path(cache_dir, self.region)
        self._bundled_path = snapshot_path(bundled_dir, self.region)
        self._extra_path = extra_banners_path(bundled_dir, self.region)
        self._supplement: tuple[list[dict[str, Any]], list[dict[str, Any]]] | None = None
        self._client = client
        self._owns_client = client is None
        self._lock = asyncio.Lock()
        self._refresh_lock = asyncio.Lock()
        self._data: GameData | None = None
        self._from_bundle = True
        self._retry_after = 0.0
        self._task: asyncio.Task[bool] | None = None

    @property
    def current(self) -> GameData:
        """Latest loaded data; an empty instance when nothing was loaded yet."""
        return self._data or GameData(None)

    @property
    def updated_at(self) -> int:
        return self.current.updated_at

    def is_stale(self, now: float | None = None) -> bool:
        """True while no cached snapshot exists or it is older than the TTL.

        False during the retry pause that follows a failed download, so an offline bot
        does not start a new download on every command. A manual :meth:`refresh` ignores it.
        """
        stamp = time.time() if now is None else now
        if stamp < self._retry_after:
            return False
        if self._from_bundle or not self.current.updated_at:
            return True
        return (stamp - self.current.updated_at) > self.ttl

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(DOWNLOAD_TIMEOUT, connect=15.0),
                follow_redirects=True,
                headers={"User-Agent": USER_AGENT},
            )
            self._owns_client = True
        return self._client

    async def close(self) -> None:
        """Cancel a running refresh and close the HTTP client when owned."""
        task = self._task
        self._task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception as exc:  # noqa: BLE001
                logger.debug("后台刷新游戏数据异常退出: %s", exc)
        if self._owns_client and self._client is not None:
            try:
                await self._client.aclose()
            except Exception as exc:  # noqa: BLE001
                logger.debug("关闭游戏数据 HTTP 客户端失败: %s", exc)
            self._client = None

    async def load(self) -> GameData:
        """Return the disk cache or bundled snapshot without touching the network."""
        async with self._lock:
            if self._data is not None:
                return self._data
            cached = await asyncio.to_thread(read_snapshot, self._cache_path)
            source = cached
            if source is None:
                source = await asyncio.to_thread(read_snapshot, self._bundled_path)
            self._data = await asyncio.to_thread(self._build, source)
            self._from_bundle = cached is None
            return self._data

    def _build(self, snapshot: dict[str, Any] | None) -> GameData:
        """Index ``snapshot`` together with the banner supplement; the file itself stays untouched."""
        if self._supplement is None:
            self._supplement = read_banner_supplement(self._extra_path)
        extra, fills = self._supplement
        return GameData(merge_extra_banners(snapshot, extra, fills))

    async def _fetch_dataset(self, filename: str) -> Any:
        resp = await self._get_client().get(f"{self.base_url}/{self.region}/{filename}")
        resp.raise_for_status()
        return resp.json()

    async def _download(self) -> dict[str, Any]:
        payloads = await asyncio.gather(
            *(self._fetch_dataset(name) for name in DATASET_FILES.values())
        )
        raw = dict(zip(DATASET_KEYS, payloads))
        for key, payload in raw.items():
            if not isinstance(payload, list):
                raise ValueError(f"{DATASET_FILES[key]} 返回格式异常")
        if not raw["servants"] or not raw["equips"]:
            raise ValueError("Atlas Academy 返回了空的从者或礼装数据")
        return build_snapshot(
            raw["servants"],
            raw["equips"],
            raw["command_codes"],
            raw["gachas"],
            items_raw=raw["items"],
            region=self.region,
        )

    async def refresh(self) -> bool:
        """Download a fresh snapshot from Atlas Academy; keeps old data on failure."""
        async with self._refresh_lock:
            try:
                snapshot = await self._download()
            except (httpx.HTTPError, ValueError, asyncio.TimeoutError) as exc:
                logger.warning(
                    "刷新 Atlas Academy %s 游戏数据失败，继续使用本地数据: %s%s",
                    self.region,
                    type(exc).__name__,
                    f"({exc})" if str(exc) else "",
                )
                self._retry_after = time.time() + REFRESH_RETRY_SECONDS
                return False
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "刷新游戏数据出现未预期异常: %s(%s)",
                    type(exc).__name__,
                    exc,
                )
                self._retry_after = time.time() + REFRESH_RETRY_SECONDS
                return False
            try:
                await asyncio.to_thread(write_snapshot, self._cache_path, snapshot)
            except OSError as exc:
                logger.warning("写入游戏数据缓存失败 (%s)，仅使用内存数据", exc)
            data = await asyncio.to_thread(self._build, snapshot)
            async with self._lock:
                self._data = data
                self._from_bundle = False
                self._retry_after = 0.0
            supplement = len(data.banners) - len(snapshot.get("gachas") or [])
            logger.info(
                "Atlas Academy %s 游戏数据已刷新：从者 %d · 礼装 %d · 卡池 %d%s",
                self.region,
                len(data.servants),
                len(data.equips),
                len(data.banners),
                f"（含早期卡池补充表 {supplement}）" if supplement > 0 else "",
            )
            return True

    def schedule_refresh(self) -> asyncio.Task[bool] | None:
        """Start a background refresh when the data is stale and none is running."""
        if not self.is_stale():
            return None
        if self._task is not None and not self._task.done():
            return self._task
        self._task = asyncio.create_task(self.refresh())
        return self._task
