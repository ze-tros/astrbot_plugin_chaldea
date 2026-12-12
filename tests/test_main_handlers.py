"""Integration tests for ChaldeaPlugin command handlers driven by fake message events."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
import tempfile
import time
import types
import unittest
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests.framework_stub import ensure_plugin_stubs

ensure_plugin_stubs()


def _load_plugin_module():
    pkg_name = "astrbot_plugin_chaldea"
    if pkg_name not in sys.modules:
        pkg = types.ModuleType(pkg_name)
        pkg.__path__ = [str(ROOT)]
        sys.modules[pkg_name] = pkg
    mod_name = f"{pkg_name}.main"
    if mod_name in sys.modules:
        return sys.modules[mod_name]
    spec = importlib.util.spec_from_file_location(mod_name, ROOT / "main.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


PLUGIN_MOD = _load_plugin_module()
ChaldeaPlugin = PLUGIN_MOD.ChaldeaPlugin

from astrbot.api.message_components import File  # noqa: E402

from astrbot_plugin_chaldea.core.account import parse_toplogin  # noqa: E402
from astrbot_plugin_chaldea.core.bili_auth import (  # noqa: E402
    STATE_AUTHORIZED,
    STATE_EXPIRED,
    STATE_WAITING_SCAN,
)
from astrbot_plugin_chaldea.core.credential_store import CredentialStore  # noqa: E402
from astrbot_plugin_chaldea.core.fgo_cn import FgoError  # noqa: E402
from astrbot_plugin_chaldea.core.gacha import KIND_EQUIP  # noqa: E402
from astrbot_plugin_chaldea.core.gacha_store import (  # noqa: E402
    GachaStore,
    SnapshotStore,
    write_json_private,
)
from astrbot_plugin_chaldea.core.gamedata import GameData  # noqa: E402
from astrbot_plugin_chaldea.core.gamedata_store import (  # noqa: E402
    REFRESH_RETRY_SECONDS,
    GameDataStore,
)
from astrbot_plugin_chaldea.core.store import Store  # noqa: E402
from tests.fixtures import (  # noqa: E402
    CASTORIA_BANNER,
    FILLER_CE,
    GSSR_BANNER,
    HAKUNO_BANNER,
    make_snapshot,
)
from tests.test_account import USER_ID, toplogin_payload  # noqa: E402
from tests.test_collection import history_payload, restored_payload  # noqa: E402


class FakeContext:
    def __init__(self) -> None:
        self.sent: list[tuple[str, object]] = []

    async def send_message(self, umo: str, chain: object) -> None:
        self.sent.append((umo, chain))


class FakeBot:
    """aiocqhttp-style bot object: what the QR message goes through and what gets recalled."""

    def __init__(self) -> None:
        self.sent: list[dict] = []
        self.recalled: list[int] = []

    async def send_group_msg(self, group_id: int, message: list) -> dict:
        self.sent.append({"group_id": group_id, "message": message})
        return {"message_id": 77000 + len(self.sent)}

    async def send_private_msg(self, user_id: int, message: list) -> dict:
        self.sent.append({"user_id": user_id, "message": message})
        return {"message_id": 77000 + len(self.sent)}

    async def delete_msg(self, message_id: int) -> None:
        self.recalled.append(message_id)


AUTH = {"uid": "42", "access_key": "access-key-1", "uname": "B站昵称"}


class FakeAuth:
    """Stands in for BiliAuth: ``create_qr`` + scripted ``poll`` states."""

    def __init__(self, *states: tuple[str, dict]) -> None:
        self.states = list(states) or [(STATE_AUTHORIZED, AUTH)]
        self.created = 0
        self.polls = 0
        self.closed = False

    async def create_qr(self) -> dict:
        self.created += 1
        return {"ticket": "ticket-1", "url": "https://game.bilibili.com/sdk/scanH5/?ticket=ticket-1"}

    async def poll(self, ticket: str) -> tuple[str, dict]:
        index = min(self.polls, len(self.states) - 1)
        self.polls += 1
        return self.states[index]

    async def aclose(self) -> None:
        self.closed = True


class FakeClient:
    """Stands in for FgoClient: hands out a fixed toplogin and per-banner history rows."""

    def __init__(self, root: dict, history: dict | None = None, error: Exception | None = None) -> None:
        self.root = root
        self.history = history or {}
        self.error = error
        self.logins: list[tuple[dict, str]] = []
        self.fetched: list[int] = []
        self.closed = False

    async def refresh_app_version(self) -> str:
        return "2.129.0"

    async def login(self, credential: dict, server: str):
        if self.error is not None:
            raise self.error
        self.logins.append((dict(credential), server))
        return object(), self.root

    async def draw_history(self, session, gacha_id: int) -> list[dict]:
        self.fetched.append(gacha_id)
        rows = self.history.get(gacha_id)
        if isinstance(rows, Exception):
            raise rows
        return rows or []

    async def aclose(self) -> None:
        self.closed = True


def history_rows(gacha_id: int, session_id: int, *pairs: tuple[int, int], created_at: int = 1_800_000) -> list[dict]:
    """召唤履历 rows as the game returns them: one row per distinct item of one summon session."""
    return [
        {
            "userId": USER_ID,
            "gachaId": gacha_id,
            "userGachaHistoryId": session_id,
            "giftType": 1,
            "objectId": object_id,
            "num": num,
            "createdAt": created_at,
        }
        for object_id, num in pairs
    ]


class FakeEvent:
    def __init__(
        self,
        sender_id: str = "10001",
        message_str: str = "",
        umo: str = "aiocqhttp:GroupMessage:99999",
        group_id: str = "99999",
        files: list[object] | None = None,
        platform: str = "",
        sender_name: str = "",
    ) -> None:
        self._sender_id = sender_id
        self._sender_name = sender_name
        self.message_str = message_str
        self.unified_msg_origin = umo
        self._group_id = group_id
        self._files = files or []
        self._platform = platform
        self.bot = FakeBot()
        self.stopped = False
        self.sent: list[object] = []

    def get_platform_name(self) -> str:
        return self._platform

    def get_sender_id(self) -> str:
        return self._sender_id

    def get_sender_name(self) -> str:
        return self._sender_name

    def get_group_id(self) -> str:
        return self._group_id

    def get_messages(self) -> list[object]:
        return list(self._files)

    def is_private_chat(self) -> bool:
        return not bool(self._group_id)

    def stop_event(self) -> None:
        self.stopped = True

    def plain_result(self, text: str) -> dict[str, Any]:
        return {"type": "plain", "text": text}

    def chain_result(self, items: list[object]) -> dict[str, Any]:
        return {"type": "chain", "items": items}

    async def send(self, result: object) -> None:
        self.sent.append(result)


async def _collect(agen) -> list[dict[str, Any]]:
    return [item async for item in agen]


def _texts(results: list[dict[str, Any]]) -> str:
    return "\n".join(str(item.get("text") or "") for item in results)


def _private(sender_id: str = "10001", message_str: str = "", files: list[object] | None = None, platform: str = "") -> FakeEvent:
    return FakeEvent(
        sender_id,
        message_str,
        umo=f"aiocqhttp:FriendMessage:{sender_id}",
        group_id="",
        files=files,
        platform=platform,
    )


async def _scan_login(
    plugin: ChaldeaPlugin, message: str = "fgo登录", sender: str = "10001", group_id: str = "", platform: str = ""
) -> tuple[FakeEvent, list[dict[str, Any]]]:
    """Run ``fgo登录`` and wait for the background poller to finish."""
    event = FakeEvent(
        sender,
        message,
        umo=f"aiocqhttp:GroupMessage:{group_id}" if group_id else f"aiocqhttp:FriendMessage:{sender}",
        group_id=group_id,
        platform=platform,
    )
    results = await _collect(plugin.login(event))
    task = plugin._login_tasks_by_user[sender]
    await asyncio.wait_for(task, timeout=5)
    return event, results


def _notified(plugin: ChaldeaPlugin) -> list[str]:
    """Texts pushed to the session by the background login flow."""
    return ["".join(str(getattr(segment, "text", segment)) for segment in chain) for _umo, chain in plugin.context.sent]


class HandlerTestCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        interval = patch.object(PLUGIN_MOD, "QR_POLL_INTERVAL", 0.01)
        interval.start()
        self.addCleanup(interval.stop)

    def _make_plugin(self, tmpdir: str, config: dict | None = None) -> tuple[ChaldeaPlugin, list[str]]:
        plugin = ChaldeaPlugin(FakeContext(), config=config or {})
        self.addAsyncCleanup(plugin.terminate)
        self._fake_game(plugin)
        root = Path(tmpdir)
        plugin.store = Store(path=root / "accounts.json")
        plugin.gacha_store = GachaStore(root=root)
        plugin.snapshot_store = SnapshotStore(root=root)
        plugin.credential_store = CredentialStore(root=root)
        data = GameData(make_snapshot())

        async def fake_game_data() -> GameData:
            return data

        plugin._game_data = fake_game_data  # type: ignore[method-assign]
        plugin._plugin_root = lambda: root  # type: ignore[method-assign]  exports land in the temp dir
        templates: list[str] = []
        plugin.card_contexts: list[dict[str, Any]] = []  # type: ignore[attr-defined]

        async def fake_reply_card(event, template, ctx, fallback_text_fn, viewport_width: int = 1100):
            templates.append(template)
            plugin.card_contexts.append(ctx)
            return event.plain_result(fallback_text_fn(ctx))

        plugin._reply_card = fake_reply_card  # type: ignore[method-assign]
        return plugin, templates

    async def _run(self, plugin: ChaldeaPlugin, event: FakeEvent, handler_name: str) -> list[dict[str, Any]]:
        return await _collect(getattr(plugin, handler_name)(event))

    _bili_seq = 0

    async def _add_account(self, plugin: ChaldeaPlugin, name: str = "主号", sender: str = "10001", server: str = "android") -> None:
        """A profile that looks like it was bound by scan login (credential included)."""
        HandlerTestCase._bili_seq += 1
        account, error = await plugin.store.add_account(
            sender, name=name, server=server, bili_uid=str(50000 + HandlerTestCase._bili_seq), umo="aiocqhttp:GroupMessage:99999"
        )
        self.assertEqual(error, "")
        await plugin.credential_store.put(
            sender,
            account["key"],
            {"uid": account["bili_uid"], "access_key": f"key-{account['bili_uid']}", "server": server, "device_id": "f" * 32},
        )

    def _fake_game(
        self,
        plugin: ChaldeaPlugin,
        *states: tuple[str, dict],
        history: dict | None = None,
        error: Exception | None = None,
    ) -> tuple[FakeAuth, FakeClient]:
        auth, client = FakeAuth(*states), FakeClient(toplogin_payload(), history, error)
        plugin._bili_auth = auth
        plugin._fgo_client = client
        return auth, client

    async def _import_text(self, plugin: ChaldeaPlugin, text: str, sender: str = "10001") -> list[dict[str, Any]]:
        return await self._run(plugin, FakeEvent(sender, "fgo导入 " + text), "import_records")

    def _write_file(self, tmpdir: str, name: str, content: str) -> File:
        path = Path(tmpdir) / name
        path.write_text(content, encoding="utf-8")
        return File(name=name, file=str(path))

    RECORD_TEXT = f"2026-11-24 21:30 @{CASTORIA_BANNER}\n★5 阿尔托莉雅·卡斯特\n★5 万华镜 x2\n★4 岸波白野"


class HelpCoverageTests(unittest.TestCase):
    def test_every_registered_command_is_listed_in_help(self) -> None:
        from astrbot_plugin_chaldea.core.cards import help_text

        text = help_text()
        registered = set()
        for name in dir(ChaldeaPlugin):
            handler = getattr(ChaldeaPlugin, name)
            command_name = getattr(handler, "_command_name", None)
            if command_name:
                registered.add(command_name)
        self.assertEqual(len(registered), 25)
        for command_name in sorted(registered):
            with self.subTest(command=command_name):
                self.assertIn(command_name, text)


class AccountHandlerTests(HandlerTestCase):
    async def test_help_and_missing_account(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            plugin, templates = self._make_plugin(tmpdir)
            results = await self._run(plugin, FakeEvent(message_str="/fgo帮助"), "show_help")
            self.assertEqual(templates, ["help/help.html"])
            self.assertIn("fgo抽卡", _texts(results))
            results = await self._run(plugin, FakeEvent(message_str="fgo"), "show_help")
            help_text = _texts(results)
            self.assertNotIn("fgo导入", help_text)
            self.assertIn("fgo帮助 2", help_text)
            second_page = await self._run(plugin, FakeEvent(message_str="fgo帮助 2"), "show_help")
            self.assertIn("fgo导入", _texts(second_page))
            self.assertIn("fgo登录", help_text)
            self.assertIn("fgo同步", help_text)
            # the old entry points are gone: manual profiles, snapshot files, other servers
            self.assertNotIn("fgo添加账号", help_text)
            self.assertNotIn("fgo导入快照", help_text)
            for word in ("日服", "美服", "台服", "韩服", "toplogin"):
                self.assertNotIn(word, help_text)
            self.assertFalse(hasattr(ChaldeaPlugin, "add_account"))
            self.assertFalse(hasattr(ChaldeaPlugin, "import_snapshot"))
            for handler_name, message in (("show_info", "fgo信息"), ("import_records", "fgo导入 x"), ("list_accounts", "fgo账号"), ("sync_now", "fgo同步")):
                text = _texts(await self._run(plugin, FakeEvent(message_str=message), handler_name))
                self.assertIn("还没有绑定 FGO 账号", text)
                self.assertIn("fgo登录", text)

    async def test_other_servers_are_not_an_entry_point(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            plugin, _ = self._make_plugin(tmpdir)
            auth, _client = self._fake_game(plugin)
            for message in ("fgo登录 日服", "fgo登录 美服", "fgo绑定 小号 台服", "fgo扫码登录 韩服"):
                self.assertIn("暂只支持 FGO 国服", _texts(await self._run(plugin, FakeEvent(message_str=message), "login")))
            self.assertEqual(auth.created, 0)
            self.assertIsNone(await plugin.store.get_user("10001"))

    async def test_switch_rename_and_delete_accounts(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            plugin, _ = self._make_plugin(tmpdir)
            await self._add_account(plugin, "主号")
            legacy, _ = await plugin.store.add_account("10001", name="小号")  # profile from before scan login existed
            listing = _texts(await self._run(plugin, FakeEvent(message_str="fgo账号"), "list_accounts"))
            self.assertIn("* 1. 主号（安卓B服）", listing)
            self.assertIn("2. 小号（未登录 · 发送 `fgo登录` 扫码绑定）", listing)

            self.assertIn("序号无效", _texts(await self._run(plugin, FakeEvent(message_str="fgo切换账号 9"), "switch_account")))
            self.assertIn("已切换到 小号（未登录）", _texts(await self._run(plugin, FakeEvent(message_str="fgo切换账号 2"), "switch_account")))
            self.assertIn("当前账号已改名为 备用", _texts(await self._run(plugin, FakeEvent(message_str="fgo改名 备用"), "rename_account")))
            self.assertIn("用法", _texts(await self._run(plugin, FakeEvent(message_str="fgo改名"), "rename_account")))
            # data of a profile that was never logged in points at fgo登录, not at fgo同步
            for handler_name, message in (("show_info", "fgo信息"), ("show_box", "fgo从者箱"), ("show_inventory", "fgo素材"), ("show_gacha_counts", "fgo卡池统计"), ("sync_now", "fgo同步")):
                self.assertIn("还没有扫码登录", _texts(await self._run(plugin, FakeEvent(message_str=message), handler_name)))

            deleted = _texts(await self._run(plugin, FakeEvent(message_str="fgo删除账号 2"), "delete_account"))
            self.assertIn("已删除 备用、其登录凭据及本地数据", deleted)
            user = await plugin.store.get_user("10001")
            self.assertEqual([entry["name"] for entry in user["accounts"]], ["主号"])
            self.assertEqual(user["primary_key"], "cn:a1")
            self.assertEqual(len(legacy["key"]), 5)

    async def test_delete_failure_is_reported_and_can_be_retried(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            plugin, _ = self._make_plugin(tmpdir)
            await self._add_account(plugin)
            await self._import_text(plugin, self.RECORD_TEXT)
            event = FakeEvent(message_str="fgo删除账号 1")
            with patch.object(plugin.gacha_store, "clear", side_effect=PermissionError):
                result = _texts(await self._run(plugin, event, "delete_account"))
            self.assertIn("操作未完成", result)
            self.assertNotIn("已删除", result)
            self.assertTrue((await plugin.store.get_user("10001"))["accounts"])
            self.assertIn("已删除", _texts(await self._run(plugin, event, "delete_account")))
            self.assertEqual((await plugin.gacha_store.get("10001", "cn:a1"))["records"], [])

    async def test_account_limit_and_resources(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            plugin, _ = self._make_plugin(tmpdir, config={"max_accounts": 1})
            self._fake_game(plugin)
            _event, _results = await _scan_login(plugin)
            _event, _results = await _scan_login(plugin, "fgo绑定 壹", sender="10002")
            auth = FakeAuth((STATE_AUTHORIZED, dict(AUTH, uid="43")), (STATE_AUTHORIZED, dict(AUTH, uid="43")))
            plugin._bili_auth = auth
            _event, _results = await _scan_login(plugin, "fgo登录 贰")
            self.assertEqual(_notified(plugin)[-1], "最多绑定 1 个账号，请先发送 `fgo删除账号`。")
            user = await plugin.store.get_user("10001")
            self.assertEqual(len(user["accounts"]), 1)

            text = _texts(await self._run(plugin, FakeEvent(message_str="fgo资源 圣晶石 1200 呼符 30"), "resources"))
            self.assertIn("圣晶石、呼符 手动记录于", text)
            self.assertIn("圣晶石 1,200 · 呼符 30 · 圣晶片 0", text)
            self.assertIn("约可抽 470 抽：十一连 40 次（440 抽），呼符 30", text)
            self.assertIn("下次 `fgo同步` 后以游戏数据为准", text)
            self.assertIn("圣晶石 1,200", _texts(await self._run(plugin, FakeEvent(message_str="fgo资源"), "resources")))


class RecordHandlerTests(HandlerTestCase):
    async def test_import_text_then_analyze_records_five_and_pity(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            plugin, templates = self._make_plugin(tmpdir)
            await self._add_account(plugin)
            text = _texts(await self._import_text(plugin, HandlerTestCase.RECORD_TEXT))
            self.assertIn("新增 4 条（当前共 4 条）", text)
            self.assertIn("没有新增记录", _texts(await self._import_text(plugin, HandlerTestCase.RECORD_TEXT)))

            analysis = _texts(await self._run(plugin, FakeEvent(message_str="fgo抽卡"), "show_analysis"))
            self.assertIn("总抽数 4", analysis)
            self.assertIn("阿尔托莉雅·卡斯特〔Caster〕（本池 1抽 UP）", analysis)
            self.assertIn("    1抽 阿尔托莉雅·卡斯特〔Caster〕（UP）", analysis)
            self.assertNotIn("跨卡池", analysis, "pulls are counted inside their banner only")
            self.assertEqual(templates[-1], "gacha/analysis.html")

            pity = _texts(await self._run(plugin, FakeEvent(message_str="fgo保底"), "show_pity"))
            self.assertIn("确定召唤进度", pity)
            self.assertIn("本轮已召唤 3 / 330 次，距确定召唤还差 327 抽", pity)
            self.assertIn("阿尔托莉雅·卡斯特〔Caster〕（已获得 ×1）", pity)
            self.assertIn("第 1 抽获得 阿尔托莉雅·卡斯特〔Caster〕，重新计数", pity)
            self.assertIn("次数不继承到其他卡池", pity)

            records = _texts(await self._run(plugin, FakeEvent(message_str="fgo记录"), "show_records"))
            self.assertIn("共 4 条", records)
            self.assertIn("万华镜", _texts(await self._run(plugin, FakeEvent(message_str="fgo记录 5星"), "show_records")))
            self.assertIn("按本地抽卡记录统计", _texts(await self._run(plugin, FakeEvent(message_str="fgo五星"), "show_five")))

    async def test_trend_card_needs_records_and_draws_the_rate_against_the_baseline(self) -> None:
        self.assertEqual(ChaldeaPlugin.show_trend._command_name, "fgo走势")
        self.assertEqual(ChaldeaPlugin.show_trend._command_alias, {"fgo出率走势", "fgo出率曲线", "fgo曲线"})
        with tempfile.TemporaryDirectory() as tmpdir:
            plugin, templates = self._make_plugin(tmpdir)
            await self._add_account(plugin)
            self.assertIn("还没有抽卡记录", _texts(await self._run(plugin, FakeEvent(message_str="fgo走势"), "show_trend")))
            self.assertEqual(templates, [])

            await self._import_text(plugin, HandlerTestCase.RECORD_TEXT)
            text = _texts(await self._run(plugin, FakeEvent(message_str="fgo出率曲线"), "show_trend"))
            self.assertEqual(templates, ["gacha/trend.html"])
            self.assertIn("累计五星从者出率 25.000%（期望 1% · 高出 24.000 个百分点）", text)
            self.assertIn("累计出率折线（期望基准 1%）", text)
            self.assertEqual([line.strip() for line in text.splitlines()[-4:]], ["第 1 抽 100.000%", "第 2 抽 50.000%", "第 3 抽 33.333%", "第 4 抽 25.000%"], "the rate after each of the four pulls")
            self.assertIn("第 1 抽 阿尔托莉雅·卡斯特〔Caster〕（UP）", text)

    async def test_cards_name_the_account_by_master_name_and_qq_number(self) -> None:
        cards = (
            ("fgo信息", "show_info", "account/account.html"),
            ("fgo抽卡", "show_analysis", "gacha/analysis.html"),
            ("fgo保底", "show_pity", "gacha/pity.html"),
            ("fgo记录", "show_records", "gacha/records.html"),
            ("fgo五星", "show_five", "gacha/five.html"),
            ("fgo走势", "show_trend", "gacha/trend.html"),
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            plugin, templates = self._make_plugin(tmpdir)
            self._fake_game(plugin, history={})
            await _scan_login(plugin)  # bound without a name, so the profile is the auto-named 安卓B服账号1
            await self._import_text(plugin, HandlerTestCase.RECORD_TEXT)
            labels = {command: "迦勒底御主（10001）" for command, _handler, _template in cards}
            labels["fgo信息"] = "QQ 10001"  # that card's title is the 御主名 already
            for command, handler, template in cards:
                with self.subTest(command=command):
                    await self._run(plugin, FakeEvent(message_str=command, sender_name="QQ昵称"), handler)
                self.assertEqual(templates[-1], template)
                # the 御主名 of the synced account data, without the game's color markup
                self.assertEqual(plugin.card_contexts[-1]["accountName"], labels[command])
            shown = json.dumps(plugin.card_contexts, ensure_ascii=False, default=str)
            self.assertNotIn("安卓B服账号1", shown)
            self.assertNotIn("QQ昵称", shown)

            # a second account is told apart by its own 御主名, so the profile name stays off the cards
            await self._add_account(plugin, name="", server="ios")
            await self._run(plugin, FakeEvent(message_str="fgo抽卡", sender_name="QQ昵称"), "show_analysis")
            self.assertEqual(plugin.card_contexts[-1]["accountName"], "迦勒底御主（10001）")

            # an account that was never synced has no 御主名: the QQ nickname stands in, and with
            # several accounts the profile name follows so the cards can be told apart
            await self._run(plugin, FakeEvent(message_str="fgo切换账号 2"), "switch_account")
            await self._import_text(plugin, HandlerTestCase.RECORD_TEXT)
            await self._run(plugin, FakeEvent(message_str="fgo抽卡", sender_name="QQ昵称"), "show_analysis")
            self.assertEqual(plugin.card_contexts[-1]["accountName"], "QQ昵称（10001） · 苹果服账号1")
            for nickname in ("", "10001", "N/A"):
                await self._run(plugin, FakeEvent(message_str="fgo抽卡", sender_name=nickname), "show_analysis")
                self.assertEqual(plugin.card_contexts[-1]["accountName"], "10001 · 苹果服账号1", repr(nickname))

            # one unsynced account of its own: just the QQ number
            await self._add_account(plugin, sender="20002", name="")
            await self._import_text(plugin, HandlerTestCase.RECORD_TEXT, sender="20002")
            await self._run(plugin, FakeEvent(sender_id="20002", message_str="fgo抽卡", sender_name=""), "show_analysis")
            self.assertEqual(plugin.card_contexts[-1]["accountName"], "20002")

    async def test_fgo_resources_shows_what_fgo_info_shows(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            plugin, _ = self._make_plugin(tmpdir)
            _auth, client = self._fake_game(plugin, history={})
            client.root["cache"]["replaced"]["userItem"] += [{"itemId": 11, "num": 15}, {"itemId": 6999, "num": 3}]
            _event, _results = await _scan_login(plugin)
            text = _texts(await self._run(plugin, FakeEvent(message_str="fgo资源"), "resources"))
            self.assertIn("安卓B服账号1 资源（同步于", text)
            self.assertIn("圣晶石 1,234（无偿 1,000 · 有偿 234）", text)
            self.assertIn("呼符 77 · 圣晶片 15 · 传承结晶 3", text)
            self.assertIn("约可抽 530 抽：十一连 41 次（451 抽），余 6 石单抽 2 次，呼符 77；圣晶片 7 个折 1 石", text)
            self.assertIn("数据是 刚刚的，发送 `fgo同步` 可刷新", text)
            self.assertNotIn("手动记录", text)
            info = _texts(await self._run(plugin, FakeEvent(message_str="fgo信息"), "show_info"))
            self.assertIn("约 530 抽", info)
            self.assertIn("圣晶片 15", info)

            # a manual note replaces only the number it names, until the next sync
            text = _texts(await self._run(plugin, FakeEvent(message_str="fgo资源 圣晶石 500"), "resources"))
            self.assertIn("（圣晶石 手动记录于", text)
            self.assertIn("圣晶石 500 · 呼符 77 · 圣晶片 15", text)
            self.assertIn("约可抽 260 抽", text)
            info = _texts(await self._run(plugin, FakeEvent(message_str="fgo信息"), "show_info"))
            self.assertIn("约 260 抽", info)
            self.assertIn("手动记录于", info)

            # the next sync brings the game's numbers back
            snapshot = await plugin.snapshot_store.get("10001", "cn:a1")
            snapshot["captured_at"] = int(time.time()) + 5
            await plugin.snapshot_store.put("10001", "cn:a1", snapshot)
            text = _texts(await self._run(plugin, FakeEvent(message_str="fgo资源"), "resources"))
            self.assertIn("圣晶石 1,234（无偿 1,000 · 有偿 234）", text)
            self.assertNotIn("手动记录", text)

    async def test_fgo_resources_without_a_login_points_at_fgo_login(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            plugin, _ = self._make_plugin(tmpdir)
            await plugin.store.add_account("10001", name="旧档案")
            text = _texts(await self._run(plugin, FakeEvent(message_str="fgo资源"), "resources"))
            self.assertIn("旧档案 还没有资源数据。当前账号还没有扫码登录。发送 `fgo登录`", text)

    async def test_local_trend_without_records_and_target_display_name(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            plugin, templates = self._make_plugin(tmpdir)
            self._fake_game(plugin, history={})
            await _scan_login(plugin)
            # snapshot exists, but no local records: `fgo走势 本地` should say no records rather than draw 0 pulls
            text = _texts(await self._run(plugin, FakeEvent(message_str="fgo走势 本地"), "show_trend"))
            self.assertIn("还没有抽卡记录", text)
            self.assertEqual(templates, [])

            # `fgo目标` without args shows display_name when a supplement title exists
            raw = make_snapshot()
            for entry in raw["gachas"]:
                if entry["id"] == HAKUNO_BANNER:
                    entry["title"] = "限时 岸波白野推荐召唤"
            plugin._game_data_cache = GameData(raw)
            await plugin.store.update_account("10001", "cn:a1", target_banner=HAKUNO_BANNER)
            target_text = _texts(await self._run(plugin, FakeEvent(message_str="fgo目标"), "set_target"))
            self.assertIn("限时 岸波白野推荐召唤", target_text)

    async def test_card_order_inside_a_multi_decides_the_gaps(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            plugin, _ = self._make_plugin(tmpdir)
            # bound to the B 站 account the scripted QR login authorizes, so the login reuses it
            account, error = await plugin.store.add_account("10001", name="主号", server="android", bili_uid=AUTH["uid"])
            self.assertEqual(error, "")
            await plugin.credential_store.put("10001", account["key"], {"uid": AUTH["uid"], "access_key": "k", "server": "android", "device_id": "f" * 32})
            # the ★5 is written last: it is the 4th card of this multi, not the 1st
            await self._import_text(plugin, f"2026-11-24 21:30 @{CASTORIA_BANNER}\n★4 岸波白野\n★3 测试礼装 x2\n★5 阿尔托莉雅·卡斯特")
            analysis = _texts(await self._run(plugin, FakeEvent(message_str="fgo抽卡"), "show_analysis"))
            self.assertIn("阿尔托莉雅·卡斯特〔Caster〕（本池 4抽 UP）", analysis)
            self.assertIn("本池已垫 0抽", analysis)
            self.assertIn("    4抽 阿尔托莉雅·卡斯特〔Caster〕（UP）", analysis)
            pity = _texts(await self._run(plugin, FakeEvent(message_str="fgo保底"), "show_pity"))
            self.assertIn("本轮已召唤 0 / 330 次，距确定召唤还差 330 抽", pity)
            self.assertIn("第 4 抽获得 阿尔托莉雅·卡斯特〔Caster〕，重新计数", pity)

            # The same multi arrives later through a sync, in the game's order (★5 first): the stored
            # pulls take that order and nothing is added twice.
            pulled_at = int(datetime(2026, 11, 24, 13, 30, tzinfo=timezone.utc).timestamp())  # 21:30 Beijing time
            self._fake_game(
                plugin,
                history={
                    CASTORIA_BANNER: history_rows(
                        CASTORIA_BANNER, 5, (504500, 1), (FILLER_CE, 2), (2300700, 1), created_at=pulled_at
                    )
                },
            )
            text = _texts(await self._run(plugin, FakeEvent(message_str="fgo同步"), "sync_now"))
            self.assertIn("召唤履历：已同步 2 个卡池，新增 0 条记录（当前共 4 条）", text)
            analysis = _texts(await self._run(plugin, FakeEvent(message_str="fgo抽卡"), "show_analysis"))
            self.assertIn("阿尔托莉雅·卡斯特〔Caster〕（本池 1抽 UP）", analysis)
            self.assertIn("本池已垫 3抽", analysis)
            self.assertNotIn("出卡顺序", text)

            # records written before positions were kept are put in order by the next sync
            path = plugin.gacha_store._path("10001", "cn:a1")
            stored = json.loads(path.read_text(encoding="utf-8"))
            for record in stored["records"]:
                record["n"] = 0
            stored["sync"].pop("order")
            path.write_text(json.dumps(stored, ensure_ascii=False), encoding="utf-8")
            _event, _results = await _scan_login(plugin, "fgo登录")
            summary = _notified(plugin)[-1]
            self.assertIn("已同步 1 个卡池，新增 0 条记录（当前共 4 条）", summary)
            self.assertIn("已按召唤履历返回的行序补齐各次召唤内的出卡顺序。", summary)
            positions = [(entry["svt_id"], entry["n"]) for entry in (await plugin.gacha_store.get("10001", "cn:a1"))["records"]]
            self.assertEqual(positions, [(504500, 0), (FILLER_CE, 1), (FILLER_CE, 2), (2300700, 3)])

    async def test_import_json_file_url_guard_and_export_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            plugin, _ = self._make_plugin(tmpdir)
            await self._add_account(plugin)
            payload = [
                {"svtId": 2300700, "rarity": 4, "createdAt": 1_500_000_000, "gachaId": HAKUNO_BANNER},
                {"name": "万华镜", "rarity": 5, "ts": 1_500_000_000},
            ]
            attached = self._write_file(tmpdir, "records.json", json.dumps(payload, ensure_ascii=False))
            text = _texts(await self._run(plugin, FakeEvent(message_str="fgo导入", files=[attached]), "import_records"))
            self.assertIn("新增 2 条", text)
            self.assertTrue(Path(attached.file_).exists(), "local files must not be deleted")

            guarded = _texts(await self._import_text(plugin, "http://127.0.0.1:6185/config"))
            self.assertIn("仅支持公网", guarded)
            usage = _texts(await self._run(plugin, FakeEvent(message_str="fgo导入"), "import_records"))
            self.assertIn("用法", usage)
            bad = _texts(await self._import_text(plugin, "这是一段无法识别的文本"))
            self.assertTrue(bad)

            event = FakeEvent(message_str="fgo导出")
            results = await self._run(plugin, event, "export_records")
            exported = results[0]["items"][0]
            self.assertTrue(exported.name.startswith("fgo_records_"))
            exported_path = Path(exported.file_)
            self.assertEqual(oct(exported_path.stat().st_mode & 0o777), "0o600")
            again = _texts(await self._run(plugin, FakeEvent(message_str="fgo导入", files=[File(name=exported.name, file=str(exported_path))]), "import_records"))
            self.assertIn("没有新增记录", again)

    async def test_bad_json_does_not_become_a_summon(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            plugin, _ = self._make_plugin(tmpdir)
            await self._add_account(plugin)
            for value in ('{"records":[', '[{"name":', '{"name":"x","ts":NaN}'):
                result = _texts(await self._import_text(plugin, value))
                self.assertIn("格式", result)
            self.assertEqual((await plugin.gacha_store.get("10001", "cn:a1"))["records"], [])

    async def test_unmatched_banner_still_allows_queries(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            plugin, templates = self._make_plugin(tmpdir)
            await self._add_account(plugin)
            await self._import_text(plugin, "2026-01-01 万华镜")
            for name in ("show_analysis", "show_pity", "show_trend", "show_records", "show_five"):
                await self._run(plugin, FakeEvent(), name)
            self.assertEqual(len(templates), 5)
            self.assertFalse(plugin.card_contexts[1]["targets"])

    async def test_corrupt_history_remains_intact_after_import(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            plugin, _ = self._make_plugin(tmpdir)
            await self._add_account(plugin)
            path = plugin.gacha_store._path("10001", "cn:a1")
            path.parent.mkdir()
            path.write_text('{"records":')
            result = _texts(await self._import_text(plugin, self.RECORD_TEXT))
            self.assertIn("操作未完成", result)
            self.assertEqual(path.read_text(), '{"records":')

    async def test_simultaneous_exports_never_share_a_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            plugin, _ = self._make_plugin(tmpdir)
            files = []
            for owner, name in (("10001", "万华镜"), ("10002", "岸波白野")):
                await self._add_account(plugin, sender=owner)
                await self._import_text(plugin, name, sender=owner)
                with patch.object(PLUGIN_MOD.time, "strftime", return_value="20261212_123456"):
                    result = await self._run(plugin, FakeEvent(owner, "fgo导出"), "export_records")
                files.append(Path(result[0]["items"][0].file_))
            self.assertNotEqual(*files)
            self.assertIn("万华镜", files[0].read_text())
            self.assertIn("岸波白野", files[1].read_text())

    async def test_import_does_not_recreate_a_deleted_account(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            plugin, _ = self._make_plugin(tmpdir)
            await self._add_account(plugin)
            original = (await plugin.store.get_user("10001"))["accounts"][0]

            async def delayed_source(event, payload):
                await self._run(plugin, FakeEvent(message_str="fgo删除账号 1"), "delete_account")
                replacement, _ = await plugin.store.add_account(
                    "10001", server=original["server"], bili_uid=original["bili_uid"]
                )
                self.assertEqual(replacement["key"], original["key"])
                self.assertNotEqual(replacement["profile_id"], original["profile_id"])
                return payload, ""

            plugin._read_source = delayed_source
            result = _texts(await self._import_text(plugin, self.RECORD_TEXT))
            self.assertIn("账号已发生变化", result)
            self.assertNotIn("新增", result)
            self.assertEqual((await plugin.gacha_store.get("10001", "cn:a1"))["records"], [])

    async def test_url_import_validates_every_redirect_hop(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            plugin, _ = self._make_plugin(tmpdir)
            await self._add_account(plugin)
            calls: list[str] = []

            def handler(request: httpx.Request) -> httpx.Response:
                calls.append(f"{request.url.host}{request.url.path}")
                if request.url.path == "/records.json":
                    return httpx.Response(302, headers={"location": "http://127.0.0.1:6185/config"})
                if request.url.path == "/loop.json":
                    return httpx.Response(302, headers={"location": "/loop.json"})
                if request.url.path == "/hop.json":
                    return httpx.Response(302, headers={"location": "/records2.json"})
                if request.url.path == "/records2.json":
                    return httpx.Response(200, json=[{"name": "万华镜", "rarity": 5, "ts": 1_500_000}])
                return httpx.Response(404)

            plugin._http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
            try:
                text = _texts(await self._import_text(plugin, "http://93.184.216.34/records.json"))
                self.assertIn("仅支持公网", text)
                self.assertEqual(calls, ["93.184.216.34/records.json"], "the private redirect target is never requested")

                calls.clear()
                text = _texts(await self._import_text(plugin, "http://93.184.216.34/hop.json"))
                self.assertIn("新增 1 条", text)
                self.assertEqual(calls, ["93.184.216.34/hop.json", "93.184.216.34/records2.json"])

                calls.clear()
                self.assertIn("跳转次数过多", _texts(await self._import_text(plugin, "http://93.184.216.34/loop.json")))
                self.assertIn("下载失败：HTTP 404", _texts(await self._import_text(plugin, "http://93.184.216.34/missing.json")))
            finally:
                await plugin._http.aclose()

    async def test_import_stops_reading_after_limit(self) -> None:
        from astrbot_plugin_chaldea.core import import_source

        class Stream(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield b"1234"
                yield b"5678"
                raise AssertionError("download continued past the size limit")

        def handler(request):
            self.assertEqual(request.url.host, "93.184.216.34")
            self.assertEqual(request.headers["host"], "test.invalid")
            self.assertEqual(request.extensions["sni_hostname"], "test.invalid")
            return httpx.Response(200, stream=Stream())

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            with patch.object(import_source, "MAX_SOURCE_BYTES", 6), patch.object(
                import_source, "_public_address", return_value="93.184.216.34"
            ):
                text, error = await import_source.download(client, "https://test.invalid/example")
            self.assertIsNone(text)
            self.assertIn("过大", error)

    async def test_target_pinning_and_clear(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            plugin, _ = self._make_plugin(tmpdir)
            await self._add_account(plugin)
            await self._import_text(plugin, HandlerTestCase.RECORD_TEXT)
            self.assertIn("未指定", _texts(await self._run(plugin, FakeEvent(message_str="fgo目标"), "set_target")))
            self.assertIn(f"目标卡池已设为：{HAKUNO_BANNER}", _texts(await self._run(plugin, FakeEvent(message_str="fgo目标 岸波白野"), "set_target")))
            self.assertIn("没有找到这个卡池", _texts(await self._run(plugin, FakeEvent(message_str="fgo目标 不存在"), "set_target")))
            self.assertIn("已清除目标卡池", _texts(await self._run(plugin, FakeEvent(message_str="fgo目标 清除"), "set_target")))
            self.assertIn("已清空", _texts(await self._run(plugin, FakeEvent(message_str="fgo清空记录"), "clear_records")))
            self.assertIn("暂无本地抽卡记录", _texts(await self._run(plugin, FakeEvent(message_str="fgo清空记录"), "clear_records")))
            self.assertIn("还没有抽卡记录", _texts(await self._run(plugin, FakeEvent(message_str="fgo抽卡"), "show_analysis")))

    async def test_pending_file_is_consumed_by_import(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            plugin, _ = self._make_plugin(tmpdir)
            await self._add_account(plugin)
            records_file = self._write_file(tmpdir, "toplogin_CN_Android_x.json", "★5 万华镜")
            event = _private(message_str="", files=[records_file])
            results = await self._run(plugin, event, "capture_file")
            self.assertIn("已收到", _texts(results))
            self.assertIn("fgo导入", _texts(results))
            text = _texts(await self._run(plugin, _private(message_str="fgo导入"), "import_records"))
            self.assertIn("新增 1 条", text)
            self.assertNotIn("已收到", _texts(await self._run(plugin, _private(message_str="", files=[self._write_file(tmpdir, "a.png", "x")]), "capture_file")))

    async def test_downloaded_pending_files_are_deleted_local_ones_kept(self) -> None:
        class DownloadedFile(File):
            """A file the bot fetched itself (``file_`` empty, content arrives via get_file)."""

            def __init__(self, name: str, path: str) -> None:
                super().__init__(name=name, url=f"https://example.invalid/{name}")
                self._path = path

            async def get_file(self) -> str:
                return self._path

        with tempfile.TemporaryDirectory() as tmpdir:
            plugin, _ = self._make_plugin(tmpdir)
            await self._add_account(plugin)
            downloaded = self._write_file(tmpdir, "dl.json", "★5 万华镜")
            segment = DownloadedFile("dl.json", downloaded.file_)
            await self._run(plugin, _private(message_str="", files=[segment]), "capture_file")
            self.assertTrue(Path(downloaded.file_).exists())
            text = _texts(await self._run(plugin, _private(message_str="fgo导入"), "import_records"))
            self.assertIn("新增 1 条", text)
            self.assertFalse(Path(downloaded.file_).exists(), "bot downloads are removed once imported")

            expired = self._write_file(tmpdir, "expired.json", "★5 万华镜")
            plugin._pending_files["10001"] = (time.time() - 1, expired.file_, "expired.json", True)
            self.assertIn("用法", _texts(await self._run(plugin, _private(message_str="fgo导入"), "import_records")))
            self.assertFalse(Path(expired.file_).exists(), "expired downloads are pruned")
            self.assertNotIn("10001", plugin._pending_files)

            # a newer file replaces the previous pending one
            first = self._write_file(tmpdir, "first.json", "★5 万华镜")
            second = self._write_file(tmpdir, "second.json", "★5 万华镜")
            await self._run(plugin, _private(message_str="", files=[DownloadedFile("first.json", first.file_)]), "capture_file")
            await self._run(plugin, _private(message_str="", files=[DownloadedFile("second.json", second.file_)]), "capture_file")
            self.assertFalse(Path(first.file_).exists())
            self.assertEqual(plugin._pending_files["10001"][2], "second.json")

            # a local file pending at shutdown is left alone; a download is removed
            local = self._write_file(tmpdir, "local.json", "★5 万华镜")
            remote = self._write_file(tmpdir, "remote.json", "★5 万华镜")
            plugin._pending_files["10002"] = (time.time() + 600, local.file_, "local.json", False)
            plugin._pending_files["10003"] = (time.time() + 600, remote.file_, "remote.json", True)
            await plugin.terminate()
            self.assertTrue(Path(local.file_).exists())
            self.assertFalse(Path(remote.file_).exists())
            self.assertEqual(plugin._pending_files, {})

    async def test_leaderboard_scopes_to_group_or_caller(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            plugin, _ = self._make_plugin(tmpdir)
            self.assertIn("暂无抽卡记录", _texts(await self._run(plugin, FakeEvent(message_str="fgo欧非榜"), "show_board")))
            await self._add_account(plugin, "甲", sender="10001")
            await self._add_account(plugin, "乙", sender="10002")
            await self._import_text(plugin, HandlerTestCase.RECORD_TEXT, sender="10001")
            await self._import_text(plugin, "2026-11-24 22:00 @5001\n★5 万华镜 x40", sender="10002")
            board = _texts(await self._run(plugin, FakeEvent("10001", "fgo欧非榜"), "show_board"))
            self.assertIn("本群", board)
            self.assertIn("甲", board)
            self.assertIn("乙", board)
            self.assertIn("#1", board)
            alone = _texts(await self._run(plugin, _private("10001", "fgo欧非榜"), "show_board"))
            self.assertIn("个人", alone)
            self.assertIn("甲", alone)
            self.assertNotIn("乙", alone)
            other_group = _texts(await self._run(plugin, FakeEvent("10001", "fgo欧非榜", group_id="88888"), "show_board"))
            self.assertIn("暂无", other_group)
            # after using an account command there, the same user counts as a member of that group
            await self._run(plugin, FakeEvent("10001", "fgo信息", umo="aiocqhttp:GroupMessage:88888", group_id="88888"), "show_info")
            self.assertIn("甲", _texts(await self._run(plugin, FakeEvent("10001", "fgo欧非榜", group_id="88888"), "show_board")))
            user = await plugin.store.get_user("10001")
            self.assertEqual(user["umos"], ["aiocqhttp:GroupMessage:99999", "aiocqhttp:GroupMessage:88888"])


class LoginHandlerTests(HandlerTestCase):
    async def test_slow_qr_creation_reserves_the_session(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            plugin, _ = self._make_plugin(tmpdir)
            auth, _ = self._fake_game(plugin, (STATE_WAITING_SCAN, {}))
            started, release = asyncio.Event(), asyncio.Event()
            create = auth.create_qr

            async def slow_create():
                if not started.is_set():
                    started.set()
                    await release.wait()
                return await create()

            auth.create_qr = slow_create
            with patch.object(PLUGIN_MOD, "MAX_PENDING_LOGINS", 1):
                login = asyncio.create_task(_collect(plugin.login(_private(message_str="fgo登录"))))
                await asyncio.wait_for(started.wait(), 2)
                try:
                    duplicate = await _collect(plugin.login(_private(message_str="fgo登录")))
                    other = await _collect(plugin.login(_private("10002", "fgo登录")))
                finally:
                    release.set()
                    await login
                self.assertEqual(auth.created, 1)
                self.assertEqual(len(plugin._login_tasks), 1)
                self.assertIn("正在获取", _texts(duplicate))
                self.assertIn("会话较多", _texts(other))

    async def test_replacing_a_qr_before_polling_recalls_it_once(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            plugin, _ = self._make_plugin(tmpdir)
            self._fake_game(plugin, (STATE_WAITING_SCAN, {}))
            first, second = [_private(message_str="fgo登录", platform="aiocqhttp") for _ in range(2)]
            await _collect(plugin.login(first))
            await _collect(plugin.login(second))
            await asyncio.sleep(0)
            self.assertEqual(first.bot.recalled, [77001])
            self.assertEqual(len(plugin._login_tasks), 1)
            await plugin.terminate()
            self.assertEqual(first.bot.recalled, [77001])
            self.assertEqual(second.bot.recalled, [77001])

    HISTORY = {
        HAKUNO_BANNER: history_rows(HAKUNO_BANNER, 6, (2300700, 1), created_at=1_810_000),
        CASTORIA_BANNER: history_rows(CASTORIA_BANNER, 5, (504500, 1), (FILLER_CE, 10)),
    }

    async def test_delete_during_sync_leaves_no_data_behind(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            plugin, _ = self._make_plugin(tmpdir)
            await self._add_account(plugin)
            _, client = self._fake_game(plugin, history=self.HISTORY)
            started, resume = asyncio.Event(), asyncio.Event()
            login = client.login

            async def slow_login(*args):
                started.set()
                await resume.wait()
                return await login(*args)

            client.login = slow_login
            sync = asyncio.create_task(self._run(plugin, FakeEvent(message_str="fgo同步"), "sync_now"))
            await asyncio.wait_for(started.wait(), 2)
            delete = asyncio.create_task(self._run(plugin, FakeEvent(message_str="fgo删除账号 1"), "delete_account"))
            await asyncio.wait({delete}, timeout=0.05)
            resume.set()
            await asyncio.wait_for(asyncio.gather(sync, delete), 2)
            self.assertIsNone(await plugin.store.get_user("10001"))
            self.assertIsNone(await plugin.snapshot_store.get("10001", "cn:a1"))
            self.assertFalse(plugin.gacha_store._path("10001", "cn:a1").exists())
            self.assertIsNone(await plugin.credential_store.get("10001", "cn:a1"))

    async def test_login_binds_the_account_and_syncs_data(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            plugin, templates = self._make_plugin(tmpdir)
            auth, client = self._fake_game(plugin, (STATE_WAITING_SCAN, {}), (STATE_AUTHORIZED, AUTH), history=self.HISTORY)
            event, results = await _scan_login(plugin)
            self.assertEqual(auth.created, 1)
            self.assertEqual(auth.polls, 2)
            self.assertEqual(client.logins[0][1], "android")
            # the QR goes out as a normal message when no OneBot bot object is available
            self.assertEqual(results[0]["type"], "chain")
            self.assertIn("哔哩哔哩 App", results[0]["items"][0].text)
            self.assertNotIn("群聊中扫码", results[0]["items"][0].text)

            notified = _notified(plugin)
            self.assertEqual(notified[0], "授权成功，正在登录游戏并拉取数据，请稍候…")
            self.assertIn("安卓B服账号1 · 迦勒底御主（Lv.130）· 安卓B服", notified[1])
            self.assertIn("从者 3 位 · 礼装 1 张 · 圣晶石 1234 · 呼符 77", notified[1])
            self.assertIn("召唤履历：已同步 2 个卡池，新增 12 条记录（当前共 12 条）", notified[1])
            self.assertIn("差额可能是游戏已不再保留", notified[1])  # 12 of the 340 the game counts
            self.assertEqual(event.bot.recalled, [], "nothing to recall when the QR was not sent through OneBot")
            self.assertEqual(plugin._login_tasks_by_user, {})

            user = await plugin.store.get_user("10001")
            account = user["accounts"][0]
            self.assertEqual(
                (account["server"], account["bili_uid"], account["bili_name"], account["master"], account["uid"]),
                ("android", "42", "B站昵称", "迦勒底御主", "123456789012"),
            )
            self.assertEqual(user["primary_key"], account["key"])
            credential = await plugin.credential_store.get("10001", account["key"])
            self.assertEqual((credential["uid"], credential["access_key"], credential["server"]), ("42", "access-key-1", "android"))
            self.assertEqual(len(credential["device_id"]), 32)
            self.assertGreater(credential["last_login_at"], 0)
            self.assertEqual(client.fetched, [HAKUNO_BANNER, CASTORIA_BANNER], "newest banner first")
            snapshot = await plugin.snapshot_store.get("10001", account["key"])
            self.assertEqual((snapshot["master"]["lv"], snapshot["tickets"]), (130, 77))
            path = plugin.credential_store._path("10001")
            self.assertEqual(oct(path.stat().st_mode & 0o777), "0o600")
            self.assertNotIn("access-key-1", plugin.store.path.read_text(encoding="utf-8"), "credentials never land in accounts.json")

            # every account card now works off the synced data
            info = _texts(await self._run(plugin, FakeEvent(message_str="fgo信息"), "show_info"))
            self.assertEqual(templates[-1], "account/account.html")
            self.assertIn("迦勒底御主（Lv.130）", info)
            self.assertIn("安卓B服", info)
            box = _texts(await self._run(plugin, FakeEvent(message_str="fgo从者箱 5星 术"), "show_box"))
            self.assertIn("阿尔托莉雅·卡斯特〔Caster〕 Lv.90", box)
            self.assertIn("凤凰羽毛 ×120", _texts(await self._run(plugin, FakeEvent(message_str="fgo素材"), "show_inventory")))
            self.assertIn("共 340 抽", _texts(await self._run(plugin, FakeEvent(message_str="fgo卡池统计"), "show_gacha_counts")))
            self.assertEqual(templates, ["account/account.html", "box/box.html", "inventory/inventory.html", "gacha-counts/gacha-counts.html"])
            analysis = _texts(await self._run(plugin, FakeEvent(message_str="fgo抽卡"), "show_analysis"))
            self.assertIn("总抽数 12", analysis)
            self.assertIn("岸波白野", analysis)
            listing = _texts(await self._run(plugin, FakeEvent(message_str="fgo账号"), "list_accounts"))
            self.assertIn("安卓B服 · 好友码 123456789012 · 同步", listing)
            self.assertIn("记录 12 条", listing)

    async def test_qr_prompt_and_recall_differ_between_group_and_private_chat(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            plugin, _ = self._make_plugin(tmpdir)
            self._fake_game(plugin)
            private_event, _results = await _scan_login(plugin, platform="aiocqhttp")
            self.assertEqual(len(private_event.bot.sent), 1)
            self.assertTrue(private_event.stopped)
            self.assertTrue(private_event.bot.sent[0]["message"][0]["data"]["file"].startswith("base64://"))
            private_prompt = private_event.bot.sent[0]["message"][1]["data"]["text"]
            self.assertNotIn("群聊中扫码", private_prompt)
            self.assertIn("命运-冠位指定", private_prompt)
            self.assertEqual(private_event.bot.recalled, [77001], "the QR is recalled once the login finished")

            group_event, _results = await _scan_login(plugin, group_id="88888", platform="aiocqhttp")
            self.assertEqual(group_event.bot.sent[0]["group_id"], 88888)
            group_prompt = group_event.bot.sent[0]["message"][1]["data"]["text"]
            self.assertIn("群聊中扫码", group_prompt)
            self.assertIn("不要转发给他人", group_prompt)
            self.assertIn("谁先扫码，TA 的 B 站账号就会绑定到发起指令的这个人名下", group_prompt)
            self.assertEqual(group_event.bot.recalled, [77001])

    async def test_expired_qr_and_rejected_game_login(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            plugin, _ = self._make_plugin(tmpdir)
            self._fake_game(plugin, (STATE_WAITING_SCAN, {}), (STATE_EXPIRED, {}))
            event, _results = await _scan_login(plugin, platform="aiocqhttp")
            self.assertEqual(_notified(plugin), ["二维码已过期，请重新发送 `fgo登录`。"])
            self.assertEqual(event.bot.recalled, [77001])
            self.assertIsNone(await plugin.store.get_user("10001"))

            error = FgoError("游戏服务器拒绝了请求（logintomembercenter，代码 88：invalid token）", code="88", stage="logintomembercenter")
            self._fake_game(plugin, (STATE_AUTHORIZED, AUTH), error=error)
            _event, _results = await _scan_login(plugin)
            notified = _notified(plugin)
            self.assertTrue(notified[-1].startswith("登录失败：游戏服务器拒绝了请求（logintomembercenter，代码 88"), notified[-1])
            # the binding itself is kept: a later fgo同步 simply logs in again
            account = (await plugin.store.get_user("10001"))["accounts"][0]
            self.assertEqual(account["server"], "android")
            self.assertEqual(await plugin.snapshot_store.get("10001", account["key"]), None)

    async def test_server_choice_names_rebinding_and_old_profiles(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            plugin, _ = self._make_plugin(tmpdir)
            legacy, _ = await plugin.store.add_account("10001", name="旧档案")  # from before scan login existed
            auth, client = self._fake_game(plugin, history={})
            _event, _results = await _scan_login(plugin, "fgo登录 主号 苹果")
            self.assertEqual(client.logins[0][1], "ios")
            user = await plugin.store.get_user("10001")
            account = user["accounts"][0]
            self.assertEqual((account["key"], account["name"], account["server"]), (legacy["key"], "主号", "ios"))
            self.assertEqual(len(user["accounts"]), 1, "the leftover profile is reused instead of adding another")
            self.assertIn("主号 · 迦勒底御主（Lv.130）· 苹果服", _notified(plugin)[-1])
            # the game kept no rows for those banners: the banners count as fetched, nothing is stored
            self.assertIn("召唤履历：已同步 2 个卡池，新增 0 条记录（当前共 0 条）", _notified(plugin)[-1])
            self.assertIn("履历共 0 抽，游戏计数为 340 抽", _notified(plugin)[-1])
            device_id = (await plugin.credential_store.get("10001", account["key"]))["device_id"]

            # the same B 站 account on the same server is bound again, not added twice
            plugin._bili_auth = FakeAuth((STATE_AUTHORIZED, dict(AUTH, access_key="access-key-2", uname="新昵称")))
            _event, _results = await _scan_login(plugin, "fgo登录 苹果")
            user = await plugin.store.get_user("10001")
            self.assertEqual(len(user["accounts"]), 1)
            self.assertEqual(user["accounts"][0]["name"], "主号")
            credential = await plugin.credential_store.get("10001", account["key"])
            self.assertEqual((credential["access_key"], credential["device_id"], credential["uname"]), ("access-key-2", device_id, "新昵称"))
            self.assertEqual(user["accounts"][0]["bili_name"], "新昵称")

            # the same B 站 account on the other server is a different game account
            plugin._bili_auth = auth
            _event, _results = await _scan_login(plugin, "fgo绑定 安卓 小号")
            user = await plugin.store.get_user("10001")
            self.assertEqual([(entry["name"], entry["server"]) for entry in user["accounts"]], [("主号", "ios"), ("小号", "android")])
            self.assertEqual(user["primary_key"], "cn:a2")

            removed = _texts(await self._run(plugin, FakeEvent(message_str="fgo删除账号 2"), "delete_account"))
            self.assertIn("已删除 小号、其登录凭据及本地数据", removed)
            self.assertIsNone(await plugin.credential_store.get("10001", "cn:a2"))
            self.assertIsNotNone(await plugin.credential_store.get("10001", "cn:a1"))

    async def test_sync_now_only_refetches_what_changed(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            plugin, _ = self._make_plugin(tmpdir)
            _auth, client = self._fake_game(plugin, history=self.HISTORY)
            _event, _results = await _scan_login(plugin)
            self.assertEqual(sorted(client.fetched), sorted([HAKUNO_BANNER, CASTORIA_BANNER]))

            results = await self._run(plugin, FakeEvent(message_str="fgo刷新"), "sync_now")
            self.assertEqual(len(results), 2)
            self.assertIn("正在登录游戏同步", results[0]["text"])
            self.assertIn("召唤履历：没有需要更新的卡池。", results[1]["text"])
            self.assertEqual(len(client.fetched), 2, "unchanged banners are not requested again")
            self.assertEqual(len(client.logins), 2)

            # two more pulls on the Castoria banner: only that banner's history is fetched again
            client.root["cache"]["replaced"]["userGacha"][0]["num"] = 332
            client.history[CASTORIA_BANNER] = history_rows(
                CASTORIA_BANNER, 8, (302400, 1), (FILLER_CE, 1), created_at=1_820_000
            )
            text = _texts(await self._run(plugin, FakeEvent(message_str="fgo同步"), "sync_now"))
            self.assertIn("召唤履历：已同步 1 个卡池，新增 2 条记录（当前共 14 条）", text)
            self.assertEqual(client.fetched[2:], [CASTORIA_BANNER])
            # coverage is reported for the banners fetched in this run
            self.assertIn("履历共 2 抽，游戏计数为 332 抽", text)

    async def test_history_failures_keep_progress_and_resume_later(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            plugin, _ = self._make_plugin(tmpdir)
            _auth, client = self._fake_game(
                plugin,
                history={
                    CASTORIA_BANNER: history_rows(CASTORIA_BANNER, 5, (504500, 1)),
                    HAKUNO_BANNER: FgoError("连接游戏服务器失败（ConnectError）", transient=True),
                },
            )
            _event, _results = await _scan_login(plugin)
            text = _notified(plugin)[-1]
            self.assertIn("已同步 1 个卡池，新增 1 条记录（当前共 1 条）", text)
            self.assertIn("1 个卡池的履历暂时拉取失败，稍后发送 `fgo同步` 重试", text)

            client.history[HAKUNO_BANNER] = history_rows(HAKUNO_BANNER, 6, (2300700, 1), created_at=1_810_000)
            text = _texts(await self._run(plugin, FakeEvent(message_str="fgo同步"), "sync_now"))
            self.assertEqual(client.fetched[2:], [HAKUNO_BANNER])
            self.assertIn("新增 1 条记录（当前共 2 条）", text)

            # the game ending the session stops the run; what was fetched is kept
            client.root["cache"]["replaced"]["userGacha"][0]["num"] = 400
            client.history[CASTORIA_BANNER] = FgoError("游戏服务器拒绝了请求（gachadrawhistory，代码 88）", code="88")
            results = await self._run(plugin, FakeEvent(message_str="fgo同步"), "sync_now")
            self.assertTrue(results[1]["text"].endswith("同步中断：游戏服务器拒绝了请求（gachadrawhistory，代码 88）"))
            self.assertNotIn("已同步", results[1]["text"])
            self.assertIn("正在登录游戏同步", results[0]["text"])
            # the banner was not marked as fetched, so the next sync tries it again
            self.assertEqual(client.fetched[3:], [CASTORIA_BANNER])

    async def test_fresh_character_warning_for_a_probably_wrong_server(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            plugin, _ = self._make_plugin(tmpdir)
            root = toplogin_payload()
            game = root["cache"]["replaced"]["userGame"][0]
            game.update(lv=1, createdAt=int(time.time()) - 60)
            client = FakeClient(root, {})
            plugin._bili_auth, plugin._fgo_client = FakeAuth(), client
            _event, _results = await _scan_login(plugin)
            self.assertIn("看起来是刚创建的角色", _notified(plugin)[-1])
            self.assertIn("fgo登录 苹果", _notified(plugin)[-1])

    async def test_shutdown_stops_pending_logins_and_closes_clients(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            plugin, _ = self._make_plugin(tmpdir)
            auth, client = self._fake_game(plugin, (STATE_WAITING_SCAN, {}))
            # two QR sessions that nobody scans
            events = [
                FakeEvent(sender, "fgo登录", umo=f"aiocqhttp:FriendMessage:{sender}", group_id="", platform="aiocqhttp")
                for sender in ("10001", "10002")
            ]
            for event in events:
                await _collect(plugin.login(event))
            self.assertEqual(sorted(plugin._login_tasks_by_user), ["10001", "10002"])
            self.assertEqual(auth.created, 2)

            await plugin.terminate()
            self.assertEqual((plugin._login_tasks, plugin._login_tasks_by_user), (set(), {}))
            self.assertTrue(auth.closed and client.closed, "the plugin closes its HTTP clients on shutdown")
            self.assertEqual([event.bot.recalled for event in events], [[77001], [77001]], "QRs still waiting for a scan are recalled")
            self.assertIsNone(plugin._bili_auth)
            self.assertIsNone(plugin._fgo_client)
            # a real BiliAuth / FgoClient are closed through the same aclose() the plugin calls
            self.assertIs(PLUGIN_MOD.BiliAuth.aclose, PLUGIN_MOD.BiliAuth.close)
            self.assertIs(PLUGIN_MOD.FgoClient.aclose, PLUGIN_MOD.FgoClient.close)

    async def test_toplogin_files_sent_to_fgo_import(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            plugin, _ = self._make_plugin(tmpdir)
            await self._add_account(plugin)
            snapshot_file = self._write_file(tmpdir, "toplogin.json", json.dumps(toplogin_payload()))
            text = _texts(await self._run(plugin, FakeEvent(message_str="fgo导入", files=[snapshot_file]), "import_records"))
            self.assertIn("账号信息在 `fgo登录` 后会自动同步", text)

            payload = toplogin_payload()
            payload["cache"]["replaced"]["userGachaDrawHistory"] = [
                {"userId": USER_ID, "gachaId": HAKUNO_BANNER, "giftType": 1, "objectId": 2300700, "num": 1, "createdAt": 1_800_000},
                {"userId": USER_ID, "gachaId": HAKUNO_BANNER, "giftType": 2, "objectId": FILLER_CE, "num": 2, "createdAt": 1_800_000},
            ]
            text = _texts(await self._run(plugin, FakeEvent(message_str="fgo导入", files=[self._write_file(tmpdir, "chaldea-account-1.json", json.dumps(payload))]), "import_records"))
            self.assertIn("导入完成：新增 3 条（当前共 3 条）", text)
            records = _texts(await self._run(plugin, FakeEvent(message_str="fgo记录"), "show_records"))
            self.assertIn("岸波白野", records)
            self.assertIn("共 3 条", records)


class WholeHistoryCardsTests(HandlerTestCase):
    """Cards built from what the game keeps for the whole account history (图鉴 + banner counters)."""

    async def _bound_with_history(self, plugin: ChaldeaPlugin, payload: dict | None = None, now: int = 0) -> dict[str, Any]:
        await self._add_account(plugin)
        account = (await plugin.store.get_user("10001"))["accounts"][0]
        snapshot = parse_toplogin(payload or history_payload(), await plugin._game_data(), now=now)
        await plugin.snapshot_store.put("10001", account["key"], snapshot)
        return account

    async def test_cards_work_before_any_history_was_fetched(self) -> None:
        # a fresh sync: the game's counters and servant cards alone draw the curve and the list
        with tempfile.TemporaryDirectory() as tmpdir:
            plugin, templates = self._make_plugin(tmpdir)
            await self._bound_with_history(plugin, restored_payload(), now=1_900_000)
            results = await self._run(plugin, FakeEvent(message_str="fgo走势"), "show_trend")
            self.assertEqual(templates, ["gacha/trend.html"])
            ctx = plugin.card_contexts[-1]
            # with nothing on record all 356 summons are earlier ones, 7 ★5 servants among them
            self.assertEqual((ctx["lead"]["banners"], ctx["lead"]["pulls"], ctx["lead"]["five"], ctx["lead"]["unattributed"], ctx["localPulls"]), (4, 356, 7, 2, 0))
            self.assertEqual(
                {stat["label"]: stat["value"] for stat in ctx["stats"]},
                {"累计五星从者出率": "1.966%", "累计抽数": "356抽", "累计五星从者": "7骑"},
            )
            self.assertIn("按游戏计数", _texts(results))

            await self._run(plugin, FakeEvent(message_str="fgo记录 5星"), "show_records")
            self.assertEqual(templates[-1], "gacha/records.html")
            self.assertEqual((plugin.card_contexts[-1]["total"], plugin.card_contexts[-1]["restored"]), (7, 7))
            text = _texts(await self._run(plugin, FakeEvent(message_str="fgo记录"), "show_records"))
            self.assertIn("其中 8 条是召唤履历保留期之前获得的四星以上从者", text)
            self.assertEqual((plugin.card_contexts[-1]["total"], plugin.card_contexts[-1]["restored"]), (8, 8))

    async def test_analysis_pity_and_counts_read_the_game_counters(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            plugin, templates = self._make_plugin(tmpdir)
            # account data fetched after the recorded pulls, with counters and card dates
            await self._bound_with_history(plugin, restored_payload(), now=1_900_000_000)
            await self._import_text(plugin, "2026-11-24 21:30 @5001\n★5 阿尔托莉雅·卡斯特\n★3 龙脉 x9")
            await self._run(plugin, FakeEvent(message_str="fgo抽卡"), "show_analysis")
            self.assertEqual(templates[-1], "gacha/analysis.html")
            stats = {stat["label"]: stat for stat in plugin.card_contexts[-1]["stats"]}
            self.assertEqual((stats["总抽数"]["value"], stats["总抽数"]["sub"]), ("356", "本地记录 10 · 更早 346"))
            self.assertEqual(stats["五星从者"]["value"], "7")
            self.assertEqual((stats["本池已垫"]["value"], stats["本池已垫"]["sub"]), ("7抽", "最近抽取的卡池 · 游戏内计数"))
            target = plugin.card_contexts[-1]["target"]
            self.assertEqual((target["fromGame"], target["counter"], target["pulled"], target["lastUpPull"]), (True, 7, 330, 323))

            await self._run(plugin, FakeEvent(message_str="fgo保底"), "show_pity")
            self.assertEqual(templates[-1], "gacha/pity.html")
            ctx = plugin.card_contexts[-1]
            self.assertEqual((ctx["counter"], ctx["toPity"], ctx["lastUpPull"], ctx["fromGame"]), (7, 323, 323, True))
            self.assertIn("最后一次获得 UP：第 323 抽（游戏内计数）", PLUGIN_MOD.pity_text(ctx))

            await self._run(plugin, FakeEvent(message_str="fgo卡池统计"), "show_gacha_counts")
            ctx = plugin.card_contexts[-1]
            self.assertEqual(ctx["fiveSummary"], {"label": "五星从者", "value": "7 张 · UP 4 / 歪 1 · 未归属 2"})
            caster = next(row for row in ctx["rows"] if row["gachaId"] == CASTORIA_BANNER)
            # 10 on record and 330 in all; 1 ★5 on record, 2 by card time, 1 by the pickup counter
            self.assertEqual((caster["recorded"], caster["five"], caster["upFive"], caster["lastUpPull"], caster["streak"]), (10, 4, 3, 323, 7))

    async def test_five_star_card_reads_the_collection_without_local_records(self) -> None:
        self.assertEqual(ChaldeaPlugin.show_five._command_name, "fgo五星")
        self.assertEqual(ChaldeaPlugin.show_five._command_alias, {"fgo召唤统计"})
        with tempfile.TemporaryDirectory() as tmpdir:
            plugin, templates = self._make_plugin(tmpdir)
            await self._bound_with_history(plugin)
            # no summon record at all: the card still works, straight from the synced account data
            results = await self._run(plugin, FakeEvent(message_str="fgo五星"), "show_five")
            self.assertEqual(templates, ["gacha/five.html"])
            self.assertEqual(plugin.card_contexts[-1]["subtitle"], "按游戏图鉴统计 · 共 2 位")
            text = _texts(results)
            self.assertIn("历年召唤 356（4 个卡池 · 不含友情点）", text)
            self.assertIn("★★★★★ 阿尔托莉雅·卡斯特〔Caster〕 宝具3（持有 2 张） 累计获得 3 张", text)
            self.assertIn("已不在从者箱", text)

            await self._run(plugin, FakeEvent(message_str="fgo召唤统计"), "show_five")
            self.assertEqual(templates[-1], "gacha/five.html")
            await self._run(plugin, FakeEvent(message_str="fgo五星 4星"), "show_five")
            self.assertEqual((plugin.card_contexts[-1]["title"], plugin.card_contexts[-1]["nextTip"]), ("四星以上从者", ""))

    async def test_five_star_card_needs_account_data_or_records(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            plugin, templates = self._make_plugin(tmpdir)
            await self._add_account(plugin)
            results = await self._run(plugin, FakeEvent(message_str="fgo五星"), "show_five")
            self.assertEqual(templates, [])
            self.assertIn("还没有抽卡记录", _texts(results))

    async def test_banner_counts_card_newest_first_or_by_pulls(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            plugin, templates = self._make_plugin(tmpdir)
            await self._bound_with_history(plugin)
            await self._run(plugin, FakeEvent(message_str="fgo卡池统计"), "show_gacha_counts")
            ctx = plugin.card_contexts[-1]
            self.assertEqual(templates, ["gacha-counts/gacha-counts.html"])
            self.assertEqual((ctx["totalPulls"], ctx["bannerCount"], ctx["sortedByMost"]), (356, 4, False))
            self.assertIn("友情点 4,000 抽 · 不计入合计", _texts(await self._run(plugin, FakeEvent(message_str="fgo卡池统计"), "show_gacha_counts")))

            # "最多" sorts by pulls; the friend-point counter (4,000) stays at the end
            await self._run(plugin, FakeEvent(message_str="fgo卡池统计 最多"), "show_gacha_counts")
            ctx = plugin.card_contexts[-1]
            self.assertEqual((ctx["page"], ctx["sortedByMost"], ctx["nextTip"]), (1, True, ""))
            self.assertEqual([row["gachaId"] for row in ctx["rows"]], [CASTORIA_BANNER, GSSR_BANNER, HAKUNO_BANNER, 999, 1])
            # a page number past the end is clamped to the last page
            await self._run(plugin, FakeEvent(message_str="fgo卡池统计 最多 9"), "show_gacha_counts")
            self.assertEqual(plugin.card_contexts[-1]["page"], 1)

    async def test_trend_card_covers_the_whole_account_or_the_records_alone(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            plugin, templates = self._make_plugin(tmpdir)
            await self._bound_with_history(plugin)
            await self._import_text(plugin, "2026-11-24 21:30 @5001\n★5 阿尔托莉雅·卡斯特\n★3 龙脉 x9")
            await self._run(plugin, FakeEvent(message_str="fgo走势"), "show_trend")
            self.assertEqual(templates, ["gacha/trend.html"])
            ctx = plugin.card_contexts[-1]
            # 320 + 10 + 11 + 5 pulls of the four earlier banners, then the 10 recorded ones
            self.assertEqual((ctx["lead"]["banners"], ctx["lead"]["pulls"]), (4, 346))
            self.assertEqual(ctx["stats"][1]["value"], "356抽", "346 earlier pulls + 10 recorded")
            self.assertEqual(ctx["subtitle"], "累计出率，含更早的卡池")
            self.assertIn('class="lead"', ctx["chartSvg"])

            await self._run(plugin, FakeEvent(message_str="fgo走势 本地"), "show_trend")
            ctx = plugin.card_contexts[-1]
            self.assertEqual((ctx["lead"], ctx["subtitle"], ctx["stats"][1]["value"]), (None, "累计出率（仅本地记录）", "10抽"))

            # no synced account data: the records alone, as before
            await plugin.snapshot_store.clear("10001", "cn:a1")
            await self._run(plugin, FakeEvent(message_str="fgo走势"), "show_trend")
            self.assertEqual(plugin.card_contexts[-1]["stats"][1]["value"], "10抽")

    async def test_sync_reports_the_whole_history(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            plugin, _templates = self._make_plugin(tmpdir)
            plugin._bili_auth, plugin._fgo_client = FakeAuth(), FakeClient(history_payload(), {})
            _event, _results = await _scan_login(plugin)
            self.assertIn(
                "历年召唤 356 抽（4 个卡池，不含友情点） · 五星从者持有 2 张 / 累计获得 5 张",
                _notified(plugin)[-1],
            )
            # the 图鉴 numbers are part of the stored account data now
            snapshot = await plugin.snapshot_store.get("10001", "cn:a1")
            self.assertEqual(len(snapshot["collection"]), 3)


class PublicHandlerTests(HandlerTestCase):
    async def test_help_uses_text_if_cache_initialization_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            plugin, _ = self._make_plugin(tmpdir)
            del plugin._reply_card
            with patch.object(plugin, "_ensure_renderer", side_effect=PermissionError):
                result = _texts(await self._run(plugin, FakeEvent(message_str="fgo帮助"), "show_help"))
            self.assertIn("fgo信息", result)
            self.assertIn("fgo帮助 2", result)

    async def test_banners_and_upcoming(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            plugin, templates = self._make_plugin(tmpdir)
            now = 1_550_000
            time_fn = PLUGIN_MOD.time
            original = time_fn.time
            time_fn.time = lambda: now
            try:
                current = _texts(await self._run(plugin, FakeEvent(message_str="fgo卡池"), "show_banners"))
            finally:
                time_fn.time = original
            self.assertEqual(templates[-1], "banners/banners.html")
            self.assertIn("岸波白野", current)
            upcoming = _texts(await self._run(plugin, FakeEvent(message_str="fgo卡池预告"), "show_upcoming"))
            self.assertIn("卡池预告", upcoming)


class GameDataStoreTests(unittest.IsolatedAsyncioTestCase):
    async def test_store_loads_bundle_and_refreshes_through_mock_transport(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            from tests.fixtures import (
                raw_banners,
                raw_command_codes,
                raw_equips,
                raw_servants,
            )

            payloads = {
                "basic_servant.json": raw_servants(),
                "basic_equip.json": raw_equips(),
                "basic_command_code.json": raw_command_codes(),
                "nice_item.json": [],
                "nice_gacha.json": raw_banners(),
            }
            calls: list[str] = []

            def handler(request: httpx.Request) -> httpx.Response:
                calls.append(request.url.path)
                return httpx.Response(200, json=payloads[request.url.path.rsplit("/", 1)[-1]])

            write_json_private(root / "bundle" / "gamedata_CN.json", {"version": 1, "region": "CN", "updated_at": 1, "servants": [], "equips": [], "command_codes": [], "items": [], "gachas": []})
            store = GameDataStore(root / "cache", root / "bundle", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
            plugin = ChaldeaPlugin(FakeContext(), config={})
            plugin._game_data_store = store
            try:
                data = await plugin._game_data()
                self.assertTrue(data.is_empty())
                self.assertTrue(store.is_stale())
                task = store.schedule_refresh()
                self.assertIsNotNone(task)
                self.assertTrue(await asyncio.wait_for(task, timeout=5))
                self.assertEqual(len(calls), 5)
                data = store.current
                self.assertEqual(len(data.servants), 12)
                self.assertFalse(store.is_stale())
                self.assertIsNone(store.schedule_refresh())
                self.assertTrue((root / "cache" / "gamedata_CN.json").exists())
                self.assertEqual(oct((root / "cache" / "gamedata_CN.json").stat().st_mode & 0o777), "0o600")
            finally:
                await store.close()

    async def test_failed_refresh_backs_off_but_manual_refresh_still_runs(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            calls: list[str] = []

            def handler(request: httpx.Request) -> httpx.Response:
                calls.append(request.url.path)
                return httpx.Response(503)

            store = GameDataStore(root / "cache", root / "bundle", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
            try:
                await store.load()
                self.assertTrue(store.is_stale())
                self.assertFalse(await store.refresh())
                self.assertEqual(len(calls), 5)
                self.assertFalse(store.is_stale(), "automatic retries pause after a failure")
                self.assertIsNone(store.schedule_refresh())
                self.assertFalse(store.is_stale(now=time.time() + REFRESH_RETRY_SECONDS - 1))
                self.assertTrue(store.is_stale(now=time.time() + REFRESH_RETRY_SECONDS + 1))
                self.assertFalse(await store.refresh(), "a manual refresh ignores the pause")
                self.assertEqual(len(calls), 10)
                self.assertFalse((root / "cache" / "gamedata_CN.json").exists())
            finally:
                await store.close()

    async def test_supplement_banners_are_indexed_but_never_downloaded_or_cached(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            from tests.fixtures import (
                HAKUNO_BANNER,
                raw_banners,
                raw_command_codes,
                raw_equips,
                raw_servants,
            )
            from tests.test_gacha_extra import OLD_BANNER

            # Atlas Academy downloads the 岸波白野 banner without a pickup list; the supplement fills it in
            payloads = {
                "basic_servant.json": raw_servants(),
                "basic_equip.json": raw_equips(),
                "basic_command_code.json": raw_command_codes(),
                "nice_item.json": [],
                "nice_gacha.json": [dict(banner, featuredSvtIds=[]) if banner["id"] == HAKUNO_BANNER else banner for banner in raw_banners()],
            }
            calls: list[str] = []

            def handler(request: httpx.Request) -> httpx.Response:
                calls.append(request.url.path)
                return httpx.Response(200, json=payloads[request.url.path.rsplit("/", 1)[-1]])

            client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
            write_json_private(root / "bundle" / "gamedata_CN.json", {"version": 1, "region": "CN", "updated_at": 1, "servants": [], "equips": [], "command_codes": [], "items": [], "gachas": []})
            try:
                store = GameDataStore(root / "cache", root / "bundle", client=client)
                await store.load()
                self.assertIsNone(store.current.banner_by_id(OLD_BANNER["id"]), "no supplement file: nothing is added")
                self.assertTrue(await store.refresh())
                # a plugin update ships the supplement beside the bundle while the cache on disk is older
                fill = {"id": HAKUNO_BANNER, "feat": [2300700], "title": "限时 岸波白野推荐召唤", "src": "mooncell"}
                write_json_private(root / "bundle" / "gacha_extra_CN.json", {"version": 2, "region": "CN", "sources": [], "gachas": [OLD_BANNER, "junk"], "filled": [fill, "junk"]})
                store = GameDataStore(root / "cache", root / "bundle", client=client)
                loaded = await store.load()
                self.assertEqual(len(calls), 5, "loading from the cache downloads nothing")
                banner = loaded.banner_by_id(OLD_BANNER["id"])
                self.assertEqual((banner.name, banner.source), (OLD_BANNER["name"], OLD_BANNER["src"]))
                hakuno = loaded.banner_by_id(HAKUNO_BANNER)
                self.assertEqual((hakuno.featured_svt_ids, hakuno.display_name, hakuno.source), ((2300700,), "限时 岸波白野推荐召唤", "atlas"))
                self.assertTrue(await store.refresh())
                self.assertEqual(len(calls), 10, "the supplement is fetched from nowhere")
                self.assertEqual(store.current.banner_by_id(OLD_BANNER["id"]).name, OLD_BANNER["name"])
                self.assertEqual(store.current.banner_by_id(HAKUNO_BANNER).display_name, "限时 岸波白野推荐召唤")
                cached = json.loads((root / "cache" / "gamedata_CN.json").read_text(encoding="utf-8"))
                self.assertNotIn(OLD_BANNER["id"], [entry["id"] for entry in cached["gachas"]], "the cache stays a pure Atlas Academy snapshot")
                self.assertEqual(next(entry for entry in cached["gachas"] if entry["id"] == HAKUNO_BANNER)["feat"], [], "nor does the cache learn of the fill")
            finally:
                await store.close()
                await client.aclose()

    async def test_missing_storage_files_are_silent_and_created_private(self) -> None:
        import astrbot_plugin_chaldea.core.storage as store_module

        logged: list[tuple[str, str]] = []

        class Recorder:
            def __getattr__(self, level: str):
                return lambda fmt, *args: logged.append((level, str(fmt)))

        original = store_module.logger
        store_module.logger = Recorder()
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                gacha = GachaStore(root=Path(tmpdir))
                snapshots = SnapshotStore(root=Path(tmpdir))
                self.assertEqual(await gacha.get("u1", "cn:a1"), {"updated_at": 0, "records": [], "sync": {"banners": {}, "updated_at": 0, "order": 0}})
                self.assertIsNone(await snapshots.get("u1", "cn:a1"))
                self.assertEqual(logged, [])
                await gacha.merge("u1", "cn:a1", [{"ts": 1, "svt_id": 9400010, "name": "顽强", "rarity": 1, "kind": KIND_EQUIP, "n": 0}])
                self.assertEqual(len((await gacha.get("u1", "cn:a1"))["records"]), 1)
                self.assertEqual(logged, [])
        finally:
            store_module.logger = original

    async def test_there_is_only_the_cn_store(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            plugin = ChaldeaPlugin(FakeContext(), config={"gamedata_ttl": 48})
            plugin._plugin_root = lambda: Path(tmpdir)  # type: ignore[method-assign]
            store = await plugin._data_store()
            self.assertEqual(store.region, "CN")
            self.assertEqual(store.ttl, 48 * 3600)
            self.assertIs(store, await plugin._data_store())
            await plugin.terminate()
            self.assertIsNone(plugin._game_data_store)


if __name__ == "__main__":
    unittest.main()
