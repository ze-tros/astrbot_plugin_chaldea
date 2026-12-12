"""Smoke test against the real AstrBot package.

The unit tests run on lightweight stubs. This script imports the genuine ``astrbot``
package, validates metadata and config the way the plugin manager does, registers the
plugin through the real decorator machinery, drives commands through the real
``CommandFilter`` and renders cards with the local t2i service.

The QR login is exercised end to end with the real message classes: a real login QR is
requested from the biligame SDK (network), turned into a PNG and sent through the OneBot
code path with a stand-in bot object. Nobody scans it in a smoke test, so the steps after
the scan (game login, account data, summon history) are fed by scripted stand-ins.

Run it with AstrBot's own Python environment (a local t2i service is needed for rendering):

    python scripts/smoke_real.py [--keep] [--skip-live]

Everything is written under a scratch directory (``ASTRBOT_ROOT``), so the running
bot and its data are never touched. Pass ``--keep`` to keep the rendered cards. Use ``--skip-live`` to skip the live QR request.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import stat
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
MODULE_PREFIX = "astrbot_plugin_chaldea.main"
AUTH = {"uid": "42", "access_key": "smoke-access-key", "uname": "冒烟B站号"}


def _describe(results: list[Any]) -> tuple[str, list[str]]:
    """Flatten handler results into ``(text, image_paths)``."""
    from astrbot.core.message.components import File, Image, Plain

    texts: list[str] = []
    images: list[str] = []
    for result in results:
        if isinstance(result, str):
            texts.append(result)
            continue
        for segment in getattr(result, "chain", result):
            if isinstance(segment, Plain):
                texts.append(segment.text)
            elif segment is None:
                continue
            elif isinstance(segment, Image):
                images.append(segment.path or segment.file or "")
            elif isinstance(segment, File):
                texts.append(f"[file {segment.name} -> {segment.file_ or segment.url}]")
            else:
                texts.append(f"[{type(segment).__name__}]")
    return "\n".join(texts), images


class FakeBot:
    """Stand-in for the aiocqhttp bot object the QR message is sent through."""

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


class FakeAuth:
    """Scan result and QR ticket are scripted; no account is involved."""

    def __init__(self) -> None:
        self.polls = 0

    async def create_qr(self) -> dict:
        return {"ticket": "smoke-ticket", "url": "https://game.bilibili.com/sdk/scanH5/?ticket=smoke-ticket"}

    async def poll(self, ticket: str) -> tuple[str, dict]:
        # plain state names: under the plugin manager the package is imported as data.plugins.*
        self.polls += 1
        return ("authorized", AUTH) if self.polls >= 2 else ("waiting_scan", {})

    async def aclose(self) -> None:
        return None


class FakeGameClient:
    """Hands out the demo ``toplogin`` and the summon history of one banner."""

    def __init__(self, root: dict[str, Any]) -> None:
        self.root = root
        self.logins: list[tuple[str, str]] = []
        self.fetched: list[int] = []

    async def refresh_app_version(self) -> str:
        return "2.129.0"

    async def login(self, credential: dict, server: str):
        self.logins.append((credential["access_key"], server))
        return object(), self.root

    async def draw_history(self, session: object, gacha_id: int) -> list[dict]:
        self.fetched.append(gacha_id)
        return self.root["cache"]["replaced"]["userGachaDrawHistory"]

    async def aclose(self) -> None:
        return None


async def _run(scratch: Path) -> int:
    from astrbot.api import AstrBotConfig
    from astrbot.core.message.components import File, Plain
    from astrbot.core.platform.astrbot_message import AstrBotMessage, Group, MessageMember
    from astrbot.core.platform.astr_message_event import AstrMessageEvent
    from astrbot.core.platform.message_type import MessageType
    from astrbot.core.platform.platform_metadata import PlatformMetadata
    from astrbot.core.star.filter.command import CommandFilter
    from astrbot.core.star.star_handler import EventType, star_handlers_registry
    from astrbot.core.star.star_manager import PluginManager

    import astrbot_plugin_chaldea  # noqa: F401  (registers the Star subclass)
    from astrbot_plugin_chaldea import main as plugin_main
    from astrbot_plugin_chaldea.core.bili_auth import BiliAuthError

    checks: list[tuple[str, bool, str]] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        checks.append((name, bool(ok), detail))
        print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))

    # 1. metadata, exactly as the plugin manager reads it
    metadata = PluginManager._load_plugin_metadata(str(PLUGIN_ROOT))
    check(
        "metadata.yaml",
        metadata is not None
        and metadata.name == "astrbot_plugin_chaldea"
        and str(metadata.version) == plugin_main.PLUGIN_VERSION
        and metadata.display_name == "FGO 迦勒底档案室",
        f"{getattr(metadata, 'name', None)} v{getattr(metadata, 'version', None)} astrbot_version={getattr(metadata, 'astrbot_version', None)}",
    )

    # 2. config schema -> defaults
    schema = json.loads((PLUGIN_ROOT / "_conf_schema.json").read_text(encoding="utf-8"))
    config = AstrBotConfig(
        config_path=str(scratch / "config" / "astrbot_plugin_chaldea_config.json"), schema=schema
    )
    check(
        "_conf_schema.json",
        config.get("render_timeout") == 30000
        and config.get("gamedata_ttl") == 24
        and config.get("show_bilibili_in_group") is False
        and config.get("max_accounts") == 5
        and config.get("pending_file_minutes") == 15,
        f"keys={sorted(config.keys())}",
    )

    # 3. handlers registered through the real decorators
    handlers = [
        handler
        for handler in star_handlers_registry.get_handlers_by_event_type(EventType.AdapterMessageEvent)
        if handler.handler_module_path == MODULE_PREFIX
    ]
    commands: dict[str, CommandFilter] = {}
    custom = []
    for handler in handlers:
        for event_filter in handler.event_filters:
            if isinstance(event_filter, CommandFilter):
                for name in [event_filter.command_name, *event_filter.alias]:
                    commands[name] = event_filter
            else:
                custom.append(event_filter)
    expected = {
        "fgo帮助", "fgo", "fgo账号", "fgo登录", "fgo绑定", "fgo绑定账号", "fgo扫码登录", "fgo同步", "fgo刷新", "fgo同步记录",
        "fgo切换账号", "fgo删除账号", "fgo改名", "fgo资源", "fgo信息", "fgo从者箱", "fgo素材", "fgo卡池统计", "fgo导入",
        "fgo抽卡", "fgo保底", "fgo目标", "fgo记录", "fgo五星", "fgo召唤统计", "fgo导出", "fgo清空记录", "fgo欧非榜", "fgo卡池",
        "fgo卡池预告", "fgo更新数据",
    }
    removed = {"fgo添加账号", "fgo导入快照", "fgo导入账号", "fgo快照导入"}
    check(
        "command registration (scan login only, no snapshot import)",
        expected <= set(commands) and not (removed & set(commands)) and len(custom) == 1,
        f"{len(handlers)} handlers, {len(commands)} names/aliases, custom filters={len(custom)}",
    )

    class MinimalContext:
        def __init__(self) -> None:
            self.sent: list[tuple[str, Any]] = []

        async def send_message(self, umo: str, chain: Any) -> None:
            self.sent.append((umo, chain))

    context = MinimalContext()
    plugin = plugin_main.ChaldeaPlugin(context, config=config)  # type: ignore[arg-type]
    # keep the poller fast; the real interval is 2 s
    plugin_main.QR_POLL_INTERVAL = 0.05
    await plugin.initialize()
    await asyncio.sleep(1.5)

    meta = PlatformMetadata(name="aiocqhttp", description="smoke", id="aiocqhttp")
    rendered: list[str] = []

    def make_event(
        text: str,
        sender: str = "10001",
        private: bool = True,
        components: list[Any] | None = None,
        bot: FakeBot | None = None,
    ) -> AstrMessageEvent:
        message = AstrBotMessage()
        message.type = MessageType.FRIEND_MESSAGE if private else MessageType.GROUP_MESSAGE
        message.self_id = "90001"
        message.session_id = sender if private else "777"
        message.message_id = uuid.uuid4().hex[:8]
        message.sender = MessageMember(user_id=sender, nickname="smoke")
        message.message = components if components is not None else [Plain(text)]
        message.message_str = text
        message.raw_message = {}
        if not private:
            message.group = Group(group_id="777", group_name="smoke")
        event = AstrMessageEvent(text, message, meta, message.session_id)
        event.is_at_or_wake_command = True
        if bot is not None:
            event.bot = bot  # type: ignore[attr-defined]
        return event

    async def run_handler(event: AstrMessageEvent, name: str) -> list[Any]:
        handler = next(item for item in handlers if item.handler_name == name)
        params = event.get_extra("parsed_params", {})
        results: list[Any] = []
        async for item in handler.handler(plugin, event, **params):
            results.append(item)
        return results

    def note_images(results: list[Any]) -> tuple[str, list[str]]:
        text, images = _describe(results)
        for image in images:
            if image.startswith("file://"):
                image = image[7:]
            if image and os.path.isfile(image):
                rendered.append(image)
        return text, images

    async def say(text: str, **kwargs: Any) -> tuple[str, list[str], int]:
        event = make_event(text, **kwargs)
        activated = [
            handler
            for handler in handlers
            if all(event_filter.filter(event, config) for event_filter in handler.event_filters)
        ]
        results: list[Any] = []
        for handler in activated:
            params = event.get_extra("parsed_params", {})
            async for item in handler.handler(plugin, event, **params):
                results.append(item)
        text_out, images = note_images(results)
        return text_out, images, len(activated)

    async def card(command: str, marker: str, **kwargs: Any) -> None:
        """A card command succeeds when it activates one handler and renders an image (or falls back to text)."""
        before = len(rendered)
        text, _, count = await say(command, **kwargs)
        produced = rendered[before:]
        ok = count == 1 and (bool(produced) or marker in text)
        if produced:
            ok = ok and all(os.path.getsize(path) > 20_000 for path in produced)
        check(command, ok, f"{len(produced)} image(s)" + (f" · {text[:50]!r}" if text else ""))

    def notifications() -> list[str]:
        out: list[str] = []
        for _umo, chain in context.sent:
            text = "".join(
                segment.text if isinstance(segment, Plain) else f"[{type(segment).__name__}]" for segment in chain.chain
            )
            out.append(text)
        return out

    data_root = scratch / "data" / "plugin_data" / "astrbot_plugin_chaldea"

    # 4. real command matching. AstrBot strips the wake prefix before handlers run,
    #    so message_str is the bare command here.
    text, _, count = await say("fgo信息")
    check("fgo信息 without account", count == 1 and "还没有绑定 FGO 账号" in text and "fgo登录" in text, text[:50])
    text, _, count = await say("fgo不存在")
    check("unknown command activates nothing", count == 0)
    text, _, count = await say("fgo登录 日服")
    check("fgo登录 rejects other servers", count == 1 and "暂只支持 FGO 国服" in text, text[:50])
    text, _, count = await say("fgo同步")
    check("fgo同步 without account", count == 1 and "还没有绑定 FGO 账号" in text, text[:50])

    # 5. a real login QR from the biligame SDK, rendered to PNG with the plugin's own code
    if "--skip-live" not in sys.argv:
        auth = plugin._get_auth()
        try:
            live = await asyncio.wait_for(auth.create_qr(), timeout=40)
            png = plugin._qr_png(live["url"])
            check(
                "live SDK: login QR requested and rendered",
                bool(live["ticket"]) and png[:8] == b"\x89PNG\r\n\x1a\n" and len(png) > 1000,
                f"png={len(png)} bytes",
            )
            state, credential = await asyncio.wait_for(auth.poll(live["ticket"]), timeout=40)
            check(
                "live SDK: unscanned ticket reports waiting",
                state in ("waiting_scan", "expired") and not credential,
                f"state={state}",
            )
        except (BiliAuthError, asyncio.TimeoutError) as exc:
            print(f"[SKIP] live SDK QR check (network): {exc}")
        finally:
            await auth.close()
            plugin._bili_auth = None

    # 6. scan login in a group: QR + warning through the OneBot path, recall after completion
    game = FakeGameClient(_demo_toplogin())
    plugin._bili_auth, plugin._fgo_client = FakeAuth(), game
    bot = FakeBot()
    event = make_event("fgo登录 主号 安卓", private=False, bot=bot)
    results = await run_handler(event, "login")
    check(
        "fgo登录 (group) sends QR + warning via OneBot and stops the event",
        not results
        and event.is_stopped()
        and len(bot.sent) == 1
        and bot.sent[0]["group_id"] == 777
        and str(bot.sent[0]["message"][0]["data"]["file"]).startswith("base64://iVBORw0KGgo")
        and "群聊中扫码" in bot.sent[0]["message"][1]["data"]["text"]
        and "命运-冠位指定" in bot.sent[0]["message"][1]["data"]["text"],
        f"{len(results)} yielded, bot.sent={len(bot.sent)}",
    )
    await asyncio.wait_for(asyncio.shield(plugin._login_tasks_by_user["10001"]), timeout=10)
    notes = notifications()
    check(
        "fgo登录 completes: game login + account data + summon history",
        len(notes) == 2
        and notes[0] == "授权成功，正在登录游戏并拉取数据，请稍候…"
        and "主号 · 冒烟御主（Lv.120）· 安卓B服" in notes[1]
        and "召唤履历：已同步 1 个卡池，新增 3 条记录（当前共 3 条）" in notes[1]
        and context.sent[0][0] == event.unified_msg_origin,
        notes[-1].replace("\n", " | ")[:150],
    )
    check("QR message is recalled after the login", bot.recalled == [77001], str(bot.recalled))
    check("game client logged in with the bound credential and server", game.logins == [("smoke-access-key", "android")], str(game.logins))

    user = await plugin.store.get_user("10001")
    account = user["accounts"][0] if user and user["accounts"] else None
    credential = await plugin.credential_store.get("10001", account["key"]) if account else None
    credential_files = list((data_root / "credentials").glob("*.json"))
    check(
        "account + credential stored (credential private, outside accounts.json)",
        account is not None
        and (account["name"], account["server"], account["bili_uid"], account["bili_name"], account["master"]) == ("主号", "android", "42", "冒烟B站号", "冒烟御主")
        and credential is not None
        and credential["access_key"] == "smoke-access-key"
        and len(credential["device_id"]) == 32
        and credential["last_login_at"] > 0
        and len(credential_files) == 1
        and stat.S_IMODE(credential_files[0].stat().st_mode) == 0o600
        and "smoke-access-key" not in plugin.store.path.read_text(encoding="utf-8"),
        f"accounts={[(entry['name'], entry['server']) for entry in user['accounts']] if user else None}",
    )
    snapshot = await plugin.snapshot_store.get("10001", account["key"])
    check("account data (toplogin) stored as the snapshot", bool(snapshot) and snapshot["master"]["lv"] == 120 and snapshot["captured_at"] > 0)
    check(
        "sync summary reports the whole-history numbers (图鉴 + banner counters)",
        "历年召唤 10 抽（1 个卡池，不含友情点） · 五星从者持有 1 张 / 累计获得 3 张" in notes[1]
        and "另有 1 个友情点 / 未知卡池不拉取履历" in notes[1],
        notes[1].replace("\n", " | ")[-150:],
    )
    check(
        "the 图鉴 table is part of the stored account data",
        bool(snapshot) and [row["svt_id"] for row in snapshot["collection"]] == [504500] and snapshot["collection"][0]["total_get"] == 3,
        f"collection={len((snapshot or {}).get('collection') or [])}",
    )

    # 7. the account cards work off the synced data
    await card("fgo信息", "Lv.120")
    await card("fgo从者箱 5星", "从者箱")
    await card("fgo素材", "素材库存")
    await card("fgo卡池统计", "卡池召唤统计")
    game_data = await plugin._game_data()
    counts_text = plugin_main.gacha_counts_text(plugin_main.build_gacha_counts_context(snapshot, game_data))
    check(
        "fgo卡池统计 leaves friend-point summons out of the total",
        "共 10 抽，涉及 1 个卡池" in counts_text and "友情点 777 抽 · 不计入合计" in counts_text,
        counts_text.replace("\n", " | ")[:130],
    )
    most_text = plugin_main.gacha_counts_text(plugin_main.build_gacha_counts_context(snapshot, game_data, most=True))
    most_rows = [line.strip() for line in most_text.splitlines()[4:6]]  # line 3 is the ★5 chip
    check(
        "fgo卡池统计 最多 keeps the friend-point counter at the end",
        most_rows[0].startswith("10 抽") and "777 抽" in most_rows[1] and "[友情点]" in most_rows[1],
        " | ".join(most_rows)[:110],
    )
    check(
        "fgo卡池统计 counts the ★5 the 图鉴 says were summoned; ones no banner claims are said so",
        "五星从者 1 张 · UP 0 / 歪 0 · 未归属 1" in counts_text,
        counts_text.splitlines()[3] if len(counts_text.splitlines()) > 3 else counts_text[:80],
    )

    text, _, count = await say("fgo账号")
    check("fgo账号 lists the bound account", count == 1 and "主号（安卓B服 · 好友码 123456789012" in text and "记录 3 条" in text, text.replace("\n", " | ")[:110])

    text, _, count = await say("fgo同步")
    check(
        "fgo同步 logs in again without refetching unchanged banners",
        count == 1 and text.startswith("正在登录游戏同步") and "召唤履历：没有需要更新的卡池。" in text and game.fetched == [5003754] and len(game.logins) == 2,
        text.replace("\n", " | ")[-90:],
    )

    # 8. records: manual import still works next to the synced history
    body = "\n".join([
        "2026-11-24 21:30 @5003754",
        "★5 阿尔托莉雅·卡斯特",
        "★4 万华镜 x2",
        "★3 龙脉 x7",
    ])
    text, _, _ = await say("fgo导入 " + body)
    check("fgo导入 (text)", "新增 10 条（当前共 13 条）" in text, text.replace("\n", " ")[:70])
    text, _, _ = await say("fgo导入 " + body)
    check("fgo导入 is idempotent", "没有新增记录" in text, text[:40])

    await card("fgo帮助", "指令一览")
    help_ctx = plugin_main.build_help_context()
    help_titles = " ".join(item["title"] for group in help_ctx["helpGroup"] for item in group["list"])
    check(
        "help lists scan login and none of the removed entry points",
        "fgo登录" in help_titles
        and "fgo同步" in help_titles
        and not {"fgo添加账号", "fgo导入快照", "日服", "美服", "台服", "韩服", "toplogin"} & {
            word for word in ("fgo添加账号", "fgo导入快照", "日服", "美服", "台服", "韩服", "toplogin") if word in help_titles
        },
        f"{len(help_ctx['helpGroup'])} groups",
    )

    await card("fgo帮助 2", "fgo删除账号")
    await card("fgo抽卡", "抽卡分析")
    await card("fgo保底", "确定召唤进度")
    await card("fgo记录 5星", "抽卡记录 · 5星")
    await card("fgo五星", "五星从者")
    five_out = plugin_main.five_text(plugin_main.build_five_context({"records": []}, account, game_data, snapshot=snapshot))
    check(
        "fgo五星 takes held / ever-obtained from the game's 图鉴 and splits off the summoned copies",
        "按游戏图鉴统计 · 共 1 位" in five_out
        and "阿尔托莉雅·卡斯特〔Caster〕 宝具1（持有 1 张） 累计获得 3 张（召唤获得 1 张）" in five_out,
        five_out.replace("\n", " | ")[:150],
    )
    _text, _, alias_count = await say("fgo召唤统计 4星")
    check("fgo召唤统计 alias and the 4星 filter are bound", alias_count == 1, f"{alias_count} handler(s)")
    await card("fgo走势", "五星出率走势")
    await card("fgo出率曲线", "五星出率走势")  # alias
    # the banner's counter says 330 more summons happened before the recorded ones, and its
    # pickup ★5 counter that 2 more copies of 阿尔托莉雅·卡斯特 came out of them (the records
    # already show 2, so the 图鉴 counts 4 summoned in all)
    stored_records = (await plugin.gacha_store.get("10001", account["key"]))["records"]
    trend_result = plugin_main.analyze(stored_records, game_data)
    earlier = {
        **snapshot,
        "collection": [{**row, "get_num": 4} for row in snapshot["collection"]],
        "gacha_counts": [dict(entry) for entry in snapshot["gacha_counts"]],
    }
    banner_counter = next(entry for entry in earlier["gacha_counts"] if entry["gacha_id"] == 5003754)
    banner_counter.update(num=banner_counter["num"] + 330, pickup_get=4, pickup_lose=5)
    trend = plugin_main.build_trend_context(trend_result, account, game_data, snapshot=earlier)
    local = plugin_main.build_trend_context(trend_result, account, game_data, snapshot=earlier, include_history=False)
    covered = sum(1 for record in stored_records if int(record.get("banner_id") or 0) == 5003754)
    earlier_pulls = 10 + 330 - covered  # the banner's counter minus the pulls the records already hold
    recorded_five = trend_result["five_servants"]
    whole_pulls = earlier_pulls + len(stored_records)
    whole_five = recorded_five + 2
    check(
        "fgo走势: each earlier banner is one point at its real rate, then the recorded pulls",
        trend["lead"] is not None
        and (trend["lead"]["banners"], trend["lead"]["pulls"], trend["lead"]["five"], trend["lead"]["unattributed"]) == (1, earlier_pulls, 2, 0)
        and trend["chartSvg"].count('class="lead-mark"') == 1
        and 'class="lead"' in trend["chartSvg"]
        and 'class="split"' in trend["chartSvg"]
        and earlier_pulls > 0
        and trend["stats"][0]["value"] == f"{whole_five / whole_pulls * 100:.3f}%"
        and trend["stats"][1]["value"] == f"{whole_pulls}抽"
        and trend["recentFives"][0]["pull"] == earlier_pulls + trend_result["five_history"][0]["pull"]
        and local["lead"] is None
        and 'class="lead"' not in local["chartSvg"]
        and local["stats"][1]["value"] == f"{len(stored_records)}抽",
        f"lead={trend['lead'] and (trend['lead']['banners'], trend['lead']['pulls'], trend['lead']['five'])} · {trend['stats'][0]['value']}",
    )
    trend_text_out = plugin_main.trend_text(trend)
    check(
        "fgo走势 text fallback names the source and no longer calls the stretch an estimate",
        f"更早的卡池：1 个，共 {earlier_pulls} 抽，五星从者 2 个" in trend_text_out
        and "按游戏计数" in trend_text_out
        and "估算" not in trend_text_out,
        trend_text_out.replace("\n", " | ")[:150],
    )
    analysis = plugin_main.build_analysis_context(trend_result, account, game_data, snapshot=earlier)
    restored = plugin_main.build_record_context(trend_result, account, game_data, rarity=5, snapshot=earlier)
    five_star_rows = sum(1 for record in stored_records if int(record.get("rarity") or 0) == 5)  # ★5 craft essences included
    check(
        "fgo抽卡 and fgo记录 count the summons older than the history",
        analysis["stats"][0] == {"label": "总抽数", "value": str(whole_pulls), "sub": f"本地记录 {len(stored_records)} · 更早 {earlier_pulls}"}
        and analysis["stats"][1]["value"] == str(whole_five)
        and (restored["total"], restored["restored"]) == (five_star_rows + 2, 2)
        and all(row["source"] == "卡池计数" and row["time"] == "时间未记录" for row in restored["rows"] if row["source"]),
        f"{analysis['stats'][0]} · records={restored['total']}/{restored['restored']}",
    )
    _text, _, local_count = await say("fgo走势 本地")
    check("fgo走势 本地 is bound", local_count == 1, f"{local_count} handler(s)")
    named = await plugin._card_account(make_event("fgo抽卡"), account)
    check("cards name the account by in-game master name and QQ number", named["name"] == "冒烟御主（10001）", named["name"])

    text, _, _ = await say("fgo目标 5003754")
    check("fgo目标", "目标卡池已设为：5003754" in text, text[:70])
    text, _, _ = await say("fgo资源")
    check(
        "fgo资源 shows the synced resources (not an empty ledger)",
        "资源（同步于" in text and "圣晶石 600（无偿 600 · 有偿 0）" in text and "呼符 20" in text and "约可抽 240 抽：十一连 20 次（220 抽），呼符 20" in text,
        text.replace("\n", " | ")[:110],
    )
    text, _, _ = await say("fgo资源 圣晶石 1200 呼符 30")
    check("fgo资源 (manual note)", "圣晶石 1,200 · 呼符 30" in text and "约可抽 470 抽" in text and "手动记录于" in text, text.replace("\n", " | ")[:110])

    # 9. a file message is picked up by the custom filter, then its 召唤履历 imported by fgo导入
    history_file = scratch / "chaldea-account-1-demo.json"
    history_file.write_text(json.dumps(_demo_toplogin(), ensure_ascii=False), encoding="utf-8")
    text, _, count = await say("", components=[File(name=history_file.name, file=str(history_file))])
    check("file message triggers the custom filter", count == 1 and "已收到" in text and "fgo导入" in text, text[:60])
    text, _, _ = await say("fgo导入")
    check("fgo导入 (pending file)", "没有新增记录" in text and "当前共 13 条" in text, text.replace("\n", " ")[:90])

    # 10. public data, leaderboard and export
    await card("fgo卡池", "当前卡池")
    await card("fgo卡池预告", "卡池预告")
    await card("fgo欧非榜", "欧非榜")

    text, _, _ = await say("fgo更新数据")
    check("fgo更新数据 refreshes from Atlas Academy", "游戏数据已更新：从者 " in text and "礼装 " in text, text.replace("\n", " ")[:80])

    before_files = set(scratch.rglob("fgo_records_*.json"))
    text, _, _ = await say("fgo导出")
    exported = [path for path in scratch.rglob("fgo_records_*.json") if path not in before_files]
    ok = len(exported) == 1 and len(json.loads(exported[0].read_text(encoding="utf-8"))["records"]) == 13
    check("fgo导出 writes a JSON file", ok, f"{[path.name for path in exported]} {text[:60]}")

    text, _, _ = await say("fgo删除账号 1")
    check(
        "fgo删除账号 removes profile, credential and data",
        "已删除 主号、其登录凭据及本地数据" in text
        and not list((data_root / "credentials").glob("*.json"))
        and await plugin.credential_store.get("10001", account["key"]) is None
        and await plugin.snapshot_store.get("10001", account["key"]) is None,
        text[:40],
    )

    await plugin.terminate()
    failures = [name for name, ok, _ in checks if not ok]
    print(f"\n{len(checks) - len(failures)}/{len(checks)} checks passed; {len(rendered)} card(s) rendered")
    if rendered:
        print("cards:")
        for path in rendered:
            print("  ", path)
    return 1 if failures else 0


def _demo_toplogin() -> dict[str, Any]:
    """A tiny toplogin-shaped payload using well-known CN ids (阿尔托莉雅·卡斯特, 万华镜)."""
    return {
        "response": [{"nid": "login", "resCode": "00", "usk": "demo"}],
        "cache": {
            "serverTime": int(time.time()),
            "replaced": {
                "userGame": [{
                    "userId": 1, "name": "冒烟御主", "lv": 120, "exp": 0, "qp": 123456789, "stone": 600,
                    "freeStone": 600, "chargeStone": 0, "actMax": 138, "actRecoverAt": 0, "carryOverActPoint": 0,
                    "costMax": 110, "friendCode": "123456789012", "mana": 30, "rarePri": 0, "svtKeep": 100,
                    "svtEquipKeep": 100, "createdAt": 1_500_000_000,
                }],
                "tblUserGame": [{"userId": 1, "friendPoint": 1000}],
                "userLogin": [{"userId": 1, "seqLoginCount": 3, "totalLoginCount": 100, "lastLoginAt": 0}],
                "userItem": [{"itemId": 4001, "num": 20}, {"itemId": 6501, "num": 99}],
                "userSvt": [{
                    "id": 1, "svtId": 504500, "limitCount": 4, "lv": 90, "skillLv1": 10, "skillLv2": 10,
                    "skillLv3": 10, "treasureDeviceLv1": 1, "exceedCount": 0, "hp": 1, "atk": 1, "isLock": 0,
                }],
                # the 图鉴: one copy held, three ever obtained
                "userSvtCollection": [{
                    "userId": 1, "svtId": 504500, "status": 2, "getNum": 1, "totalGetNum": 3, "treasureDeviceLv1": 1,
                    "createdAt": 1_500_000_000, "updatedAt": 1_700_000_000,
                }],
                "userGacha": [
                    {"userId": 1, "gachaId": 5003754, "num": 10, "createdAt": 0},
                    {"userId": 1, "gachaId": 1, "num": 777, "createdAt": 1},
                ],
                # the in-game 召唤履历 (gachadrawhistory response): three cards below
                "userGachaDrawHistory": [
                    {"gachaId": 5003754, "userGachaHistoryId": 1, "giftType": 1, "objectId": 504500, "num": 1, "createdAt": 1795431000},
                    {"gachaId": 5003754, "userGachaHistoryId": 1, "giftType": 2, "objectId": 9400340, "num": 2, "createdAt": 1795431000},
                ],
            },
        },
        "sign": "demo",
    }


def main() -> int:
    keep = "--keep" in sys.argv
    scratch = Path(tempfile.mkdtemp(prefix="chaldea_smoke_"))
    os.environ["ASTRBOT_ROOT"] = str(scratch)
    if str(PLUGIN_ROOT.parent) not in sys.path:
        sys.path.insert(0, str(PLUGIN_ROOT.parent))
    os.chdir(scratch)
    try:
        return asyncio.run(_run(scratch))
    finally:
        if keep:
            print(f"scratch kept at {scratch}")
        else:
            shutil.rmtree(scratch, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
