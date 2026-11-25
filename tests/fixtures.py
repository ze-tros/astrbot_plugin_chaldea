"""Shared fixtures for unit tests: a small synthetic Atlas Academy snapshot."""

from __future__ import annotations

from typing import Any

OPEN_EARLY = 1_000_000
OPEN_LATE = 1_500_000
LATE_END = 1_600_000
LONG_END = 2_000_000
RERUN_OPEN = 2_100_000
RERUN_END = 2_200_000
FOREVER = 9_999_999

CASTORIA_BANNER = 5001
HAKUNO_BANNER = 5002
CASTORIA_RERUN = 5003
DAILY_BANNER = 5004
WEEKLY_BANNER = 5005
GSSR_BANNER = 5900
FRIEND_BANNER = 9001
DAILY_OPEN = RERUN_END + 1000
DAILY_CLOSE = DAILY_OPEN + 3 * 86400

FILLER_CE = 9409001


def _servant(svt_id: int, no: int, name: str, rarity: int, cls: str, svt_type: str = "normal") -> dict[str, Any]:
    return {
        "id": svt_id,
        "collectionNo": no,
        "name": name,
        "type": svt_type,
        "className": cls,
        "rarity": rarity,
        "atkMax": 1000 + svt_id % 1000,
        "hpMax": 2000 + svt_id % 1000,
        "face": f"https://static.atlasacademy.io/CN/Faces/f_{svt_id}0.png",
    }


def _equip(svt_id: int, no: int, name: str, rarity: int) -> dict[str, Any]:
    return {
        "id": svt_id,
        "collectionNo": no,
        "name": name,
        "type": "servantEquip",
        "rarity": rarity,
        "atkMax": 0,
        "hpMax": 300,
        "face": f"https://static.atlasacademy.io/CN/Faces/f_{svt_id}0.png",
    }


def _banner(gacha_id: int, name: str, gtype: str, opened: int, closed: int, featured: list[int]) -> dict[str, Any]:
    return {
        "id": gacha_id,
        "name": name,
        "type": gtype,
        "openedAt": opened,
        "closedAt": closed,
        "featuredSvtIds": featured,
    }


def raw_servants() -> list[dict[str, Any]]:
    return [
        _servant(100100, 2, "阿尔托莉雅·潘德拉贡", 5, "saber"),
        _servant(302000, 119, "阿尔托莉雅·潘德拉贡", 5, "lancer"),
        _servant(504500, 284, "阿尔托莉雅·卡斯特", 5, "caster"),
        _servant(704700, 427, "阿尔托莉雅·卡斯特", 5, "berserker"),
        _servant(500300, 62, "玉藻前", 5, "caster"),
        _servant(302400, 128, "玉藻前", 5, "lancer"),
        _servant(100200, 3, "阿尔托莉雅·潘德拉贡〔Alter〕", 4, "saber"),
        _servant(102200, 9, "吉尔·德·雷", 3, "saber"),
        _servant(609900, 109, "卫宫〔Assassin〕", 4, "assassin"),
        _servant(2300700, 348, "岸波白野", 4, "moonCancer"),
        _servant(800100, 1, "玛修·基列莱特", 3, "shielder", "heroine"),
        _servant(9935400, 149, "提亚马特", 5, "caster", "enemyCollectionDetail"),
    ]


def raw_equips() -> list[dict[str, Any]]:
    return [
        _equip(9400010, 1, "顽强", 1),
        _equip(9400340, 19, "万华镜", 5),
        _equip(9300250, 220, "女神的闪耀", 4),
        _equip(9300890, 323, "女神的闪耀", 4),
        _equip(FILLER_CE, 900, "测试礼装", 3),
    ]


def raw_command_codes() -> list[dict[str, Any]]:
    return [
        {"id": 8300010, "collectionNo": 1, "name": "测试纹章", "rarity": 3, "face": ""},
    ]


def raw_items() -> list[dict[str, Any]]:
    return [
        {"id": 4001, "name": "呼符", "type": "gachaTicket", "uses": [], "background": "gold", "icon": "https://static.atlasacademy.io/CN/Items/4001.png"},
        {"id": 6501, "name": "凤凰羽毛", "type": "skillLvUp", "uses": ["skill", "ascension"], "background": "silver", "icon": "https://static.atlasacademy.io/CN/Items/6501.png"},
        {"id": 7001, "name": "剑阶银棋", "type": "tdLvUp", "uses": ["ascension"], "background": "silver", "icon": "https://static.atlasacademy.io/CN/Items/7001.png"},
        {"id": 9900010, "name": "活动道具", "type": "eventItem", "uses": [], "background": "gold", "icon": ""},
    ]


def raw_banners() -> list[dict[str, Any]]:
    return [
        _banner(FRIEND_BANNER, "友情点召唤", "friendPoint", 0, FOREVER, []),
        _banner(GSSR_BANNER, "新人御主冲刺福袋召唤", "chargeStone", 0, FOREVER, [100100, 500300]),
        _banner(CASTORIA_BANNER, "「冠位戴冠战：Caster」 阿尔托莉雅·卡斯特推荐召唤", "stone", OPEN_EARLY, LONG_END, [504500, 302400]),
        _banner(HAKUNO_BANNER, "限时 岸波白野推荐召唤", "stone", OPEN_LATE, LATE_END, [2300700]),
        _banner(CASTORIA_RERUN, "复刻 阿尔托莉雅·卡斯特推荐召唤", "stone", RERUN_OPEN, RERUN_END, [504500]),
        # one id shared by several days: the 确定召唤 count restarts at every 0:00
        _banner(DAILY_BANNER, "通关应援推荐召唤（每日替换）", "stone", DAILY_OPEN, DAILY_CLOSE, [504500]),
        # weekly rotation keeps one id for a week: no daily restart
        _banner(WEEKLY_BANNER, "【每周替换】阿尔托莉雅·卡斯特推荐召唤", "stone", DAILY_OPEN, DAILY_CLOSE, [504500]),
    ]


def make_snapshot() -> dict[str, Any]:
    """Build the synthetic snapshot shared by the unit tests."""
    from core.gamedata import build_snapshot

    return build_snapshot(
        raw_servants(),
        raw_equips(),
        raw_command_codes(),
        raw_banners(),
        items_raw=raw_items(),
        updated_at=1000,
    )
