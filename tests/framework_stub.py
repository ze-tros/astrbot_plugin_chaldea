"""Test stubs for running unit tests without side-effectful AstrBot initialization."""

from __future__ import annotations

import sys
import tempfile
import types
from pathlib import Path


def ensure_framework_stubs() -> None:
    """Install lightweight ``astrbot`` logger and path stubs for unit tests."""
    if "astrbot.api" in sys.modules:
        return

    class _NullLogger:
        def _ignore(self, *args: object, **kwargs: object) -> None:
            return None

        debug = info = warning = error = exception = critical = _ignore

    api = types.ModuleType("astrbot.api")
    api.logger = _NullLogger()

    astrbot_path = types.ModuleType("astrbot.core.utils.astrbot_path")
    _tmp_data = Path(tempfile.gettempdir()) / "chaldea_test_data"
    astrbot_path.get_astrbot_plugin_data_path = lambda: str(_tmp_data)

    utils = types.ModuleType("astrbot.core.utils")
    utils.astrbot_path = astrbot_path

    core = types.ModuleType("astrbot.core")
    core.utils = utils

    framework = types.ModuleType("astrbot")
    framework.api = api
    framework.core = core

    sys.modules["astrbot"] = framework
    sys.modules["astrbot.api"] = api
    sys.modules["astrbot.core"] = core
    sys.modules["astrbot.core.utils"] = utils
    sys.modules["astrbot.core.utils.astrbot_path"] = astrbot_path


def ensure_plugin_stubs() -> None:
    """Install full lightweight AstrBot plugin stubs so ``main.py`` can be imported in tests."""
    ensure_framework_stubs()
    if "astrbot.api.star" in sys.modules:
        return

    api = sys.modules["astrbot.api"]
    core = sys.modules["astrbot.core"]

    class AstrBotConfig(dict):
        pass

    class AstrMessageEvent:
        pass

    class MessageChain(list):
        pass

    class _BaseSeg:
        def __init__(self, *args: object, **kwargs: object) -> None:
            self.args = args
            self.kwargs = kwargs

    class At(_BaseSeg):
        def __init__(self, qq: str = "") -> None:
            super().__init__(qq=qq)
            self.qq = qq

    class Reply(_BaseSeg):
        def __init__(self, id: str = "") -> None:
            super().__init__(id=id)
            self.id = id

    class Plain(_BaseSeg):
        def __init__(self, text: str = "") -> None:
            super().__init__(text=text)
            self.text = text

    class Image(_BaseSeg):
        @classmethod
        def fromFileSystem(cls, path: str) -> Image:
            return cls(path=path)

        @classmethod
        def fromBytes(cls, data: bytes) -> Image:
            return cls(size=len(data))

    class File(_BaseSeg):
        def __init__(self, name: str = "", file: str = "", url: str = "") -> None:
            super().__init__(name=name, file=file, url=url)
            self.name = name
            self.file_ = file
            self.url = url

        async def get_file(self) -> str:
            return self.file_

    class CommandFilter:
        def __init__(self, command_name: str, alias: set[str] | None = None) -> None:
            self.command_name = command_name
            self.alias = alias or set()

    class _FilterModule:
        @staticmethod
        def command(name: str, alias: set[str] | None = None, **kwargs: object):
            def _dec(fn):
                fn._command_name = name
                fn._command_alias = set(alias or ())
                return fn

            return _dec

        @staticmethod
        def regex(pattern: str, **kwargs: object):
            def _dec(fn):
                fn._regex_pattern = pattern
                return fn

            return _dec

        @staticmethod
        def custom_filter(custom_filter, *args: object, **kwargs: object):
            def _dec(fn):
                fn._custom_filter = custom_filter
                return fn

            return _dec

    class CustomFilter:
        def __init__(self, raise_error: bool = True, **kwargs: object) -> None:
            self.raise_error = raise_error

        def filter(self, event: object, cfg: object) -> bool:
            raise NotImplementedError

    class Context:
        async def send_message(self, umo: str, chain: object) -> None:
            return None

    class Star:
        def __init__(self, context: Context) -> None:
            self.context = context

    def register(name: str, author: str, desc: str, version: str):
        def _dec(cls):
            cls._plugin_meta = (name, author, desc, version)
            return cls

        return _dec

    api.AstrBotConfig = AstrBotConfig
    event_mod = types.ModuleType("astrbot.api.event")
    event_mod.AstrMessageEvent = AstrMessageEvent
    event_mod.MessageChain = MessageChain
    event_mod.filter = _FilterModule()
    api.event = event_mod

    msg_mod = types.ModuleType("astrbot.api.message_components")
    msg_mod.At = At
    msg_mod.File = File
    msg_mod.Image = Image
    msg_mod.Plain = Plain
    msg_mod.Reply = Reply
    api.message_components = msg_mod

    star_mod = types.ModuleType("astrbot.api.star")
    star_mod.Context = Context
    star_mod.Star = Star
    star_mod.register = register
    api.star = star_mod

    core_star = types.ModuleType("astrbot.core.star")
    core_star_filter = types.ModuleType("astrbot.core.star.filter")
    core_star_cmd = types.ModuleType("astrbot.core.star.filter.command")
    core_star_cmd.CommandFilter = CommandFilter
    core_star_filter.command = core_star_cmd
    core.star = core_star
    core_star.filter = core_star_filter

    sys.modules["astrbot.api.event"] = event_mod
    sys.modules["astrbot.api.message_components"] = msg_mod
    sys.modules["astrbot.api.star"] = star_mod
    sys.modules["astrbot.core.star"] = core_star
    sys.modules["astrbot.core.star.filter"] = core_star_filter
    sys.modules["astrbot.core.star.filter.command"] = core_star_cmd
    core_star_custom = types.ModuleType("astrbot.core.star.filter.custom_filter")
    core_star_custom.CustomFilter = CustomFilter
    core_star_filter.custom_filter = core_star_custom
    sys.modules["astrbot.core.star.filter.custom_filter"] = core_star_custom
