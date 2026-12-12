"""Account profiles and per-user settings backed by an atomic 0600 JSON file.

Only FGO 国服 is supported: an account is a B 站 account on one of the two servers
(安卓 B 服 / 苹果服). Login credentials live in :mod:`credential_store`, never here.
"""

from __future__ import annotations

import asyncio
import copy
import time
import uuid
from pathlib import Path
from typing import Any

from .storage import StorageError, read_json, write_json_private

PLUGIN_DIR_NAME = "astrbot_plugin_chaldea"
ACCOUNT_REGION = "cn"
ACCOUNT_KEY_PREFIX = "cn:"

RESOURCE_FIELDS: tuple[tuple[str, str], ...] = (
    ("quartz", "圣晶石"),
    ("tickets", "呼符"),
    ("fragments", "圣晶片"),
)

DEFAULT_MAX_ACCOUNTS = 5
MAX_SESSIONS = 30
MAX_NAME_LENGTH = 24
MAX_UID_LENGTH = 32


def default_store_path() -> Path:
    from astrbot.core.utils.astrbot_path import get_astrbot_plugin_data_path

    return Path(get_astrbot_plugin_data_path()) / PLUGIN_DIR_NAME / "accounts.json"


def _empty() -> dict[str, Any]:
    return {"users": {}}


def _empty_resources() -> dict[str, Any]:
    return {key: 0 for key, _ in RESOURCE_FIELDS} | {"updated_at": 0}


def _text(value: Any, limit: int) -> str:
    return str(value or "").strip()[:limit]


def _int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _normalize_account(entry: dict[str, Any], now: int) -> dict[str, Any]:
    from .fgo_cn import SERVERS

    resources = entry.get("resources")
    resources = resources if isinstance(resources, dict) else {}
    normalized_resources = {key: max(0, _int(resources.get(key))) for key, _ in RESOURCE_FIELDS}
    normalized_resources["updated_at"] = _int(resources.get("updated_at"))
    # the fields the user typed in; the rest keeps coming from the synced account data
    normalized_resources["fields"] = sorted(
        {str(key) for key in (resources.get("fields") or [])} & {key for key, _ in RESOURCE_FIELDS}
    )
    server = str(entry.get("server") or "").casefold()
    return {
        "key": str(entry.get("key") or ""),
        "profile_id": str(entry.get("profile_id") or ""),
        "name": str(entry.get("name") or ""),
        "server": server if server in SERVERS else "",
        "uid": _text(entry.get("uid"), MAX_UID_LENGTH),
        "bili_uid": _text(entry.get("bili_uid"), 32),
        "bili_name": _text(entry.get("bili_name"), MAX_NAME_LENGTH),
        "master": _text(entry.get("master"), MAX_NAME_LENGTH),
        "created_at": _int(entry.get("created_at"), now),
        "target_banner": _int(entry.get("target_banner")),
        "resources": normalized_resources,
    }


def _normalize_user(user: dict[str, Any], now: int) -> dict[str, Any]:
    accounts = [
        _normalize_account(entry, now)
        for entry in (user.get("accounts") or [])
        if isinstance(entry, dict) and entry.get("key")
    ]
    keys = [entry["key"] for entry in accounts]
    primary = str(user.get("primary_key") or "")
    if primary not in keys:
        primary = keys[0] if keys else ""
    umos: list[str] = []
    for umo in [user.get("umo"), *(user.get("umos") or [])]:
        text = str(umo or "")
        if text and text not in umos:
            umos.append(text)
    return {
        "accounts": accounts,
        "primary_key": primary,
        "umo": str(user.get("umo") or ""),
        "umos": umos[:MAX_SESSIONS],
        "created_at": _int(user.get("created_at"), now),
        "updated_at": _int(user.get("updated_at"), now),
    }


class Store:
    """Account and per-user settings storage backed by an atomic 0600 JSON file."""

    def __init__(self, path: Path | None = None) -> None:
        self.path: Path | None = Path(path) if path is not None else None
        self._lock = asyncio.Lock()

    def _resolve_path(self) -> Path:
        if self.path is None:
            self.path = default_store_path()
        return self.path

    def _read(self, *, strict: bool = True) -> dict[str, Any]:
        path = self._resolve_path()
        data = read_json(path, field="users", strict=strict)
        if data is None:
            return _empty()
        now = int(time.time())
        users: dict[str, Any] = {}
        for key, user in data["users"].items():
            if not isinstance(user, dict):
                raise StorageError(path.name)
            accounts = user.get("accounts", [])
            if not isinstance(accounts, list) or any(
                not isinstance(entry, dict) or not entry.get("key") for entry in accounts
            ):
                raise StorageError(path.name)
            try:
                users[str(key)] = _normalize_user(user, now)
            except (TypeError, ValueError, OverflowError) as exc:
                raise StorageError(path.name) from exc
        return {"users": users}

    def _write(self, data: dict[str, Any]) -> None:
        write_json_private(self._resolve_path(), data, pretty=True)

    @staticmethod
    def _touch(user: dict[str, Any]) -> None:
        user["updated_at"] = int(time.time())

    async def get_user(self, user_key: str) -> dict[str, Any] | None:
        async with self._lock:
            user = self._read(strict=False)["users"].get(str(user_key))
            return copy.deepcopy(user) if isinstance(user, dict) else None

    async def all_users(self) -> dict[str, Any]:
        async with self._lock:
            return copy.deepcopy(self._read(strict=False)["users"])

    @staticmethod
    def find_bound(user: dict[str, Any] | None, bili_uid: Any, server: Any) -> dict[str, Any] | None:
        """The account of ``user`` bound to bilibili account ``bili_uid`` on ``server``."""
        wanted = (str(bili_uid or ""), str(server or ""))
        for entry in (user or {}).get("accounts") or []:
            if (str(entry.get("bili_uid") or ""), str(entry.get("server") or "")) == wanted and wanted[0]:
                return entry
        return None

    @staticmethod
    def unbound(user: dict[str, Any] | None) -> list[dict[str, Any]]:
        """Profiles created before scan login existed: no server and no bilibili account."""
        return [
            entry
            for entry in (user or {}).get("accounts") or []
            if not entry.get("server") and not entry.get("bili_uid")
        ]

    async def add_account(
        self,
        user_key: str,
        *,
        name: str = "",
        server: str = "",
        bili_uid: str = "",
        bili_name: str = "",
        uid: str = "",
        umo: str = "",
        max_accounts: int = DEFAULT_MAX_ACCOUNTS,
    ) -> tuple[dict[str, Any] | None, str]:
        """Create an account profile; returns ``(account, error_text)``."""
        from .fgo_cn import server_label

        user_key = str(user_key)
        server = str(server or "").casefold()
        bili_uid = _text(bili_uid, 32)
        async with self._lock:
            data = self._read()
            user = data["users"].get(user_key)
            if not isinstance(user, dict):
                now = int(time.time())
                user = _normalize_user({"umo": umo, "created_at": now}, now)
                data["users"][user_key] = user
            accounts = user["accounts"]
            if max_accounts and len(accounts) >= max_accounts:
                return None, f"最多绑定 {max_accounts} 个账号，请先发送 `fgo删除账号`。"
            if bili_uid and any(
                entry["bili_uid"] == bili_uid and entry["server"] == server for entry in accounts
            ):
                return None, f"该 B 站账号在{server_label(server)}已绑定。"
            used = {entry["key"] for entry in accounts}
            suffix = 1
            key = f"{ACCOUNT_KEY_PREFIX}a{suffix}"
            while key in used:
                suffix += 1
                key = f"{ACCOUNT_KEY_PREFIX}a{suffix}"
            if not name:
                label = server_label(server) if server else "国服"
                index = sum(1 for entry in accounts if entry["server"] == server) + 1
                name = f"{label}账号{index}"
            now = int(time.time())
            account = _normalize_account(
                {
                    "key": key,
                    # Slot keys are reused after deletion, even within the same second.
                    "profile_id": uuid.uuid4().hex,
                    "name": _text(name, MAX_NAME_LENGTH),
                    "server": server,
                    "uid": _text(uid, MAX_UID_LENGTH),
                    "bili_uid": bili_uid,
                    "bili_name": _text(bili_name, MAX_NAME_LENGTH),
                    "created_at": now,
                },
                now,
            )
            accounts.append(account)
            if not user["primary_key"]:
                user["primary_key"] = key
            self._touch(user)
            if umo and not user.get("umo"):
                user["umo"] = str(umo)
            self._write(data)
            return copy.deepcopy(account), ""

    async def touch_umo(self, user_key: str, umo: str) -> None:
        """Remember that ``user_key`` used the plugin in session ``umo`` (for per-group leaderboards)."""
        umo = str(umo or "")
        user_key = str(user_key)
        if not umo:
            return
        async with self._lock:
            data = self._read()
            user = data["users"].get(user_key)
            if not isinstance(user, dict) or umo in user["umos"]:
                return
            user["umos"] = (user["umos"] + [umo])[-MAX_SESSIONS:]
            if not user.get("umo"):
                user["umo"] = umo
            self._write(data)

    async def remove_account(self, user_key: str, account_key: str) -> bool:
        """Delete one account profile; removes the user when it was the last one."""
        user_key, account_key = str(user_key), str(account_key)
        async with self._lock:
            data = self._read()
            user = data["users"].get(user_key)
            if not isinstance(user, dict):
                return False
            remain = [
                entry for entry in user["accounts"] if entry["key"] != account_key
            ]
            if len(remain) == len(user["accounts"]):
                return False
            if not remain:
                data["users"].pop(user_key, None)
            else:
                user["accounts"] = remain
                if user["primary_key"] == account_key:
                    user["primary_key"] = remain[0]["key"]
                self._touch(user)
            self._write(data)
            return True

    async def set_primary(self, user_key: str, account_key: str) -> bool:
        """Switch the active account for ``user_key``."""
        user_key, account_key = str(user_key), str(account_key)
        async with self._lock:
            data = self._read()
            user = data["users"].get(user_key)
            if not isinstance(user, dict):
                return False
            if account_key not in [entry["key"] for entry in user["accounts"]]:
                return False
            user["primary_key"] = account_key
            self._touch(user)
            self._write(data)
            return True

    async def bind_account(
        self, user_key: str, account_key: str, *, server: str, bili_uid: str, bili_name: str = ""
    ) -> dict[str, Any] | None:
        """Attach a bilibili account (and its server) to an existing profile."""
        user_key, account_key = str(user_key), str(account_key)
        async with self._lock:
            data = self._read()
            user = data["users"].get(user_key)
            if not isinstance(user, dict):
                return None
            for entry in user["accounts"]:
                if entry["key"] == account_key:
                    entry["server"] = str(server or "").casefold()
                    entry["bili_uid"] = _text(bili_uid, 32)
                    entry["bili_name"] = _text(bili_name, MAX_NAME_LENGTH)
                    self._touch(user)
                    self._write(data)
                    return copy.deepcopy(entry)
            return None

    async def update_account(
        self, user_key: str, account_key: str, **fields: Any
    ) -> dict[str, Any] | None:
        """Patch editable profile fields (``name`` / ``uid`` / ``master`` / ``target_banner``)."""
        user_key, account_key = str(user_key), str(account_key)
        async with self._lock:
            data = self._read()
            user = data["users"].get(user_key)
            if not isinstance(user, dict):
                return None
            for entry in user["accounts"]:
                if entry["key"] != account_key:
                    continue
                if "name" in fields and str(fields["name"] or "").strip():
                    entry["name"] = str(fields["name"]).strip()[:MAX_NAME_LENGTH]
                if "uid" in fields:
                    entry["uid"] = _text(fields["uid"], MAX_UID_LENGTH)
                if "master" in fields:
                    entry["master"] = _text(fields["master"], MAX_NAME_LENGTH)
                if "target_banner" in fields:
                    entry["target_banner"] = max(0, _int(fields["target_banner"]))
                self._touch(user)
                self._write(data)
                return copy.deepcopy(entry)
            return None

    async def update_resources(
        self, user_key: str, account_key: str, patch: dict[str, Any]
    ) -> dict[str, Any] | None:
        """Merge resource counts (圣晶石 / 呼符 / 圣晶片) for one account."""
        user_key, account_key = str(user_key), str(account_key)
        async with self._lock:
            data = self._read()
            user = data["users"].get(user_key)
            if not isinstance(user, dict):
                return None
            for entry in user["accounts"]:
                if entry["key"] != account_key:
                    continue
                resources = entry["resources"]
                for key, _ in RESOURCE_FIELDS:
                    if key in patch:
                        resources[key] = max(0, _int(patch[key]))
                        resources["fields"] = sorted(set(resources.get("fields") or []) | {key})
                resources["updated_at"] = int(time.time())
                self._touch(user)
                self._write(data)
                return copy.deepcopy(entry)
            return None
