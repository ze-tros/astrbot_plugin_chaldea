"""Bilibili game SDK QR login for FGO 国服: scan with the B 站 app, get an ``access_key``.

This is the SDK's own QR flow (``qrcode.login/generate|status``). The authorization page
shown on the phone names 命运-冠位指定, and the returned key is scoped to that game.
"""

from __future__ import annotations

import hashlib
import re
import time
from typing import Any
from urllib.parse import urlencode, urlsplit

import httpx

SDK_HOST = "https://line3-sdk-center-login-sh.biligame.net"
SDK_BASE: dict[str, str] = {
    "merchant_id": "1",
    "game_id": "112",
    "app_id": "112",
    "server_id": "248",
    "version": "3",
    "sdk_type": "1",
}
SDK_KEY = "a4e39619a09d49e9aead9b820980013a"
SDK_HEADERS: dict[str, str] = {
    "User-Agent": "Mozilla/5.0 BSGameSDK",
    "X-Unity-Version": "2019.4.40f1",
}
QR_FROM_NATIVE = "biligame://portal/auth/login/qrcode"
QR_REDIRECT_SUFFIXES = (".biligame.com", ".biligame.net", ".bilibili.com", ".bilibiligame.net")
REQUEST_TIMEOUT = 20.0
MAX_RESPONSE_BYTES = 256 * 1024

STATE_AUTHORIZED = "authorized"
STATE_WAITING_SCAN = "waiting_scan"
STATE_WAITING_CONFIRM = "waiting_confirm"
STATE_EXPIRED = "expired"
STATE_BY_CODE: dict[int, str] = {
    710000: STATE_WAITING_SCAN,
    710002: STATE_WAITING_CONFIRM,
    710001: STATE_EXPIRED,
}
STATE_TEXT: dict[str, str] = {
    STATE_WAITING_SCAN: "等待扫码",
    STATE_WAITING_CONFIRM: "已扫码，等待确认",
    STATE_EXPIRED: "二维码已过期",
}

_UID_RE = re.compile(r"^[0-9]{1,32}$")


class BiliAuthError(Exception):
    """A QR login request failed or was rejected by the SDK."""


def sdk_sign(params: dict[str, Any], key: str = SDK_KEY) -> str:
    """SDK request signature: MD5 of the sorted parameter values followed by the app key."""
    joined = "".join(str(params[name]) for name in sorted(params) if name != "sign")
    return hashlib.md5((joined + key).encode()).hexdigest()


def build_qr_content(ticket: str, redirect_url: Any, game_base_id: Any = None) -> str:
    """Encode the login link scanned by the B 站 app."""
    redirect = str(redirect_url or "").strip()
    if not _trusted_redirect(redirect):
        return f"{QR_FROM_NATIVE}?{ticket}"
    query = urlencode(
        {
            "ticket": ticket,
            "fromNative": QR_FROM_NATIVE,
            "id": str(game_base_id or ""),
            "st": "0",
        }
    )
    return f"{redirect}?{query}"


def _trusted_redirect(url: str) -> bool:
    """True for plain https links on bilibili / biligame hosts that carry no query of their own."""
    try:
        parsed = urlsplit(url)
    except ValueError:
        return False
    host = (parsed.hostname or "").lower()
    return (
        parsed.scheme == "https"
        and not parsed.username
        and not parsed.password
        and not parsed.query
        and not parsed.fragment
        and parsed.port in (None, 443)
        and host.endswith(QR_REDIRECT_SUFFIXES)
    )


def parse_poll(data: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """Map a ``qrcode.login/status`` reply to ``(state, credential)``."""
    try:
        code = int(data.get("code"))
    except (TypeError, ValueError) as exc:
        raise BiliAuthError("二维码状态返回格式异常") from exc
    if code == 0:
        payload = data.get("data")
        payload = payload if isinstance(payload, dict) else {}
        uid = str(payload.get("uid") or "")
        access_key = str(payload.get("access_key") or "")
        if not _UID_RE.match(uid) or not access_key:
            raise BiliAuthError("授权结果缺少账号信息")
        credential = {"uid": uid, "access_key": access_key}
        uname = str(payload.get("uname") or payload.get("username") or "").strip()
        if uname:
            credential["uname"] = uname[:64]
        return STATE_AUTHORIZED, credential
    state = STATE_BY_CODE.get(code)
    if state is None:
        raise BiliAuthError(f"二维码登录被拒绝（{code}）")
    return state, {}


class BiliAuth:
    """Async client for the two QR login endpoints; nothing here touches the game server."""

    def __init__(
        self,
        client: httpx.AsyncClient | None = None,
        *,
        base_url: str = SDK_HOST,
        clock: Any = time.time,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._client = client
        self._owns_client = client is None
        self._clock = clock

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=REQUEST_TIMEOUT)
            self._owns_client = True
        return self._client

    async def aclose(self) -> None:
        """Close the HTTP client when owned by this instance."""
        if self._owns_client and self._client is not None:
            try:
                await self._client.aclose()
            except Exception:  # noqa: BLE001
                pass
            self._client = None

    close = aclose

    async def _call(self, action: str, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        params = dict(SDK_BASE, timestamp=str(int(self._clock() * 1000)))
        params.update(extra or {})
        params["sign"] = sdk_sign(params)
        try:
            resp = await self._get_client().post(
                f"{self.base_url}/api/external/qrcode.login/{action}/v3",
                data=params,
                headers=SDK_HEADERS,
            )
            resp.raise_for_status()
            if len(resp.content) > MAX_RESPONSE_BYTES:
                raise ValueError("响应过大")
            data = resp.json()
        except httpx.HTTPError as exc:
            raise BiliAuthError(f"连接 B 站登录服务失败（{type(exc).__name__}）") from exc
        except (ValueError, UnicodeError) as exc:
            raise BiliAuthError("B 站登录服务返回格式异常") from exc
        if not isinstance(data, dict):
            raise BiliAuthError("B 站登录服务返回格式异常")
        return data

    async def create_qr(self) -> dict[str, str]:
        """Request a login ticket; returns ``{'ticket', 'url'}`` where ``url`` is the QR content."""
        data = await self._call("generate")
        try:
            code = int(data.get("code"))
        except (TypeError, ValueError) as exc:
            raise BiliAuthError("申请二维码失败：返回格式异常") from exc
        if code != 0:
            raise BiliAuthError(f"申请二维码失败（{code} {str(data.get('message') or '').strip()[:40]}）")
        payload = data.get("data")
        payload = payload if isinstance(payload, dict) else {}
        ticket = str(payload.get("ticket") or "")
        if not 1 <= len(ticket) <= 1024:
            raise BiliAuthError("申请二维码失败：未返回 ticket")
        return {
            "ticket": ticket,
            "url": build_qr_content(ticket, payload.get("redirect_url"), payload.get("game_base_id")),
        }

    async def poll(self, ticket: str) -> tuple[str, dict[str, Any]]:
        """One status poll; returns ``(state, credential)`` with ``credential`` set only when authorized."""
        return parse_poll(await self._call("status", {"ticket": ticket}))
