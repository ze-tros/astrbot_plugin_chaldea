"""Load the plugin through AstrBot's real PluginManager in an isolated data root.

``smoke_real.py`` drives the handlers directly. This script goes one level up and hands
the plugin to the genuine plugin manager, exactly as the dashboard does on start-up:

- discovery under ``data/plugins`` and import as ``data.plugins.astrbot_plugin_chaldea.main``
- requirements check, metadata / version-range validation, config file creation
- handler binding to the plugin instance, ``initialize()`` / ``terminate()``
- the dashboard's "disable" and "enable" actions
- a B 站 scan login driven through the manager-bound handler (the scan and the game
  steps are scripted stand-ins from ``smoke_real.py``; no account is involved)

Everything lives under a scratch ``ASTRBOT_ROOT`` (the plugin directory is symlinked into
it), so the running bot, its config and its database are never touched.

Run with AstrBot's own Python environment (a local t2i service is needed for the render check):

    python scripts/smoke_manager.py [--keep]
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import uuid
from pathlib import Path
from typing import Any

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
PLUGIN_DIR_NAME = PLUGIN_ROOT.name
MODULE_PATH = f"data.plugins.{PLUGIN_DIR_NAME}.main"


def _load_smoke_real() -> Any:
    """Reuse the scripted stand-ins of ``smoke_real.py`` without running it."""
    spec = importlib.util.spec_from_file_location("chaldea_smoke_real", PLUGIN_ROOT / "scripts" / "smoke_real.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class MinimalContext:
    """The slice of ``Context`` the plugin manager and the login flow use."""

    _star_manager: Any = None

    def __init__(self) -> None:
        try:
            from astrbot.core.star.plugin_service import PluginServiceRegistry
        except ModuleNotFoundError:
            pass  # Older AstrBot versions do not have a plugin service registry.
        else:
            self.service = PluginServiceRegistry()
        self._stars: list[Any] = []
        self.sent: list[Any] = []

    async def send_message(self, umo: str, chain: Any) -> None:
        self.sent.append((umo, chain))

    def get_registered_star(self, name: str) -> Any:
        return next((metadata for metadata in self._stars if metadata.name == name), None)

    def get_all_stars(self) -> list[Any]:
        return list(self._stars)


def _describe(results: list[Any]) -> tuple[str, list[str]]:
    from astrbot.core.message.components import Image, Plain

    texts: list[str] = []
    images: list[str] = []
    for result in results:
        if isinstance(result, str):
            texts.append(result)
            continue
        for segment in getattr(result, "chain", result):
            if isinstance(segment, Plain):
                texts.append(segment.text)
            elif isinstance(segment, Image):
                images.append(segment.path or segment.file or "")
    return "\n".join(texts), images


async def _run(scratch: Path) -> int:
    from astrbot.api import AstrBotConfig
    from astrbot.core import sp
    from astrbot.core.message.components import Plain
    from astrbot.core.platform.astrbot_message import AstrBotMessage, MessageMember
    from astrbot.core.platform.astr_message_event import AstrMessageEvent
    from astrbot.core.platform.message_type import MessageType
    from astrbot.core.platform.platform_metadata import PlatformMetadata
    from astrbot.core.star.star_handler import EventType, star_handlers_registry, star_map
    from astrbot.core.star.star_manager import PluginManager
    from astrbot.core.utils.astrbot_path import get_astrbot_config_path, get_astrbot_plugin_path

    checks: list[tuple[str, bool, str]] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        checks.append((name, bool(ok), detail))
        print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))

    check("ASTRBOT_ROOT is the scratch dir", str(scratch) in get_astrbot_plugin_path(), get_astrbot_plugin_path())

    context = MinimalContext()
    manager = PluginManager(context, AstrBotConfig(config_path=str(scratch / "data" / "config" / "cmd_config.json"), default_config={}))
    success, error = await manager.load(specified_dir_name=PLUGIN_DIR_NAME)
    check("PluginManager.load()", success and error is None, str(error or ""))

    metadata = star_map.get(MODULE_PATH)
    check("registered under the production module path", metadata is not None, MODULE_PATH)
    if metadata is None:
        return 1
    context._stars.append(metadata)
    plugin = metadata.star_cls
    check(
        "metadata merged from metadata.yaml",
        metadata.name == PLUGIN_DIR_NAME and metadata.display_name == "FGO 迦勒底档案室" and metadata.root_dir_name == PLUGIN_DIR_NAME,
        f"{metadata.name} v{metadata.version} root_dir_name={metadata.root_dir_name}",
    )
    check("plugin instance created and activated", plugin is not None and metadata.activated is True, type(plugin).__name__ if plugin else "None")
    config_path = Path(get_astrbot_config_path()) / f"{PLUGIN_DIR_NAME}_config.json"
    # AstrBot writes plugin configs with a UTF-8 BOM
    config_on_disk = json.loads(config_path.read_text(encoding="utf-8-sig")) if config_path.exists() else {}
    check(
        "config file created from _conf_schema.json",
        config_on_disk.get("render_timeout") == 30000 and config_on_disk.get("show_bilibili_in_group") is False,
        f"{config_path.name}: {sorted(config_on_disk)}",
    )
    check("logo.png picked up", bool(metadata.logo_path), str(metadata.logo_path))

    def plugin_handlers() -> list[Any]:
        return [
            handler
            for handler in star_handlers_registry.get_handlers_by_event_type(EventType.AdapterMessageEvent)
            if handler.handler_module_path == MODULE_PATH
        ]

    handlers = plugin_handlers()
    bound = [handler for handler in handlers if getattr(handler.handler, "func", None) is not None]
    check("handlers bound to the plugin instance", len(handlers) == 26 and len(bound) == 26, f"{len(handlers)} handlers, {len(bound)} bound")

    await asyncio.sleep(2.5)
    store = getattr(plugin, "_game_data_store", None)
    servants = len(store.current.servants) if store is not None else 0
    check("initialize() ran: bundled game data loaded", servants > 400, f"{servants} servants")

    meta = PlatformMetadata(name="aiocqhttp", description="smoke", id="aiocqhttp")
    rendered: list[str] = []

    smoke_real = _load_smoke_real()

    def notifications() -> list[str]:
        out: list[str] = []
        for _umo, chain in context.sent:
            out.append("".join(seg.text if isinstance(seg, Plain) else f"[{type(seg).__name__}]" for seg in chain.chain))
        return out

    async def say(text: str, sender: str = "10001", bot: Any = None) -> tuple[str, int]:
        message = AstrBotMessage()
        message.type = MessageType.FRIEND_MESSAGE
        message.self_id = "90001"
        message.session_id = sender
        message.message_id = uuid.uuid4().hex[:8]
        message.sender = MessageMember(user_id=sender, nickname="smoke")
        from astrbot.core.message.components import Plain

        message.message = [Plain(text)]
        message.message_str = text
        message.raw_message = {}
        event = AstrMessageEvent(text, message, meta, sender)
        event.is_at_or_wake_command = True
        if bot is not None:
            event.bot = bot  # type: ignore[attr-defined]  (normally set by the aiocqhttp adapter)
        activated = [
            handler
            for handler in plugin_handlers()
            if all(event_filter.filter(event, metadata.config) for event_filter in handler.event_filters)
        ]
        results: list[Any] = []
        for handler in activated:
            async for item in handler.handler(event, **event.get_extra("parsed_params", {})):
                results.append(item)
        text_out, images = _describe(results)
        for image in images:
            path = image[7:] if image.startswith("file://") else image
            if path and os.path.isfile(path):
                rendered.append(path)
        return text_out, len(activated)

    text, count = await say("fgo登录 日服")
    check("command via manager-bound handler", count == 1 and "暂只支持 FGO 国服" in text, text[:50])
    text, _ = await say("fgo信息")
    check("commands without an account point at fgo登录", "还没有绑定 FGO 账号" in text and "fgo登录" in text, text[:50])

    # B 站 scan login through the handler the plugin manager bound
    plugin_main = sys.modules[MODULE_PATH]
    original_interval = plugin_main.QR_POLL_INTERVAL
    plugin_main.QR_POLL_INTERVAL = 0.05
    game = smoke_real.FakeGameClient(smoke_real._demo_toplogin())
    plugin._bili_auth, plugin._fgo_client = smoke_real.FakeAuth(), game
    bot = smoke_real.FakeBot()
    text, _ = await say("fgo登录 管理器主号", bot=bot)
    check(
        "fgo登录 sends the QR through OneBot",
        "已撤回" not in text and len(bot.sent) == 1 and str(bot.sent[0]["message"][0]["data"]["file"]).startswith("base64://iVBORw0KGgo"),
        f"bot.sent={len(bot.sent)}",
    )
    await asyncio.wait_for(asyncio.shield(plugin._login_tasks_by_user["10001"]), timeout=10)
    plugin_main.QR_POLL_INTERVAL = original_interval
    notes = notifications()
    check(
        "scan login binds the account and syncs data",
        len(notes) == 2
        and notes[0].startswith("授权成功")
        and "管理器主号 · 冒烟御主（Lv.120）· 安卓B服" in notes[1]
        and "召唤履历：已同步 1 个卡池，新增 3 条记录（当前共 3 条）" in notes[1]
        and bot.recalled == [77001]
        and game.logins == [("smoke-access-key", "android")],
        notes[-1].replace("\n", " | ")[:130] if notes else "no notification",
    )
    credentials = list((scratch / "data" / "plugin_data" / PLUGIN_DIR_NAME / "credentials").glob("*.json"))
    check("credential stored privately under the scratch root", len(credentials) == 1 and (credentials[0].stat().st_mode & 0o777) == 0o600, str([path.name for path in credentials]))

    text, _ = await say("fgo导入 2026-11-24 21:30 @5003754\n★5 阿尔托莉雅·卡斯特\n★4 万华镜 x2\n★3 龙脉 x7")
    check("fgo导入", "新增 10 条（当前共 13 条）" in text, text.replace("\n", " ")[:60])
    before = len(rendered)
    text, _ = await say("fgo抽卡")
    new_images = rendered[before:]
    check("fgo抽卡 renders through the manager-loaded instance", bool(new_images) and all(os.path.getsize(p) > 20_000 for p in new_images), f"{len(new_images)} image(s)")
    check("account data stored under the scratch root", (scratch / "data" / "plugin_data" / PLUGIN_DIR_NAME / "accounts.json").exists())

    # dashboard "disable": terminate() must run and release the renderer
    had_renderer = getattr(plugin, "_renderer", None) is not None
    had_client = getattr(plugin, "_fgo_client", None)
    await manager.turn_off_plugin(PLUGIN_DIR_NAME)
    check("disable: terminate() released the renderer", had_renderer and getattr(plugin, "_renderer", None) is None)
    check("disable: HTTP clients released", had_client is not None and getattr(plugin, "_fgo_client", None) is None)
    check("disable: marked inactive", metadata.activated is False and MODULE_PATH in await sp.global_get("inactivated_plugins", []))

    # dashboard "enable": reload creates a fresh instance bound to fresh handlers
    await manager.turn_on_plugin(PLUGIN_DIR_NAME)
    context._stars[:] = [star_map.get(MODULE_PATH)]
    reloaded = context.get_registered_star(PLUGIN_DIR_NAME)
    check(
        "enable: reloaded with a new instance",
        reloaded is not None and reloaded.activated is True and reloaded.star_cls is not plugin and reloaded.star_cls is not None,
        type(reloaded.star_cls).__name__ if reloaded and reloaded.star_cls else "None",
    )
    text, _ = await say("fgo账号")
    check(
        "enable: commands work again with persisted data",
        "管理器主号" in text and "安卓B服" in text and "记录 13 条" in text,
        text.replace("\n", " | ")[:110],
    )
    # the credential lives on disk, so the new instance can sync again without a new scan
    fresh = context.get_registered_star(PLUGIN_DIR_NAME).star_cls
    game_after_reload = smoke_real.FakeGameClient(smoke_real._demo_toplogin())
    fresh._fgo_client = game_after_reload
    text, _ = await say("fgo同步")
    check(
        "enable: the stored credential still syncs after a reload",
        text.startswith("正在登录游戏同步") and "没有需要更新的卡池" in text and game_after_reload.logins == [("smoke-access-key", "android")],
        text.replace("\n", " | ")[-70:],
    )

    await manager.turn_off_plugin(PLUGIN_DIR_NAME)
    await sp.close()
    failures = [name for name, ok, _ in checks if not ok]
    print(f"\n{len(checks) - len(failures)}/{len(checks)} checks passed; {len(rendered)} card(s) rendered")
    return 1 if failures else 0


def main() -> int:
    keep = "--keep" in sys.argv
    scratch = Path(tempfile.mkdtemp(prefix="chaldea_pm_smoke_"))
    os.environ["ASTRBOT_ROOT"] = str(scratch)
    plugins_dir = scratch / "data" / "plugins"
    plugins_dir.mkdir(parents=True)
    os.symlink(str(PLUGIN_ROOT), plugins_dir / PLUGIN_DIR_NAME)
    os.chdir(scratch)
    sys.path.insert(0, str(scratch))
    try:
        return asyncio.run(_run(scratch))
    finally:
        if keep:
            print(f"scratch kept at {scratch}")
        else:
            shutil.rmtree(scratch, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
