"""Per-account bilibili login credentials in an atomic 0600 JSON file.

Only the B 站 ``access_key`` needed to log into the game is kept, plus the server and a
device id so every later login looks like the same device.
"""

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

from .fgo_cn import SERVERS, new_device_id

CREDENTIAL_FORMAT = "astrbot_plugin_chaldea.credential"
CREDENTIAL_VERSION = 1
MAX_ACCESS_KEY_LENGTH = 4096

_UID_RE = re.compile(r"[0-9]{1,32}")
_DEVICE_ID_RE = re.compile(r"[0-9a-f]{32}")


def default_root() -> Path:
    from astrbot.core.utils.astrbot_path import get_astrbot_plugin_data_path

    return Path(get_astrbot_plugin_data_path()) / "astrbot_plugin_chaldea"


def build_credential(
    auth: dict[str, Any],
    *,
    server: str,
    device_id: str = "",
    bound_at: int | None = None,
) -> dict[str, Any]:
    """Normalize a QR authorization into a stored credential; raises ``ValueError`` when unusable."""
    uid = str(auth.get("uid") or "").strip()
    access_key = str(auth.get("access_key") or "")
    if not _UID_RE.match(uid) or not access_key or len(access_key) > MAX_ACCESS_KEY_LENGTH:
        raise ValueError("授权结果缺少账号信息")
    if server not in SERVERS:
        raise ValueError("不支持的服务器")
    device = str(device_id or "").strip().lower()
    if not _DEVICE_ID_RE.match(device):
        device = new_device_id()
    return {
        "format": CREDENTIAL_FORMAT,
        "version": CREDENTIAL_VERSION,
        "uid": uid,
        "access_key": access_key,
        "uname": str(auth.get("uname") or "")[:64],
        "server": server,
        "device_id": device,
        "bound_at": int(bound_at if bound_at is not None else time.time()),
        "last_login_at": 0,
    }


class CredentialStore:
    """One ``{account_key: credential}`` file per bot user, written atomically with ``0600``."""

    def __init__(self, root: Path | None = None) -> None:
        self.root: Path | None = Path(root) if root is not None else None
        self._lock = asyncio.Lock()

    def _dir(self) -> Path:
        if self.root is None:
            self.root = default_root()
        return self.root / "credentials"

    def _path(self, owner: str) -> Path:
        digest = hashlib.sha1(f"credentials|{owner}".encode("utf-8")).hexdigest()[:20]
        return self._dir() / f"{digest}.json"

    @staticmethod
    def _normalize(entry: Any) -> dict[str, Any] | None:
        if not isinstance(entry, dict):
            return None
        uid = str(entry.get("uid") or "")
        access_key = str(entry.get("access_key") or "")
        if not _UID_RE.match(uid) or not access_key:
            return None
        server = str(entry.get("server") or "")
        return {
            "format": CREDENTIAL_FORMAT,
            "version": CREDENTIAL_VERSION,
            "uid": uid,
            "access_key": access_key,
            "uname": str(entry.get("uname") or "")[:64],
            "server": server if server in SERVERS else "android",
            "device_id": str(entry.get("device_id") or ""),
            "bound_at": int(entry.get("bound_at") or 0),
            "last_login_at": int(entry.get("last_login_at") or 0),
        }

    @staticmethod
    def _load(path: Path) -> dict[str, dict[str, Any]]:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as exc:
            logger.warning("读取登录凭据 %s 失败 (%s)，已回退为空", path.name, exc)
            return {}
        items = data.get("items") if isinstance(data, dict) else None
        if not isinstance(items, dict):
            return {}
        return {
            str(key): normalized
            for key, value in items.items()
            if (normalized := CredentialStore._normalize(value)) is not None
        }

    @staticmethod
    def _save(path: Path, items: dict[str, dict[str, Any]]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        payload = json.dumps({"items": items}, ensure_ascii=False, separators=(",", ":"))
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)

    async def get(self, owner: str, account_key: str) -> dict[str, Any] | None:
        async with self._lock:
            items = await asyncio.to_thread(self._load, self._path(str(owner)))
            credential = items.get(str(account_key))
            return dict(credential) if credential else None

    async def put(self, owner: str, account_key: str, credential: dict[str, Any]) -> dict[str, Any]:
        normalized = self._normalize(credential)
        if normalized is None:
            raise ValueError("登录凭据无效")
        async with self._lock:
            path = self._path(str(owner))
            items = await asyncio.to_thread(self._load, path)
            items[str(account_key)] = normalized
            await asyncio.to_thread(self._save, path, items)
        return dict(normalized)

    async def touch(self, owner: str, account_key: str, *, last_login_at: int) -> None:
        """Record the time of the last successful game login."""
        async with self._lock:
            path = self._path(str(owner))
            items = await asyncio.to_thread(self._load, path)
            credential = items.get(str(account_key))
            if credential is None:
                return
            credential["last_login_at"] = int(last_login_at)
            await asyncio.to_thread(self._save, path, items)

    async def delete(self, owner: str, account_key: str) -> bool:
        """Remove one credential; the file itself is deleted once it holds none."""
        async with self._lock:
            path = self._path(str(owner))
            items = await asyncio.to_thread(self._load, path)
            if str(account_key) not in items:
                return False
            del items[str(account_key)]
            if items:
                await asyncio.to_thread(self._save, path, items)
            else:
                await asyncio.to_thread(self._remove, path)
            return True

    @staticmethod
    def _remove(path: Path) -> None:
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("删除登录凭据文件 %s 失败 (%s)", path.name, exc)

    async def find(self, owner: str, uid: str, server: str) -> str | None:
        """Account key already bound to the bilibili account ``uid`` on ``server``."""
        async with self._lock:
            items = await asyncio.to_thread(self._load, self._path(str(owner)))
        for key, credential in items.items():
            if credential["uid"] == str(uid) and credential["server"] == str(server):
                return key
        return None
