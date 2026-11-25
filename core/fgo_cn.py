"""Read-only client for FGO 国服 (biligame) built on the same requests the official client sends.

Only what the plugin needs is implemented: the login chain ending in ``toplogin`` (account
data) and ``gachadrawhistory`` (in-game 召唤履历). There is deliberately no method that
summons, claims presents or plays.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import gzip
import hashlib
import io
import json
import re
import time
import uuid
import zlib
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable
from urllib.parse import unquote_to_bytes

import httpx

DEVELOPMENT_AUTH_CODE = "aK8mTxBJCwZyxBjNJSKA5xCWL7zKtgZEQNiZmffXUbyQd5aLun"
SESSION_PREFIX = "B5UI78B3486A7B48IB9AUF8E8P97CPI9"
BUNDLE_ID = "com.bilibili.fatego"
DEFAULT_APP_VERSION = "2.129.0"
VERSION_URL = "https://static.biligame.com/config/fgo.config.js"
VERSION_TTL = 6 * 3600
DEVICE_OS = "Android OS 9 / API-28"
DEVICE_TYPE = "Android"
CLIENT_PLATFORM = "3"  # emulated device OS: 3 = Android
GAME_HEADERS: dict[str, str] = {
    "User-Agent": "Dalvik/2.1.0 (Linux; U; Android 9)",
    "X-Unity-Version": "2019.4.40f1",
    "Accept": "*/*",
    "Connection": "keep-alive",
}
MEMBER_PATH = "/rongame_beta/rgfate/60_member/logintomembercenter.php"
LOGIN_PATH = "/rongame_beta/rgfate/60_1001/login.php"
ACTION_PATH = "/rongame_beta/rgfate/60_1001/ac.php"
ACTION_TOPLOGIN = "toplogin"
ACTION_DRAW_HISTORY = "gachadrawhistory"
NID_LOGIN = "login"
NID_DRAW_HISTORY = "gacha_draw_history"
DRAW_HISTORY_TABLE = "userGachaDrawHistory"

REQUEST_TIMEOUT = 30.0
MAX_RESPONSE_BYTES = 64 * 1024 * 1024
STEP_PAUSE = 1.0
"""Seconds between the requests of one login; the official client paces them too."""
_DEVICE_ID_RE = re.compile(r"[0-9a-f]{32}")
_ID_RE = re.compile(r"[0-9]{1,20}")


class FgoError(Exception):
    """The game server (or the network) rejected a request.

    ``transient`` marks connection failures, which are worth retrying on another host.
    """

    def __init__(self, message: str, *, code: str = "", stage: str = "", transient: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.stage = stage
        self.transient = transient


@dataclass(frozen=True)
class GameServer:
    key: str
    label: str
    hosts: tuple[str, ...]
    rkchannel: str
    uplat: str


SERVERS: dict[str, GameServer] = {
    "android": GameServer(
        "android",
        "安卓B服",
        (
            "https://line3-s2-bili-fate.bilibiligame.net",
            "https://le1-bili-fate.bilibiligame.net",
        ),
        "24",
        "3",
    ),
    "ios": GameServer(
        "ios",
        "苹果服",
        (
            "https://line3-s2-ios-fate.bilibiligame.net",
            "https://le1-ios-fate.bilibiligame.net",
        ),
        "996",
        "2",
    ),
}


@dataclass
class Session:
    """Game session established by :meth:`FgoClient.login`."""

    server: str
    host: str
    device_id: str
    app_ver: str
    user_id: str = ""
    nickname: str = ""
    sgtype: str = ""
    sgtag: str = ""
    date_ver: str = "0"
    data_ver: str = "0"
    usk: str = ""
    started_at: float = field(default_factory=time.monotonic)


_SERVER_ALIASES: dict[str, tuple[str, ...]] = {
    "android": ("android", "安卓", "安卓服", "安卓b服", "b服", "安"),
    "ios": ("ios", "apple", "iphone", "ipad", "苹果", "苹果服", "ios服", "果服"),
}


def server_of(raw: Any) -> str | None:
    """Map a user-typed server name (安卓 / 苹果 / ios) to its key; ``None`` when unknown."""
    text = str(raw or "").strip().casefold().replace(" ", "")
    if not text:
        return None
    for key, aliases in _SERVER_ALIASES.items():
        if text in aliases:
            return key
    return None


def server_label(raw: Any) -> str:
    server = SERVERS.get(str(raw or ""))
    return server.label if server else "未选择服务器"


def new_device_id() -> str:
    return uuid.uuid4().hex


def hash_usk(usk: Any) -> str:
    """Session key sent with every action: MD5 of the fixed prefix and the server's ``usk``."""
    return hashlib.md5((SESSION_PREFIX + str(usk or "")).encode()).hexdigest()


def _text(value: Any) -> str:
    return "" if value is None else str(value)


def _int_text(value: Any) -> str:
    """Digits only; ``"0"`` for anything else so malformed server data never reaches a form field."""
    text = _text(value).strip()
    return text if re.fullmatch(r"[0-9]{1,15}", text) else "0"


def _common_fields(
    device_id: str, app_ver: str, date_ver: Any, data_ver: Any, clock: Callable[[], float]
) -> dict[str, str]:
    return {
        "deviceid": device_id,
        "os": DEVICE_OS,
        "ptype": DEVICE_TYPE,
        "appVer": app_ver,
        "dateVer": _int_text(date_ver),
        "lastAccessTime": str(int(clock())),
        "try": "",
        "dataVer": _int_text(data_ver),
        "developmentAuthCode": DEVELOPMENT_AUTH_CODE,
    }


def member_center_params(
    credential: dict[str, Any],
    server: GameServer,
    *,
    device_id: str,
    app_ver: str,
    clock: Callable[[], float] = time.time,
) -> dict[str, str]:
    """First step: exchange the B 站 ``access_key`` for a game-centre session."""
    uid = _text(credential.get("uid"))
    access_key = _text(credential.get("access_key"))
    if not re.fullmatch(r"[0-9]{1,32}", uid) or not access_key:
        raise FgoError("登录凭据不完整，请重新扫码登录", stage="credential")
    params = _common_fields(device_id, app_ver, "0", "0", clock)
    params.update(
        {
            "t": "22360",
            "v": "1.0.1",
            "s": "1",
            "mac": "0",
            "imei": "",
            "bundleid": BUNDLE_ID,
            "username": _text(credential.get("uname"))[:64],
            "type": "token",
            "rkuid": uid,
            "access_token": access_key,
            "rksdkid": "1",
            "rkchannel": server.rkchannel,
            "cPlat": CLIENT_PLATFORM,
            "uPlat": server.uplat,
            "idempotencyKey": str(uuid.uuid4()),
            "version": "0",
        }
    )
    return params


def login_params(
    info: dict[str, Any],
    server: GameServer,
    *,
    device_id: str,
    app_ver: str,
    clock: Callable[[], float] = time.time,
) -> dict[str, str]:
    """Second step: create the game login session from the game-centre ``rguid`` / ``rgusk``."""
    rgusk = _text(info.get("rgusk"))
    if not info.get("rguid") or not rgusk:
        raise FgoError("游戏中心未返回登录会话", stage="logintomembercenter")
    params = _common_fields(device_id, app_ver, info.get("dateVer"), info.get("dataVer"), clock)
    params.update(
        {
            "rgsid": "1001",
            "rguid": _text(info["rguid"]),
            "rgusk": rgusk,
            "idfa": "",
            "v": "1.0.1",
            "mac": "0",
            "imei": "",
            "type": "login",
            "nickname": rgusk[:10],
            "rkchannel": server.rkchannel,
            "cPlat": CLIENT_PLATFORM,
            "uPlat": server.uplat,
            "assetbundleFolder": "",
            "userAgent": "1",
            "t": "20399",
            "s": "1",
            "rksdkid": "1",
            "idempotencyKey": str(uuid.uuid4()),
        }
    )
    return params


def action_params(
    session: Session,
    server: GameServer,
    key: str,
    extra: dict[str, str] | None = None,
    *,
    clock: Callable[[], float] = time.time,
) -> dict[str, str]:
    """Body of an ``ac.php`` action; ``extra`` carries the action's own fields."""
    params: dict[str, str] = {"ac": "action", "key": key}
    params.update(_common_fields(session.device_id, session.app_ver, session.date_ver, session.data_ver, clock))
    params.update(
        {
            "usk": session.usk,
            "umk": "",
            "rgsid": "1001",
            "rkchannel": server.rkchannel,
            "cPlat": CLIENT_PLATFORM,
            "uPlat": server.uplat,
            "userId": session.user_id,
            "idempotencyKey": str(uuid.uuid4()),
            "userAgent": "1",
        }
    )
    params.update(extra or {})
    return params


def action_url(session: Session, key: str, *, elapsed: float | None = None) -> str:
    """``ac.php`` URL of ``session``; ``_clientLocalTime`` is seconds since "app start"."""
    if elapsed is None:
        elapsed = max(0.0, time.monotonic() - session.started_at)
    return f"{session.host}{ACTION_PATH}?_userId={session.user_id}&_key={key}&_clientLocalTime={elapsed:.5f}"


def _decode_chunk(raw: bytes) -> bytes | None:
    """Undo one layer (gzip / zlib / URL-encoding / base64); ``None`` when it is none of them."""
    if raw.startswith(b"\x1f\x8b"):
        with gzip.GzipFile(fileobj=io.BytesIO(raw)) as stream:
            return stream.read(MAX_RESPONSE_BYTES + 1)
    if raw.startswith((b"x\x01", b"x\x9c", b"x\xda")):
        engine = zlib.decompressobj()
        out = engine.decompress(raw, MAX_RESPONSE_BYTES + 1)
        if not engine.eof:
            raise ValueError("truncated")
        return out
    if b"%" in raw:
        return unquote_to_bytes(raw)
    try:
        return base64.b64decode(raw, altchars=b"-_", validate=True)
    except (ValueError, binascii.Error):
        return None


def decode_response(raw: bytes) -> dict[str, Any]:
    """Decode a game reply: plain JSON or URL-encoded base64, possibly compressed."""
    body = bytes(raw or b"").strip()
    for _ in range(5):
        if len(body) > MAX_RESPONSE_BYTES:
            raise FgoError("游戏服务器响应过大")
        if body.startswith((b"{", b"\xef\xbb\xbf{")):
            try:
                data = json.loads(body.decode("utf-8-sig"))
            except (ValueError, UnicodeError) as exc:
                raise FgoError("游戏服务器响应无法解析") from exc
            if not isinstance(data, dict):
                raise FgoError("游戏服务器响应无法解析")
            return data
        try:
            decoded = _decode_chunk(body)
        except (ValueError, OSError, zlib.error, EOFError) as exc:
            raise FgoError("游戏服务器响应无法解析") from exc
        if decoded is None:
            break
        body = decoded.strip()
    raise FgoError("游戏服务器响应无法解析")


def fail_detail(row: dict[str, Any]) -> str:
    """Human-readable reason from a ``fail`` block."""
    fail = row.get("fail")
    if isinstance(fail, dict):
        parts = [_text(fail.get(key)).strip() for key in ("title", "detail", "message")]
        text = " ".join(part for part in parts if part)
        if text:
            return text[:120]
    return ""


def check_response(root: dict[str, Any], stage: str, nid: str = "") -> dict[str, Any]:
    """Return the response row of ``stage``; raise :class:`FgoError` when the server said no."""
    responses = root.get("response")
    rows = [row for row in responses if isinstance(row, dict)] if isinstance(responses, list) else []
    if not rows:
        raise FgoError("游戏服务器返回格式异常", stage=stage)
    row = next((entry for entry in rows if entry.get("nid") == nid), rows[0])
    code = _text(row.get("resCode"))
    if code not in ("0", "00") or row.get("fail"):
        detail = fail_detail(row)
        where = f"{stage}{f'，代码 {code}' if code else ''}{f'：{detail}' if detail else ''}"
        raise FgoError(f"游戏服务器拒绝了请求（{where}）", code=code, stage=stage)
    return row


def _response_usk(row: dict[str, Any], root: dict[str, Any]) -> str:
    usk = _text(row.get("usk"))
    if usk:
        return usk
    responses = root.get("response")
    if isinstance(responses, list):
        for entry in responses:
            if isinstance(entry, dict) and entry.get("usk"):
                return _text(entry["usk"])
    return ""


class FgoClient:
    """Logs a bilibili credential into one 国服 server and reads account / summon-history data."""

    def __init__(
        self,
        client: httpx.AsyncClient | None = None,
        *,
        app_version: str = DEFAULT_APP_VERSION,
        pause: float = STEP_PAUSE,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._client = client
        self._owns_client = client is None
        self.app_version = str(app_version or DEFAULT_APP_VERSION)
        self._pause = max(0.0, float(pause))
        self._sleep = sleep
        self._clock = clock
        self._version_checked_at = float("-inf")

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=REQUEST_TIMEOUT, headers=GAME_HEADERS)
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

    @staticmethod
    def parse_app_version(text: str) -> str | None:
        match = re.search(r"(\d+\.\d+\.\d+)_", text or "")
        return match.group(1) if match else None

    async def refresh_app_version(self) -> str:
        """Pick up the client version from the official launcher config; keeps the current one on failure."""
        if self._clock() - self._version_checked_at < VERSION_TTL:
            return self.app_version
        self._version_checked_at = self._clock()
        try:
            resp = await self._get_client().get(VERSION_URL)
            resp.raise_for_status()
            version = self.parse_app_version(resp.text[:200_000])
        except (httpx.HTTPError, UnicodeError):
            return self.app_version
        if version:
            self.app_version = version
        return self.app_version

    async def _post(self, url: str, form: dict[str, str]) -> dict[str, Any]:
        try:
            # headers go with the request so they are sent no matter how the HTTP client was built
            resp = await self._get_client().post(url, data=form, headers=GAME_HEADERS)
            resp.raise_for_status()
            if len(resp.content) > MAX_RESPONSE_BYTES:
                raise FgoError("游戏服务器响应过大")
        except httpx.HTTPStatusError as exc:
            raise FgoError(f"游戏服务器返回 HTTP {exc.response.status_code}") from exc
        except httpx.HTTPError as exc:
            raise FgoError(f"连接游戏服务器失败（{type(exc).__name__}）", transient=True) from exc
        return decode_response(resp.content)

    async def _pace(self) -> None:
        if self._pause:
            await self._sleep(self._pause)

    async def _member_center(
        self, credential: dict[str, Any], server: GameServer, device_id: str
    ) -> tuple[str, dict[str, Any]]:
        """Try each host of ``server`` until one answers; returns ``(host, info)``."""
        last_error: FgoError | None = None
        for host in server.hosts:
            form = member_center_params(credential, server, device_id=device_id, app_ver=self.app_version, clock=self._clock)
            try:
                root = await self._post(host + MEMBER_PATH, form)
            except FgoError as exc:
                # only connection problems fall through to the next host; rejections are final
                if not exc.transient:
                    raise
                last_error = exc
                continue
            row = check_response(root, "logintomembercenter")
            info = row.get("success")
            if not isinstance(info, dict):
                raise FgoError("游戏中心未返回登录会话", stage="logintomembercenter")
            return host, info
        raise last_error or FgoError("没有可用的游戏服务器", stage="logintomembercenter")

    async def login(self, credential: dict[str, Any], server: str) -> tuple[Session, dict[str, Any]]:
        """Run ``logintomembercenter`` → ``login.php`` → ``toplogin`` and return ``(session, toplogin)``."""
        target = SERVERS.get(str(server or ""))
        if target is None:
            raise FgoError("不支持的服务器", stage="server")
        device_id = _text(credential.get("device_id"))
        if not _DEVICE_ID_RE.fullmatch(device_id):
            raise FgoError("登录设备信息缺失，请重新扫码登录", stage="credential")
        host, info = await self._member_center(credential, target, device_id)
        await self._pace()

        root = await self._post(
            host + LOGIN_PATH,
            login_params(info, target, device_id=device_id, app_ver=self.app_version, clock=self._clock),
        )
        row = check_response(root, "login")
        success = row.get("success")
        success = success if isinstance(success, dict) else {}
        user_id = _text(success.get("sguid"))
        sgusk = _text(success.get("sgusk"))
        if not _ID_RE.fullmatch(user_id) or not sgusk:
            raise FgoError("游戏服务器未返回登录会话", stage="login")
        session = Session(
            server=target.key,
            host=host,
            device_id=device_id,
            app_ver=self.app_version,
            user_id=user_id,
            nickname=_text(success.get("nickname")),
            sgtype=_text(success.get("sgtype")),
            sgtag=_text(success.get("sgtag")),
            date_ver=_int_text(info.get("dateVer")),
            data_ver=_int_text(info.get("dataVer")),
            usk=hash_usk(sgusk),
        )
        await self._pace()

        root = await self.action(
            session,
            ACTION_TOPLOGIN,
            {"nickname": session.nickname, "sgtype": session.sgtype, "sgtag": session.sgtag},
            nid=NID_LOGIN,
        )
        return session, root

    async def action(
        self,
        session: Session,
        key: str,
        extra: dict[str, str] | None = None,
        *,
        nid: str = "",
        stage: str = "",
    ) -> dict[str, Any]:
        """Send one ``ac.php`` action, roll the session key forward and return the decoded reply."""
        root = await self._post(
            action_url(session, key),
            action_params(session, SERVERS[session.server], key, extra, clock=self._clock),
        )
        row = check_response(root, stage or key, nid)
        usk = _response_usk(row, root)
        if usk:
            session.usk = hash_usk(usk)
        return root

    async def draw_history(self, session: Session, gacha_id: int) -> list[dict[str, Any]]:
        """In-game 召唤履历 rows of one banner, oldest first (empty when the game keeps none)."""
        root = await self.action(
            session,
            ACTION_DRAW_HISTORY,
            {"gachaId": str(int(gacha_id))},
            nid=NID_DRAW_HISTORY,
        )
        return draw_history_rows(root)


def _int_of(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def draw_history_rows(root: dict[str, Any]) -> list[dict[str, Any]]:
    """``userGachaDrawHistory`` rows of a ``gachadrawhistory`` reply, oldest first."""
    rows: list[dict[str, Any]] = []
    cache = root.get("cache")
    for base in (cache if isinstance(cache, dict) else {}, root):
        for section in ("replaced", "updated"):
            table = base.get(section)
            table = table.get(DRAW_HISTORY_TABLE) if isinstance(table, dict) else None
            if isinstance(table, list):
                rows.extend(entry for entry in table if isinstance(entry, dict))
    rows.sort(key=lambda entry: _int_of(entry.get("createdAt")))
    return rows
