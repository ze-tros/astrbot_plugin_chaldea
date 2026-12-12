"""AstrBot entry point for astrbot_plugin_chaldea (FGO 迦勒底档案室)."""

from __future__ import annotations

import asyncio
import base64
import io
import time
import uuid
from contextlib import asynccontextmanager
from functools import wraps
from pathlib import Path
from typing import Any
from weakref import WeakValueDictionary

import httpx
from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.message_components import File, Image, Plain
from astrbot.api.star import Context, Star, register
from astrbot.core.star.filter.custom_filter import CustomFilter
from astrbot.core.utils.astrbot_path import get_astrbot_plugin_data_path

from .core.analysis import analyze, assign_banners, summarize_for_board
from .core.bili_auth import STATE_AUTHORIZED, STATE_EXPIRED, BiliAuth, BiliAuthError
from .core.cards import (
    PLUGIN_VERSION,
    account_list_text,
    account_text,
    box_text,
    build_account_context,
    build_box_context,
    build_gacha_counts_context,
    build_help_context,
    build_inventory_context,
    gacha_counts_text,
    help_text,
    inventory_text,
    owner_label,
    parse_box_filters,
    parse_rarity_token,
    parse_resource_args,
    resources_text,
    split_page,
)
from .core.credential_store import CredentialStore, build_credential
from .core.fgo_cn import FgoClient, server_label, server_of
from .core.gacha import (
    export_payload,
    match_banner,
    summarize_import,
)
from .core.gacha_cards import (
    analysis_text,
    banners_text,
    board_text,
    build_analysis_context,
    build_banners_context,
    build_board_context,
    build_five_context,
    build_pity_context,
    build_record_context,
    build_trend_context,
    five_text,
    pity_text,
    record_text,
    trend_text,
)
from .core.gacha_store import GachaStore, SnapshotStore, safe_label
from .core.gamedata import GameData
from .core.gamedata_store import GameDataStore
from .core.import_source import (
    MAX_SOURCE_BYTES,
    download,
    parse_import_text,
    read_local_file,
)
from .core.render import CARD_WIDTH, Renderer
from .core.storage import write_json_private
from .core.store import Store
from .core.sync import sync_account, sync_summary_text

PLUGIN_NAME = "astrbot_plugin_chaldea"

DEFAULT_PENDING_FILE_MINUTES = 15
EXPORT_MAX_AGE_SECONDS = 3600
WAKE_PREFIXES = "/~/～"
URL_SCHEMES = ("http://", "https://")

QR_TIMEOUT = 180
QR_POLL_INTERVAL = 2
MAX_PENDING_LOGINS = 8
DEFAULT_SERVER = "android"

QR_PROMPT = """请使用哔哩哔哩 App 扫描二维码，完成 FGO 国服账号绑定

1. 打开哔哩哔哩 App，进入「扫一扫」（首页搜索框右侧的扫码图标，或侧边栏「扫一扫」）
2. 扫描下方二维码，核对授权应用为「命运-冠位指定」后确认
3. 谁扫码，就绑定谁的账号

二维码约 3 分钟内有效；登录成功、过期或失败后会自动撤回。"""

GROUP_QR_WARNING = (
    "\n\n群聊中扫码请注意：二维码等同于登录凭证，不要转发给他人。"
    "谁先扫码，TA 的 B 站账号就会绑定到发起指令的这个人名下。"
)

NO_ACCOUNT_TEXT = "你还没有绑定 FGO 账号。发送 `fgo登录` 扫码绑定国服账号（安卓 B 服 / 苹果服）。"
NO_SNAPSHOT_TEXT = "当前账号还没有账号数据。发送 `fgo同步` 登录游戏拉取。"
NO_RECORDS_TEXT = "当前账号还没有抽卡记录。发送 `fgo同步` 从游戏内召唤履历拉取，或用 `fgo导入` 手动添加。"
FOREIGN_SERVER_TEXT = (
    "暂只支持 FGO 国服。请选择安卓 B 服或苹果服：`fgo登录 安卓` / `fgo登录 苹果`"
    "（可加备注名，如 `fgo登录 主号 苹果`）。"
)


class AccountChanged(Exception):
    """The selected profile was deleted or rebound while the command was waiting."""


def _guard_storage(handler):
    @wraps(handler)
    async def guarded(self, event):
        try:
            async for result in handler(self, event):
                yield result
        except AccountChanged:
            yield event.plain_result("账号已发生变化，请用 `fgo账号` 核对后重试。")
        except OSError as exc:
            logger.error("本地数据读写失败 (%s): %s", handler.__name__, type(exc).__name__)
            yield event.plain_result("操作未完成，请联系管理员检查本地存储文件和权限后重试。")

    return guarded


class HasFileFilter(CustomFilter):
    """Pass only when the message carries a file attachment."""

    def filter(self, event: AstrMessageEvent, cfg: Any) -> bool:
        try:
            return any(isinstance(segment, File) for segment in (event.get_messages() or []))
        except Exception:  # noqa: BLE001
            return False


@register(PLUGIN_NAME, "zetros", "FGO 迦勒底档案室：抽卡记录、账号快照与卡池日程", PLUGIN_VERSION)
class ChaldeaPlugin(Star):
    """FGO 国服 accounts bound by B 站 QR login: gacha records, account data and the banner schedule."""

    def __init__(self, context: Context, config: AstrBotConfig | None = None) -> None:
        super().__init__(context)
        self.config: dict[str, Any] = config if config is not None else {}
        self.store = Store()
        self.gacha_store = GachaStore()
        self.snapshot_store = SnapshotStore()
        self.credential_store = CredentialStore()
        self._game_data_store: GameDataStore | None = None
        self._data_lock = asyncio.Lock()
        self._resources_dir = Path(__file__).parent / "resources"
        self._renderer: Renderer | None = None
        self._http: httpx.AsyncClient | None = None
        self._bili_auth: BiliAuth | None = None
        self._fgo_client: FgoClient | None = None
        self._owner_locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
        self._preparing_logins: set[str] = set()
        # sender -> running QR login poller
        self._login_tasks_by_user: dict[str, asyncio.Task[None]] = {}
        self._login_tasks: set[asyncio.Task[None]] = set()
        # poller -> (chat event, QR message id, recall marker) so shutdown can recall QRs itself
        self._login_qrs: dict[asyncio.Task[None], tuple[AstrMessageEvent, int | None, dict[str, bool]]] = {}
        # sender -> (expires_at, local_path, file_name, downloaded_by_bot)
        self._pending_files: dict[str, tuple[float, str, str, bool]] = {}
        self._bg_tasks: set[asyncio.Task[Any]] = set()

    async def initialize(self) -> None:
        """Load the bundled CN game data and refresh it in the background when stale."""
        task = asyncio.create_task(self._warmup())
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    async def _warmup(self) -> None:
        try:
            store = await self._data_store()
            await store.load()
            store.schedule_refresh()
        except Exception as exc:  # noqa: BLE001
            logger.warning("加载游戏数据失败: %s", exc)

    async def terminate(self) -> None:
        """Cancel background work and release the HTTP pools."""
        self._preparing_logins.clear()
        for task in list(self._bg_tasks):
            task.cancel()
        if self._bg_tasks:
            try:
                await asyncio.wait_for(
                    asyncio.gather(*self._bg_tasks, return_exceptions=True), timeout=3.0
                )
            except asyncio.TimeoutError:
                logger.debug("等待后台任务退出超时")
        self._bg_tasks.clear()
        await self._stop_logins(list(self._login_tasks))
        self._login_tasks.clear()
        self._login_tasks_by_user.clear()
        self._login_qrs.clear()
        self._discard_pending_files()
        if self._renderer is not None:
            await self._renderer.close()
            self._renderer = None
        if self._game_data_store is not None:
            await self._game_data_store.close()
            self._game_data_store = None
        for closer in (self._http, self._bili_auth, self._fgo_client):
            if closer is not None:
                try:
                    await closer.aclose()
                except Exception as exc:  # noqa: BLE001
                    logger.debug("关闭 HTTP 客户端失败: %s", exc)
        self._http = None
        self._bili_auth = None
        self._fgo_client = None

    # ── shared helpers ────────────────────────────────────────────────────

    async def _data_store(self) -> GameDataStore:
        """The 国服 game data store (bundled snapshot, refreshed from Atlas Academy in the background)."""
        async with self._data_lock:
            if self._game_data_store is None:
                ttl_hours = max(1, int(self.config.get("gamedata_ttl", 24) or 24))
                self._game_data_store = GameDataStore(
                    self._plugin_root() / "gamedata",
                    self._resources_dir / "gamedata",
                    region="cn",
                    ttl=ttl_hours * 3600,
                )
            return self._game_data_store

    async def _game_data(self) -> GameData:
        store = await self._data_store()
        data = await store.load()
        store.schedule_refresh()
        return data

    def _get_auth(self) -> BiliAuth:
        if self._bili_auth is None:
            self._bili_auth = BiliAuth()
        return self._bili_auth

    def _get_client(self) -> FgoClient:
        if self._fgo_client is None:
            self._fgo_client = FgoClient()
        return self._fgo_client

    def _plugin_root(self) -> Path:
        return Path(get_astrbot_plugin_data_path()) / PLUGIN_NAME

    def _max_accounts(self) -> int:
        try:
            return max(0, int(self.config.get("max_accounts", 5) or 0))
        except (TypeError, ValueError):
            return 5

    @staticmethod
    def _cmd(event: AstrMessageEvent) -> str:
        parts = (event.message_str or "").strip().split(maxsplit=1)
        return parts[0].lstrip(WAKE_PREFIXES).casefold() if parts else ""

    @staticmethod
    def _args(event: AstrMessageEvent) -> list[str]:
        return ChaldeaPlugin._rest(event).split()

    @classmethod
    def _page(cls, event: AstrMessageEvent) -> int:
        return split_page(cls._args(event))[0]

    @staticmethod
    def _rest(event: AstrMessageEvent) -> str:
        parts = (event.message_str or "").strip().split(maxsplit=1)
        return parts[1].strip() if len(parts) > 1 else ""

    @staticmethod
    def _attached_files(event: AstrMessageEvent) -> list[File]:
        return [
            segment
            for segment in (event.get_messages() or [])
            if isinstance(segment, File)
        ]

    async def _resolve_account(
        self, event: AstrMessageEvent
    ) -> tuple[dict[str, Any] | None, str]:
        """Return ``(active_account, error_text)`` for the sender."""
        sender = event.get_sender_id()
        await self.store.touch_umo(sender, event.unified_msg_origin)
        user = await self.store.get_user(sender)
        if not user or not user.get("accounts"):
            return None, NO_ACCOUNT_TEXT
        primary = str(user.get("primary_key") or "")
        account = next(
            (entry for entry in user["accounts"] if entry.get("key") == primary),
            user["accounts"][0],
        )
        return account, ""

    async def _card_account(self, event: AstrMessageEvent, account: dict[str, Any]) -> dict[str, Any]:
        """``account`` with the name the cards show: the in-game 御主名 and the QQ number it is bound to.

        An account that was never synced has no 御主名 yet. Its card then falls back to the
        QQ nickname, followed by the account's own name (备注名) while the same person has
        several accounts, since nothing else would tell those cards apart.
        """
        master = str(account.get("master") or "").strip()
        label = owner_label(master or event.get_sender_name(), event.get_sender_id())
        if not master and account.get("name"):
            user = await self.store.get_user(event.get_sender_id())
            if len((user or {}).get("accounts") or []) > 1:
                label = f"{label} · {account['name']}"
        return {**account, "name": label}

    def _ensure_renderer(self) -> Renderer:
        if self._renderer is None:
            self._renderer = Renderer(
                self._resources_dir,
                self._plugin_root() / "render_cache",
                int(self.config.get("render_timeout", 30000) or 30000),
                endpoint=self.config.get("t2i_endpoint"),
            )
        return self._renderer

    async def _reply_card(
        self,
        event: AstrMessageEvent,
        template: str,
        ctx: dict[str, Any],
        fallback_text_fn: Any,
    ) -> Any:
        try:
            image = await self._ensure_renderer().render_html(
                template, ctx, viewport_width=CARD_WIDTH
            )
        except OSError as exc:
            logger.warning("无法访问图片缓存 (%s)", type(exc).__name__)
            image = None
        if image is None:
            logger.warning("模板 %s 渲染失败，已回退文本输出", template)
            return event.plain_result(fallback_text_fn(ctx))
        return event.chain_result([Image.fromFileSystem(str(image))])

    def _get_http(self) -> httpx.AsyncClient:
        if self._http is None:
            # IP-pinned imports must not reuse TLS connections between different hosts.
            self._http = httpx.AsyncClient(
                timeout=30.0, trust_env=False, limits=httpx.Limits(max_keepalive_connections=0)
            )
        return self._http

    def _discard_pending_files(self, sender: str | None = None) -> None:
        """Drop pending files (all, or one sender's) and delete the copies the bot downloaded."""
        for key in list(self._pending_files) if sender is None else [sender]:
            pending = self._pending_files.pop(key, None)
            if pending and pending[3]:
                self._delete_file(pending[1])

    @staticmethod
    def _delete_file(path: str) -> None:
        try:
            Path(path).unlink(missing_ok=True)
        except OSError:
            pass

    async def _read_source(
        self, event: AstrMessageEvent, payload: str
    ) -> tuple[str | None, str]:
        """Text of the import source: attached file, URL, pasted text, or pending file."""
        for segment in self._attached_files(event):
            return await self._read_file_segment(segment)
        text = (payload or "").strip()
        if text.casefold().startswith(URL_SCHEMES):
            return await download(self._get_http(), text)
        if text:
            if len(text.encode("utf-8")) > MAX_SOURCE_BYTES:
                return None, "内容过长，请改用文件导入。"
            return text, ""
        sender = event.get_sender_id()
        for key, pending in list(self._pending_files.items()):
            if pending[0] <= time.time():
                self._discard_pending_files(key)
        pending = self._pending_files.get(sender)
        if pending:
            self._pending_files.pop(sender, None)
            try:
                return await asyncio.to_thread(read_local_file, pending[1])
            finally:
                if pending[3]:
                    self._delete_file(pending[1])
        return None, ""

    async def _read_file_segment(self, segment: File) -> tuple[str | None, str]:
        downloaded = not segment.file_
        try:
            path = await segment.get_file()
        except Exception as exc:  # noqa: BLE001
            logger.warning("获取文件失败 (%s)", type(exc).__name__)
            return None, "获取文件失败，请重新发送文件。"
        if not path:
            return None, "无法读取文件内容。"
        try:
            return await asyncio.to_thread(read_local_file, path)
        finally:
            # Downloads land in AstrBot's temp dir; account data should not linger there.
            if downloaded:
                self._delete_file(path)

    # ── help ──────────────────────────────────────────────────────────────

    @filter.command("fgo帮助", alias={"fgo"})
    async def show_help(self, event: AstrMessageEvent):
        """Show the command overview card."""
        yield await self._reply_card(
            event, "help/help.html", build_help_context(self._page(event)), help_text
        )

    # ── accounts ──────────────────────────────────────────────────────────

    @filter.command("fgo账号")
    @_guard_storage
    async def list_accounts(self, event: AstrMessageEvent):
        """List bound FGO accounts with their snapshot/record status."""
        user = await self.store.get_user(event.get_sender_id())
        if not user or not user.get("accounts"):
            yield event.plain_result(NO_ACCOUNT_TEXT)
            return
        owner = event.get_sender_id()
        status: dict[str, dict[str, Any]] = {}
        for account in user["accounts"]:
            key = account["key"]
            snapshot = await self.snapshot_store.get(owner, key)
            records = await self.gacha_store.get(owner, key)
            status[key] = {
                "snapshot_at": int((snapshot or {}).get("captured_at") or 0),
                "records": len(records.get("records") or []),
            }
        yield event.plain_result(account_list_text(user, status))

    @filter.command("fgo登录", alias={"fgo绑定", "fgo绑定账号", "fgo扫码登录"})
    @_guard_storage
    async def login(self, event: AstrMessageEvent):
        """Bind a 国服 account by scanning a B 站 login QR code: ``fgo登录 [名称] [安卓/苹果]``."""
        tokens = self._args(event)
        server, name_parts = "", []
        for token in tokens:
            matched = server_of(token)
            if matched and not server:
                server = matched
            else:
                name_parts.append(token)
        if any("服" in token for token in name_parts):
            yield event.plain_result(FOREIGN_SERVER_TEXT)
            return
        server = server or DEFAULT_SERVER
        name = " ".join(name_parts)[:24]

        sender = event.get_sender_id()
        await self.store.touch_umo(sender, event.unified_msg_origin)
        if sender in self._preparing_logins:
            yield event.plain_result("正在获取登录二维码，请稍候。")
            return
        active = self._preparing_logins | self._login_tasks_by_user.keys()
        if sender not in active and len(active) >= MAX_PENDING_LOGINS:
            yield event.plain_result("当前扫码登录的会话较多，请稍后再试。")
            return
        # Reserve the slot before the first network await, including the QR delivery.
        self._preparing_logins.add(sender)
        try:
            reply = await self._start_login(event, sender, server, name)
        finally:
            self._preparing_logins.discard(sender)
        if reply is not None:
            yield reply

    async def _start_login(self, event: AstrMessageEvent, sender: str, server: str, name: str):
        old_task = self._login_tasks_by_user.get(sender)
        if old_task is not None:
            await self._stop_logins([old_task])
        if sender not in self._preparing_logins:
            return None
        try:
            qr = await self._get_auth().create_qr()
        except BiliAuthError as exc:
            return event.plain_result(f"获取二维码失败：{exc}")
        if sender not in self._preparing_logins:
            return None
        try:
            png = self._qr_png(qr["url"])
        except Exception as exc:  # noqa: BLE001
            logger.warning("生成登录二维码失败: %s", exc)
            return event.plain_result("生成二维码失败，请稍后重试。")

        prompt = QR_PROMPT + ("" if event.is_private_chat() else GROUP_QR_WARNING)
        sent, message_id = await self._send_qr_raw(event, png, prompt)
        if sender not in self._preparing_logins:
            await self._recall(event, message_id)
            return None

        marker = {"recalled": False}
        task = asyncio.create_task(
            self._poll_login(
                sender, qr["ticket"], server, name, event.unified_msg_origin, event, message_id, marker
            )
        )
        self._login_tasks.add(task)
        self._login_tasks_by_user[sender] = task
        self._login_qrs[task] = (event, message_id, marker)
        task.add_done_callback(self._drop_login_task)
        if sent:
            event.stop_event()
            return None
        return event.chain_result([Plain(prompt), Image.fromBytes(png)])

    async def _stop_logins(self, tasks: list[asyncio.Task[None]]) -> None:
        """Cancel and recall on both QR replacement and plugin shutdown."""
        if not tasks:
            return
        # Pollers remove their QR from the mapping when they finish.
        pending = [self._login_qrs[task] for task in tasks if task in self._login_qrs]
        for task in tasks:
            task.cancel()
        try:
            await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), timeout=3.0)
        except asyncio.TimeoutError:
            logger.debug("等待扫码登录任务退出超时")
        for event, message_id, marker in pending:
            # A poller cancelled before it first ran never reached its own recall.
            if not marker["recalled"]:
                marker["recalled"] = True
                await self._recall(event, message_id)

    def _drop_login_task(self, task: asyncio.Task[None]) -> None:
        self._login_tasks.discard(task)
        self._login_qrs.pop(task, None)
        for sender, running in list(self._login_tasks_by_user.items()):
            if running is task:
                del self._login_tasks_by_user[sender]

    async def _poll_login(
        self,
        sender: str,
        ticket: str,
        server: str,
        name: str,
        umo: str,
        event: AstrMessageEvent,
        message_id: int | None,
        marker: dict[str, bool] | None = None,
    ) -> None:
        """Wait for the scan, then bind the account and report into the chat that asked."""
        deadline = time.time() + QR_TIMEOUT
        transient_errors = 0
        try:
            while time.time() < deadline:
                await asyncio.sleep(QR_POLL_INTERVAL)
                try:
                    state, auth = await self._get_auth().poll(ticket)
                    transient_errors = 0
                except BiliAuthError as exc:
                    transient_errors += 1
                    if transient_errors >= 3:
                        await self._notify(umo, f"扫码登录失败：{exc}")
                        return
                    continue
                if state == STATE_AUTHORIZED:
                    await self._notify(umo, "授权成功，正在登录游戏并拉取数据，请稍候…")
                    await self._notify(umo, await self._complete_login(sender, auth, server, name, umo))
                    return
                if state == STATE_EXPIRED:
                    break
            await self._notify(umo, "二维码已过期，请重新发送 `fgo登录`。")
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.exception("扫码登录流程异常")
            await self._notify(umo, f"登录失败：{type(exc).__name__}，请重新发送 `fgo登录`。")
        finally:
            if marker is not None:
                marker["recalled"] = True
            await self._recall(event, message_id)

    async def _complete_login(
        self, owner: str, auth: dict[str, Any], server: str, name: str, umo: str
    ) -> str:
        """Store the new credential, attach it to an account profile and run the first sync."""
        async with self._owner_lock(owner):
            return await self._bind_and_sync(owner, auth, server, name, umo)

    async def _bind_and_sync(
        self, owner: str, auth: dict[str, Any], server: str, name: str, umo: str
    ) -> str:
        try:
            credential = build_credential(auth, server=server)
        except ValueError as exc:
            return f"授权结果不可用（{exc}），请重新发送 `fgo登录`。"
        user = await self.store.get_user(owner)
        account = self.store.find_bound(user, credential["uid"], server)
        if account is not None:
            # same B 站 account scanned again: keep the device id so the game sees one device
            previous = await self.credential_store.get(owner, account["key"])
            if previous and previous.get("device_id"):
                credential["device_id"] = previous["device_id"]
        else:
            # a profile left over from before scan login existed is reused
            spare = self.store.unbound(user)
            account = spare[0] if spare else None
            if account is None:
                account, error = await self.store.add_account(
                    owner,
                    name=name,
                    server=server,
                    bili_uid=credential["uid"],
                    bili_name=credential["uname"],
                    umo=umo,
                    max_accounts=self._max_accounts(),
                )
                if account is None:
                    return error
        account = await self.store.bind_account(
            owner,
            account["key"],
            server=server,
            bili_uid=credential["uid"],
            bili_name=credential["uname"],
        ) or account
        if name:
            account = await self.store.update_account(owner, account["key"], name=name) or account
        await self.credential_store.put(owner, account["key"], credential)
        await self.store.set_primary(owner, account["key"])
        return await self._sync_locked(owner, account)

    def _owner_lock(self, owner: str) -> asyncio.Lock:
        # Binding, switching credentials, deleting and syncing share one user's files.
        return self._owner_locks.setdefault(owner, asyncio.Lock())

    @asynccontextmanager
    async def _account_write(self, owner: str, account: dict[str, Any]):
        async with self._owner_lock(owner):
            user = await self.store.get_user(owner)
            identity = ("key", "profile_id", "server", "bili_uid")
            for current in (user or {}).get("accounts", []):
                if all(current.get(k) == account.get(k) for k in identity):
                    yield current
                    return
            raise AccountChanged

    async def _sync_and_report(self, owner: str, account: dict[str, Any]) -> str:
        async with self._account_write(owner, account) as current:
            return await self._sync_locked(owner, current)

    async def _sync_locked(self, owner: str, account: dict[str, Any]) -> str:
        credential = await self.credential_store.get(owner, account["key"])
        if not credential:
            return "该账号还没有扫码登录，发送 `fgo登录` 绑定。"
        if (credential["uid"], credential["server"]) != (account["bili_uid"], account["server"]):
            return "登录凭据与账号不匹配，请重新扫码登录。"
        game_data = await self._game_data()
        if game_data.is_empty():
            return "游戏数据尚未就绪，请稍后发送 `fgo同步`。"
        client = self._get_client()
        await client.refresh_app_version()

        async def put_snapshot(snapshot: dict[str, Any]) -> None:
            await self.snapshot_store.put(owner, account["key"], snapshot)

        try:
            result = await sync_account(
                client,
                credential,
                game_data,
                put_snapshot=put_snapshot,
                gacha_store=self.gacha_store,
                owner=owner,
                account_key=account["key"],
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("同步账号数据失败")
            return f"同步失败：{type(exc).__name__}，请稍后发送 `fgo同步` 重试。"
        if result.logged_in:
            await self.credential_store.touch(owner, account["key"], last_login_at=int(time.time()))
            # which tables the game sent and how many rows each has (names and counts only)
            logger.info(
                "toplogin 响应表（行数）: %s",
                " ".join(f"{name}={size}" for name, size in sorted(result.tables.items())),
            )
            await self.store.update_account(
                owner,
                account["key"],
                master=result.master_name,
                uid=result.friend_code or account.get("uid", ""),
            )
        return sync_summary_text(result, account_name=str(account.get("name") or ""))

    @filter.command("fgo同步", alias={"fgo刷新", "fgo同步记录"})
    @_guard_storage
    async def sync_now(self, event: AstrMessageEvent):
        """Log into the game again and refresh account data and the summon history."""
        account, error = await self._resolve_account(event)
        if account is None:
            yield event.plain_result(error)
            return
        if not account.get("server"):
            yield event.plain_result("当前账号还没有扫码登录，发送 `fgo登录` 绑定后即可同步。")
            return
        yield event.plain_result("正在登录游戏同步账号数据与召唤履历，请稍候（首次同步可能需要 1~2 分钟）...")
        yield event.plain_result(await self._sync_and_report(event.get_sender_id(), account))

    @staticmethod
    def _qr_png(data: str) -> bytes:
        import qrcode

        qr = qrcode.QRCode(box_size=10, border=4)
        qr.add_data(data)
        qr.make(fit=True)
        buffer = io.BytesIO()
        qr.make_image(fill_color="black", back_color="white").save(buffer, format="PNG")
        return buffer.getvalue()

    async def _send_qr_raw(
        self, event: AstrMessageEvent, png: bytes, prompt: str
    ) -> tuple[bool, int | None]:
        """Send the QR through the OneBot API to get a message id for recalling it later."""
        try:
            if event.get_platform_name() != "aiocqhttp":
                return False, None
            payload = [
                {"type": "image", "data": {"file": f"base64://{base64.b64encode(png).decode()}"}},
                {"type": "text", "data": {"text": prompt}},
            ]
            group_id = event.get_group_id()
            if group_id:
                result = await event.bot.send_group_msg(group_id=int(group_id), message=payload)
            else:
                result = await event.bot.send_private_msg(
                    user_id=int(event.get_sender_id()), message=payload
                )
            raw_id = result.get("message_id") if isinstance(result, dict) else None
            msg_id = int(raw_id) if raw_id not in (None, "") else None
            return True, msg_id
        except Exception as exc:  # noqa: BLE001
            logger.warning("发送二维码失败，改用普通消息: %s", exc)
        return False, None

    async def _recall(self, event: AstrMessageEvent, message_id: int | None) -> None:
        if not message_id or event.get_platform_name() != "aiocqhttp":
            return
        try:
            await event.bot.delete_msg(message_id=message_id)
        except Exception as exc:  # noqa: BLE001
            logger.debug("撤回二维码失败 (%s): %s", message_id, exc)

    async def _notify(self, umo: str, text: str) -> None:
        try:
            await self.context.send_message(umo, MessageChain([Plain(text)]))
        except Exception as exc:  # noqa: BLE001
            logger.warning("发送消息失败 (%s): %s", umo, exc)

    async def _indexed_account(
        self, event: AstrMessageEvent
    ) -> tuple[dict[str, Any] | None, str]:
        """Resolve a one-based position in the sender's account list."""
        args = self._args(event)
        user = await self.store.get_user(event.get_sender_id())
        if not user or not user.get("accounts"):
            return None, NO_ACCOUNT_TEXT
        index = self._parse_index(args[0] if args else "")
        if index is None or not 0 <= index < len(user["accounts"]):
            return None, f"序号无效。发送 `fgo账号` 查看序号（1-{len(user['accounts'])}）。"
        return user["accounts"][index], ""

    @filter.command("fgo切换账号")
    @_guard_storage
    async def switch_account(self, event: AstrMessageEvent):
        """Switch the active account by its list index."""
        target, error = await self._indexed_account(event)
        if target is None:
            yield event.plain_result(error)
            return
        owner = event.get_sender_id()
        async with self._account_write(owner, target) as current:
            await self.store.set_primary(owner, current["key"])
        yield event.plain_result(
            f"已切换到 {current.get('name') or '未命名'}（{self._account_server_text(current)}）。"
        )

    @filter.command("fgo删除账号")
    @_guard_storage
    async def delete_account(self, event: AstrMessageEvent):
        """Delete an account profile together with its login credential, snapshot and gacha records."""
        target, error = await self._indexed_account(event)
        if target is None:
            yield event.plain_result(error)
            return
        owner = event.get_sender_id()
        async with self._account_write(owner, target):
            await self.credential_store.delete(owner, target["key"])
            await self.gacha_store.clear(owner, target["key"])
            await self.snapshot_store.clear(owner, target["key"])
            await self.store.remove_account(owner, target["key"])
        yield event.plain_result(
            f"已删除 {target.get('name') or '未命名'}、其登录凭据及本地数据。"
        )

    @staticmethod
    def _account_server_text(account: dict[str, Any]) -> str:
        return server_label(account.get("server")) if account.get("server") else "未登录"

    @staticmethod
    def _no_snapshot_text(account: dict[str, Any]) -> str:
        """Hint shown when an account has no data yet: scan first, or sync after binding."""
        if not account.get("server"):
            return "当前账号还没有扫码登录。发送 `fgo登录` 扫码绑定后会自动拉取账号数据。"
        return NO_SNAPSHOT_TEXT

    @filter.command("fgo改名")
    @_guard_storage
    async def rename_account(self, event: AstrMessageEvent):
        """Rename the active account profile."""
        name = self._rest(event).strip()
        if not name:
            yield event.plain_result("用法：`fgo改名 新名称`")
            return
        account, error = await self._resolve_account(event)
        if account is None:
            yield event.plain_result(error)
            return
        owner = event.get_sender_id()
        async with self._account_write(owner, account):
            await self.store.update_account(owner, account["key"], name=name)
        yield event.plain_result(f"当前账号已改名为 {name[:24]}。")

    @filter.command("fgo资源")
    @_guard_storage
    async def resources(self, event: AstrMessageEvent):
        """Resources of the last sync: ``fgo资源``; a manual note: ``fgo资源 圣晶石 1200 呼符 30``."""
        account, error = await self._resolve_account(event)
        if account is None:
            yield event.plain_result(error)
            return
        owner = event.get_sender_id()
        patch = parse_resource_args(self._args(event))
        if patch:
            async with self._account_write(owner, account):
                account = await self.store.update_resources(owner, account["key"], patch) or account
        snapshot = await self.snapshot_store.get(owner, account["key"])
        yield event.plain_result(
            resources_text(account, snapshot, missing=self._no_snapshot_text(account))
        )

    @staticmethod
    def _parse_index(raw: str) -> int | None:
        try:
            value = int(str(raw).strip())
        except (TypeError, ValueError):
            return None
        return value - 1 if value >= 1 else None

    @filter.custom_filter(HasFileFilter)
    async def capture_file(self, event: AstrMessageEvent):
        """Remember the last JSON file sent by a user so ``fgo导入`` can pick it up."""
        if self._cmd(event).startswith("fgo"):
            return
        minutes = max(1, int(self.config.get("pending_file_minutes", DEFAULT_PENDING_FILE_MINUTES) or DEFAULT_PENDING_FILE_MINUTES))
        for segment in self._attached_files(event):
            name = str(segment.name or "")
            if not name.casefold().endswith((".json", ".txt")):
                continue
            downloaded = not segment.file_
            try:
                path = await segment.get_file()
            except Exception as exc:  # noqa: BLE001
                logger.warning("接收文件失败 (%s)", type(exc).__name__)
                continue
            if not path:
                continue
            # a newer file from the same sender replaces the previous one
            self._discard_pending_files(event.get_sender_id())
            self._pending_files[event.get_sender_id()] = (time.time() + minutes * 60, path, name, downloaded)
            if event.is_private_chat():
                yield event.plain_result(
                    f"已收到 {name}。发送 `fgo导入` 导入抽卡记录，{minutes} 分钟内有效。"
                )
            return

    @filter.command("fgo信息", alias={"fgo账号信息"})
    @_guard_storage
    async def show_info(self, event: AstrMessageEvent):
        """Master overview from the last synced account data."""
        account, error = await self._resolve_account(event)
        if account is None:
            yield event.plain_result(error)
            return
        snapshot = await self.snapshot_store.get(event.get_sender_id(), account["key"])
        if not snapshot:
            yield event.plain_result(self._no_snapshot_text(account))
            return
        # the card's title is the 御主名 already, so only the QQ number is added here
        ctx = build_account_context(
            {**account, "name": f"QQ {event.get_sender_id()}"},
            snapshot,
            now=int(time.time()),
            show_bilibili=event.is_private_chat()
            or bool(self.config.get("show_bilibili_in_group", False)),
        )
        yield await self._reply_card(event, "account/account.html", ctx, account_text)

    @filter.command("fgo从者箱", alias={"fgo从者列表", "fgo箱子"})
    @_guard_storage
    async def show_box(self, event: AstrMessageEvent):
        """Servant box of the synced account data, with optional filters and paging."""
        account, error = await self._resolve_account(event)
        if account is None:
            yield event.plain_result(error)
            return
        snapshot = await self.snapshot_store.get(event.get_sender_id(), account["key"])
        if not snapshot:
            yield event.plain_result(self._no_snapshot_text(account))
            return
        game_data = await self._game_data()
        min_rarity, class_key, keyword, page = parse_box_filters(self._args(event))
        ctx = build_box_context(
            snapshot,
            game_data,
            min_rarity=min_rarity,
            class_key=class_key,
            keyword=keyword,
            page=page,
        )
        yield await self._reply_card(event, "box/box.html", ctx, box_text)

    @filter.command("fgo素材", alias={"fgo库存", "fgo材料"})
    @_guard_storage
    async def show_inventory(self, event: AstrMessageEvent):
        """Materials and pieces held in the synced account data."""
        account, error = await self._resolve_account(event)
        if account is None:
            yield event.plain_result(error)
            return
        snapshot = await self.snapshot_store.get(event.get_sender_id(), account["key"])
        if not snapshot:
            yield event.plain_result(self._no_snapshot_text(account))
            return
        game_data = await self._game_data()
        page, filters = split_page(self._args(event))
        category = _inventory_category(filters[-1]) if filters else ""
        ctx = build_inventory_context(snapshot, game_data, category=category, page=page)
        yield await self._reply_card(event, "inventory/inventory.html", ctx, inventory_text)

    @filter.command("fgo卡池统计")
    @_guard_storage
    async def show_gacha_counts(self, event: AstrMessageEvent):
        """Per-banner summon counters recorded by the game, with the ★5 servants each banner gave."""
        account, error = await self._resolve_account(event)
        if account is None:
            yield event.plain_result(error)
            return
        snapshot = await self.snapshot_store.get(event.get_sender_id(), account["key"])
        if not snapshot:
            yield event.plain_result(self._no_snapshot_text(account))
            return
        records, game_data = await self._load_records(event, account)
        page, tokens = split_page(self._args(event))
        assigned = await asyncio.to_thread(assign_banners, records, game_data)
        ctx = build_gacha_counts_context(
            snapshot, game_data, page=page, most="最多" in tokens, records=assigned
        )
        yield await self._reply_card(
            event, "gacha-counts/gacha-counts.html", ctx, gacha_counts_text
        )

    # ── gacha records ─────────────────────────────────────────────────────

    @filter.command("fgo导入", alias={"fgo导入记录", "fgo记录导入"})
    @_guard_storage
    async def import_records(self, event: AstrMessageEvent):
        """Import summons: text lines, JSON, a URL, or a file sent beforehand."""
        account, error = await self._resolve_account(event)
        if account is None:
            yield event.plain_result(error)
            return
        text, error = await self._read_source(event, self._rest(event))
        if error:
            yield event.plain_result(error)
            return
        if text is None:
            yield event.plain_result(
                "用法：`fgo导入` 后接记录文本 / JSON，或先把记录文件发给机器人再发本指令。\n"
                "文本示例（时间与 @卡池 写一次即可作用于后续行）：\n"
                "2026-11-24 21:30 @5003754\n★5 阿尔托莉雅·卡斯特\n★4 万华镜 x2\n★3 龙脉"
            )
            return
        game_data = await self._game_data()
        try:
            parsed = await asyncio.to_thread(parse_import_text, text, game_data)
        except (ValueError, TypeError, OverflowError, RecursionError):
            yield event.plain_result("记录格式无效，请检查文件内容和数值范围。")
            return
        if isinstance(parsed, str):
            yield event.plain_result(parsed)
            return
        if not parsed.records:
            lines = ["没有解析出任何记录。"]
            lines.extend(f"· {item}" for item in parsed.errors[:6])
            yield event.plain_result("\n".join(lines))
            return
        owner = event.get_sender_id()
        async with self._account_write(owner, account):
            added, total = await self.gacha_store.merge(owner, account["key"], parsed.records)
        yield event.plain_result(summarize_import(parsed, added=added, total=total))

    async def _load_records(
        self, event: AstrMessageEvent, account: dict[str, Any]
    ) -> tuple[list[dict[str, Any]], GameData]:
        data = await self.gacha_store.get(event.get_sender_id(), account["key"])
        game_data = await self._game_data()
        return data.get("records") or [], game_data

    @staticmethod
    def _game_pulls(
        snapshot: dict[str, Any] | None, banner_id: int
    ) -> int | None:
        """Summon count the game itself recorded for ``banner_id`` (from the snapshot)."""
        if not banner_id:
            return None
        for entry in (snapshot or {}).get("gacha_counts") or []:
            if int(entry.get("gacha_id") or 0) == int(banner_id):
                return int(entry.get("num") or 0)
        return None

    async def _analyze_for(
        self, event: AstrMessageEvent, account: dict[str, Any]
    ) -> tuple[dict[str, Any], GameData] | None:
        """Analyze the active account's records, or ``None`` when there are none."""
        records, game_data = await self._load_records(event, account)
        if not records:
            return None
        return (
            await asyncio.to_thread(
                analyze,
                records,
                game_data,
                target_banner_id=int(account.get("target_banner") or 0),
            ),
            game_data,
        )

    @filter.command("fgo抽卡", alias={"fgo抽卡分析", "fgo统计"})
    @_guard_storage
    async def show_analysis(self, event: AstrMessageEvent):
        """Gacha analysis: whole-account totals, per-banner stats, 5★ history and 确定召唤 progress.

        With synced account data the summons older than the in-game history are counted too,
        and each banner's 确定召唤 count is the game's own.
        """
        account, error = await self._resolve_account(event)
        if account is None:
            yield event.plain_result(error)
            return
        analyzed = await self._analyze_for(event, account)
        if analyzed is None:
            yield event.plain_result(NO_RECORDS_TEXT)
            return
        result, game_data = analyzed
        target_id = int((result.get("target") or {}).get("banner_id") or 0)
        snapshot = await self.snapshot_store.get(event.get_sender_id(), account["key"])
        ctx = build_analysis_context(
            result,
            await self._card_account(event, account),
            game_data,
            game_pulls=self._game_pulls(snapshot, target_id),
            snapshot=snapshot,
        )
        yield await self._reply_card(event, "gacha/analysis.html", ctx, analysis_text)

    @filter.command("fgo保底", alias={"fgo确定召唤"})
    @_guard_storage
    async def show_pity(self, event: AstrMessageEvent):
        """确定召唤 (330) progress of the target banner, as the game itself counts it."""
        account, error = await self._resolve_account(event)
        if account is None:
            yield event.plain_result(error)
            return
        analyzed = await self._analyze_for(event, account)
        if analyzed is None:
            yield event.plain_result(NO_RECORDS_TEXT)
            return
        result, game_data = analyzed
        target_id = int((result.get("target") or {}).get("banner_id") or 0)
        snapshot = await self.snapshot_store.get(event.get_sender_id(), account["key"])
        ctx = build_pity_context(
            result,
            await self._card_account(event, account),
            game_pulls=self._game_pulls(snapshot, target_id),
            snapshot=snapshot,
            game_data=game_data,
        )
        yield await self._reply_card(event, "gacha/pity.html", ctx, pity_text)

    @filter.command("fgo目标")
    @_guard_storage
    async def set_target(self, event: AstrMessageEvent):
        """Pin the banner whose 确定召唤 progress is shown: ``fgo目标 5003754`` or part of its name."""
        account, error = await self._resolve_account(event)
        if account is None:
            yield event.plain_result(error)
            return
        query = self._rest(event).strip()
        game_data = await self._game_data()
        if not query:
            current = game_data.banner_by_id(int(account.get("target_banner") or 0))
            yield event.plain_result(
                "当前目标卡池：" + (f"{current.gacha_id} {current.display_name}" if current else "未指定（自动取最近的卡池）")
                + "\n设置：`fgo目标 卡池ID或名称` · 取消：`fgo目标 清除`"
            )
            return
        clear = query in ("清除", "取消", "重置", "0")
        banner = None if clear else game_data.banner_by_id(match_banner(game_data, query))
        if not clear and banner is None:
            yield event.plain_result("没有找到这个卡池。可用 `fgo卡池` 查看当前卡池，或直接输入卡池 ID（如 5003754）。")
            return
        owner = event.get_sender_id()
        async with self._account_write(owner, account):
            await self.store.update_account(owner, account["key"], target_banner=banner.gacha_id if banner else 0)
        if banner is None:
            yield event.plain_result("已清除目标卡池，将自动使用最近的卡池。")
        else:
            yield event.plain_result(f"目标卡池已设为：{banner.gacha_id} {banner.display_name}")

    @filter.command("fgo记录", alias={"fgo抽卡记录", "fgo记录列表"})
    @_guard_storage
    async def show_records(self, event: AstrMessageEvent):
        """Paginated pull-by-pull list, newest first; optional ``N星`` filter.

        With synced account data the ★5 and ★4 servants obtained before the in-game history
        join the list at the date of their first card.
        """
        account, error = await self._resolve_account(event)
        if account is None:
            yield event.plain_result(error)
            return
        records, game_data = await self._load_records(event, account)
        snapshot = await self.snapshot_store.get(event.get_sender_id(), account["key"])
        if not records and not snapshot:
            yield event.plain_result(NO_RECORDS_TEXT)
            return
        page, filters = split_page(self._args(event))
        rarity = next((r for r in map(parse_rarity_token, reversed(filters)) if r is not None), None)
        assigned = await asyncio.to_thread(assign_banners, records, game_data)
        ctx = await asyncio.to_thread(
            build_record_context,
            {"records": assigned}, await self._card_account(event, account), game_data,
            page=page, rarity=rarity, snapshot=snapshot,
        )
        yield await self._reply_card(
            event, "gacha/records.html", ctx, record_text
        )

    @filter.command("fgo五星", alias={"fgo召唤统计"})
    @_guard_storage
    async def show_five(self, event: AstrMessageEvent):
        """5★ (``4星``: ★4+) servants with the copies held and ever obtained, plus summon totals.

        The numbers come from the game's own 图鉴 in the synced account data, so they cover the
        whole account history. Local summon records are only the fallback for account data
        that predates the collection.
        """
        account, error = await self._resolve_account(event)
        if account is None:
            yield event.plain_result(error)
            return
        snapshot = await self.snapshot_store.get(event.get_sender_id(), account["key"])
        records, game_data = await self._load_records(event, account)
        if not snapshot and not records:
            yield event.plain_result(NO_RECORDS_TEXT)
            return
        page, filters = split_page(self._args(event))
        min_rarity = 4 if any(parse_rarity_token(t) == 4 for t in filters) else 5
        ctx = build_five_context(
            {"records": records},
            await self._card_account(event, account),
            game_data,
            page=page,
            snapshot=snapshot,
            min_rarity=min_rarity,
        )
        yield await self._reply_card(event, "gacha/five.html", ctx, five_text)

    @filter.command("fgo走势", alias={"fgo出率走势", "fgo出率曲线", "fgo曲线"})
    @_guard_storage
    async def show_trend(self, event: AstrMessageEvent):
        """Cumulative 5★ servant rate over the account's summons, against the expected 1%.

        The game's counters and servant cards draw the summons older than the in-game history,
        so the curve covers the whole account even before any history was fetched.
        """
        account, error = await self._resolve_account(event)
        if account is None:
            yield event.plain_result(error)
            return
        records, game_data = await self._load_records(event, account)
        snapshot = await self.snapshot_store.get(event.get_sender_id(), account["key"])
        # `fgo走势 本地` leaves the earlier account history out and shows the records alone
        include_history = "本地" not in self._args(event)
        if not records and (not snapshot or not include_history):
            yield event.plain_result(NO_RECORDS_TEXT)
            return
        result = await asyncio.to_thread(analyze, records, game_data)
        ctx = build_trend_context(
            result,
            await self._card_account(event, account),
            game_data,
            snapshot=snapshot,
            include_history=include_history,
        )
        yield await self._reply_card(event, "gacha/trend.html", ctx, trend_text)

    @filter.command("fgo导出", alias={"fgo导出记录"})
    @_guard_storage
    async def export_records(self, event: AstrMessageEvent):
        """Export the account's gacha records as a JSON file."""
        account, error = await self._resolve_account(event)
        if account is None:
            yield event.plain_result(error)
            return
        data = await self.gacha_store.get(event.get_sender_id(), account["key"])
        records = data.get("records") or []
        if not records:
            yield event.plain_result(NO_RECORDS_TEXT)
            return
        export_dir = self._plugin_root() / "exports"
        export_dir.mkdir(parents=True, exist_ok=True)
        self._prune_exports(export_dir)
        stamp = time.strftime("%Y%m%d_%H%M%S")
        target = export_dir / f"fgo_records_{safe_label(account.get('name') or 'account')}_{stamp}_{uuid.uuid4().hex}.json"
        payload = export_payload(account, records)
        await asyncio.to_thread(write_json_private, target, payload)
        yield event.chain_result([File(name=target.name, file=str(target))])

    @staticmethod
    def _prune_exports(export_dir: Path) -> None:
        cutoff = time.time() - EXPORT_MAX_AGE_SECONDS
        for path in export_dir.glob("fgo_records_*.json"):
            try:
                if path.stat().st_mtime < cutoff:
                    path.unlink(missing_ok=True)
            except OSError:
                pass

    @filter.command("fgo清空记录", alias={"fgo抽卡重置"})
    @_guard_storage
    async def clear_records(self, event: AstrMessageEvent):
        """Delete the active account's local gacha records."""
        account, error = await self._resolve_account(event)
        if account is None:
            yield event.plain_result(error)
            return
        owner = event.get_sender_id()
        async with self._account_write(owner, account):
            cleared = await self.gacha_store.clear(owner, account["key"])
        name = account.get("name") or "当前账号"
        if cleared:
            yield event.plain_result(f"已清空 {name} 的本地抽卡记录。")
            return
        yield event.plain_result(f"{name} 暂无本地抽卡记录。")

    @staticmethod
    def _user_omos(user: dict[str, Any]) -> list[str]:
        """Every session a user has used an account command in (plus the first one, kept for old files)."""
        umos = [str(umo) for umo in (user.get("umos") or []) if umo]
        if user.get("umo") and user["umo"] not in umos:
            umos.append(str(user["umo"]))
        return umos

    @classmethod
    def _used_in_group(cls, user: dict[str, Any], group_id: str) -> bool:
        """True when the user has used the plugin in this group at least once."""
        suffix = f":GroupMessage:{group_id}"
        return any(umo.endswith(suffix) for umo in cls._user_omos(user))

    @filter.command("fgo欧非榜", alias={"fgo抽卡榜", "fgo群抽卡榜"})
    @_guard_storage
    async def show_board(self, event: AstrMessageEvent):
        """Luck leaderboard over the synced / imported records of this group (or the caller)."""
        users = await self.store.all_users()
        group_id = event.get_group_id()
        game_data = None
        entries: list[dict[str, Any]] = []
        for owner, user in users.items():
            if not isinstance(user, dict):
                continue
            if group_id:
                if not self._used_in_group(user, group_id):
                    continue
            elif str(owner) != str(event.get_sender_id()):
                continue
            primary = str(user.get("primary_key") or "")
            account = next(
                (entry for entry in user.get("accounts") or [] if entry.get("key") == primary),
                (user.get("accounts") or [None])[0],
            )
            if not account:
                continue
            data = await self.gacha_store.get(owner, account["key"])
            records = data.get("records") or []
            if not records:
                continue
            if game_data is None:
                game_data = await self._game_data()
            summary = await asyncio.to_thread(
                summarize_for_board, account.get("master") or account.get("name") or owner, records, game_data
            )
            if summary:
                entries.append(summary)
        scope = "本群" if group_id else "个人"
        if not entries:
            yield event.plain_result(
                f"{scope}暂无抽卡记录。`fgo登录` 后会自动同步召唤履历，也可以用 `fgo导入` 添加。"
            )
            return
        ctx = build_board_context(entries, scope_label=scope, page=self._page(event))
        yield await self._reply_card(event, "gacha/board.html", ctx, board_text)

    # ── public data ───────────────────────────────────────────────────────

    @filter.command("fgo卡池", alias={"fgo当前卡池", "fgo卡池列表"})
    async def show_banners(self, event: AstrMessageEvent):
        """Banners currently running on the CN server."""
        game_data = await self._game_data()
        if game_data.is_empty():
            yield event.plain_result("游戏数据尚未就绪，请稍后再试。")
            return
        ctx = build_banners_context(game_data, page=self._page(event))
        yield await self._reply_card(event, "banners/banners.html", ctx, banners_text)

    @filter.command("fgo卡池预告", alias={"fgo预告"})
    async def show_upcoming(self, event: AstrMessageEvent):
        """Upcoming banners that already exist in the game data."""
        game_data = await self._game_data()
        if game_data.is_empty():
            yield event.plain_result("游戏数据尚未就绪，请稍后再试。")
            return
        ctx = build_banners_context(game_data, upcoming=True, page=self._page(event))
        yield await self._reply_card(event, "banners/banners.html", ctx, banners_text)

    @filter.command("fgo更新数据")
    async def refresh_data(self, event: AstrMessageEvent):
        """Force a refresh of the Atlas Academy game data."""
        store = await self._data_store()
        yield event.plain_result("正在从 Atlas Academy 刷新游戏数据，可能需要 1~3 分钟...")
        ok = await store.refresh()
        if not ok:
            yield event.plain_result("刷新失败，已继续使用本地数据。请稍后重试。")
            return
        data = store.current
        yield event.plain_result(
            f"游戏数据已更新：从者 {len(data.servants)} · 礼装 {len(data.equips)} · 卡池 {len(data.banners)}"
        )


def _inventory_category(token: str) -> str:
    from .core.cards import CATEGORY_LABELS

    lowered = token.casefold()
    for key, label in CATEGORY_LABELS.items():
        if token == label or lowered == key:
            return key
    if token in ("棋", "银棋", "金像", "棋子"):
        return "piece"
    if "硬币" in token:
        return "coin"
    if "素材" in token or "材料" in token:
        return "material"
    return ""


