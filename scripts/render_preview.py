"""Render preview images for every card using the bundled CN data and demo content.

Usage (requires a local AstrBot t2i service):
    python scripts/render_preview.py [OUT_DIR] [NAME ...]

``NAME`` is a snapshot key such as ``help``; omit it to render all cards.
The script installs the same lightweight AstrBot stubs as the test suite, so it does not
touch the running bot or its data.
"""

from __future__ import annotations

import asyncio
import json
import random
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
for entry in (str(ROOT.parent), str(ROOT)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from tests.framework_stub import ensure_plugin_stubs  # noqa: E402

ensure_plugin_stubs()

from astrbot_plugin_chaldea.core.account import banner_category, parse_toplogin  # noqa: E402
from astrbot_plugin_chaldea.core.analysis import analyze  # noqa: E402
from astrbot_plugin_chaldea.core.cards import (  # noqa: E402
    build_account_context,
    build_box_context,
    build_gacha_counts_context,
    build_help_context,
    build_inventory_context,
    owner_label,
    parse_box_filters,
)
from astrbot_plugin_chaldea.core.gacha import parse_record_lines  # noqa: E402
from astrbot_plugin_chaldea.core.gacha_cards import (  # noqa: E402
    build_analysis_context,
    build_banners_context,
    build_board_context,
    build_five_context,
    build_pity_context,
    build_record_context,
    build_trend_context,
)
from astrbot_plugin_chaldea.core.gamedata import GameData  # noqa: E402
from astrbot_plugin_chaldea.core.render import CARD_WIDTH, Renderer  # noqa: E402

RESOURCES = ROOT / "resources"


def _demo_toplogin(data: GameData, now: int) -> dict[str, Any]:
    """A realistic account snapshot built from real servants, CEs and items."""
    five = [s for s in data.servants if s.rarity == 5 and s.svt_id < 9000000][:38]
    four = [s for s in data.servants if s.rarity == 4][:14]

    def card(svt_id: int, index: int, lv: int, ascension: int, np: int, grail: int = 0) -> dict[str, Any]:
        return {
            "id": index, "svtId": svt_id, "limitCount": ascension, "lv": lv, "exp": 5,
            "skillLv1": 10, "skillLv2": 10, "skillLv3": 9, "treasureDeviceLv1": np, "exceedCount": grail,
            "hp": 15000, "atk": 12000, "isLock": 1 if index % 5 == 0 else 0, "createdAt": now - 86400 * 400 + index,
        }

    cards = [card(s.svt_id, i + 1, random.randint(60, 100), 4, random.randint(1, 5), 2 if i == 0 else 0) for i, s in enumerate(five)]
    cards += [card(s.svt_id, 100 + i, random.randint(1, 80), random.randint(0, 4), 1) for i, s in enumerate(four)]
    ces = [e for e in data.equips if e.rarity == 5][:30] + [e for e in data.equips if e.rarity == 4][:40]
    # the 图鉴: everything above was obtained, plus servants whose copies are all gone now.
    # raising the NP level takes copies, so a servant was obtained at least as often as its NP level.
    gone = [s for s in data.servants if s.rarity == 5 and s.svt_id < 9000000][38:50]

    def obtained(svt_id: int, copies: int) -> dict[str, Any]:
        return {
            "userId": 1, "svtId": svt_id, "status": 2, "getNum": 1, "totalGetNum": copies,
            "treasureDeviceLv1": copies, "createdAt": now - 86400 * random.randint(3, 2400),
            "updatedAt": now - 86400 * random.randint(0, 30),
        }

    collection = [obtained(card["svtId"], card["treasureDeviceLv1"] + random.randint(0, 2)) for card in cards if "treasureDeviceLv1" in card]
    collection += [obtained(s.svt_id, random.randint(1, 3)) for s in gone]
    collection.append({"userId": 1, "svtId": 302400, "status": 1, "totalGetNum": 0})
    paid = next(b for b in data.banners if b.gacha_type == "chargeStone")
    cards += [
        {"id": 500 + i, "svtId": e.svt_id, "limitCount": 0, "lv": random.randint(1, 100), "exp": 0, "isLock": 0}
        for i, e in enumerate(ces)
    ]
    item_ids = [4001, 6501, 6502, 6503, 6505, 6507, 6508, 6509, 6510, 6512, 6513, 6514, 6515, 6516, 6517,
                6519, 6520, 6521, 6522, 6524, 6526, 6527, 6528, 6529, 6530, 6531, 6532, 6533, 6535,
                7001, 7002, 7003, 7004, 7005, 7006, 7007, 7101, 7102, 7103, 7107]
    return {
        "cache": {
            "serverTime": now - 600,
            "replaced": {
                "userGame": [{
                    "userId": 1, "name": "[FFCC00]迦勒底[-]御主", "lv": 132, "exp": 100, "qp": 386_520_440,
                    "stone": 1463, "freeStone": 1263, "chargeStone": 200, "actMax": 140,
                    "actRecoverAt": now + 300 * 36, "carryOverActPoint": 0, "costMax": 122,
                    "friendCode": "602193847712", "mana": 1200, "rarePri": 0, "svtKeep": 320,
                    "svtEquipKeep": 240, "createdAt": 1_500_000_000, "appuid": "27182818", "appname": "某位御主",
                }],
                "tblUserGame": [{"userId": 1, "friendPoint": 23145}],
                "userLogin": [{"userId": 1, "seqLoginCount": 421, "totalLoginCount": 2605, "lastLoginAt": now - 600}],
                "userItem": [{"itemId": item_id, "num": random.randint(3, 1200)} for item_id in item_ids],
                "userSvt": cards,
                "userSvtCollection": collection,
                "userGacha": [
                    {"userId": 1, "gachaId": gacha_id, "num": random.randint(10, 900), "createdAt": now - 86400 * day}
                    for day, gacha_id in enumerate((5003754, 5003742, 5003733, 5003698, 5003651, 5003600, 5003555, 5003500))
                ] + [
                    {"userId": 1, "gachaId": paid.gacha_id, "num": 11, "createdAt": now - 86400 * 200},
                    {"userId": 1, "gachaId": 1, "num": 5200, "createdAt": now - 86400 * 900},
                    {"userId": 1, "gachaId": 424242, "num": 30, "createdAt": now - 86400 * 700},
                ],
                "userPresentBox": [{"presentId": 1, "giftType": 1, "objectId": 6501, "num": 30}],
            },
        },
        "sign": "demo",
    }


def _demo_records(data: GameData, now: int) -> list[dict[str, Any]]:
    """~330 pulls across two banners so the analysis cards have something to show."""
    open_banners = [
        banner for banner in data.banners_open_at(now) if banner.featured_svt_ids and banner.gacha_type == "stone"
    ]
    if not open_banners:
        return []
    target = data.banner_by_id(5003754) or open_banners[0]
    other = next((banner for banner in open_banners if banner.gacha_id != target.gacha_id), target)
    ces = [e for e in data.equips if e.rarity in (3, 4)][:60]
    five_ids = [svt_id for svt_id in (504500, 500100, 501100, 302400, 2300700) if data.get_servant(svt_id)]
    if not ces or not five_ids:
        return []

    def ten_pull(stamp: int, banner) -> str:
        rows = []
        for _ in range(10):
            roll = random.random()
            if roll < 0.012:
                rows.append(f"★5 {data.get_servant(random.choice(five_ids)).name}")
            elif roll < 0.045:
                rows.append(f"★4 {random.choice(ces).name}")
            else:
                rows.append(f"★3 {random.choice(ces).name}")
        moment = time.strftime("%Y-%m-%d %H:%M", time.localtime(stamp))
        return f"{moment} @{banner.gacha_id}\n" + "\n".join(rows)

    lines = []
    start = target.opened_at + 3600
    for index in range(23):
        lines.append(ten_pull(start + index * 1500 + 120, target))
        if index == 11:
            moment = time.strftime("%Y-%m-%d %H:%M", time.localtime(start + index * 1500 + 121))
            lines.append(f"{moment} @{target.gacha_id}\n★5 {data.get_servant(five_ids[0]).name}")
    for index in range(9):
        lines.append(ten_pull(other.opened_at + 3600 + index * 1300, other))
    return parse_record_lines("\n".join(lines), data, now=now).records


def _trend_records(data: GameData, now: int, total: int = 754, lucky: int = 17, first_at: int = 120) -> list[dict[str, Any]]:
    """``total`` summons spread over the two months before ``now``, ``lucky`` of them a ★5 servant.

    No ★5 servant comes before pull ``first_at``. The summons belong to the three latest
    limited banners, follow the published rarity rates and lie about 1.7 hours apart: the
    shape a real account's synced history gives.
    """
    span = 55 * 86400
    fives = [s for s in data.servants if s.rarity == 5 and s.svt_id < 9000000]
    ces = {rarity: [e for e in data.equips if e.rarity == rarity] for rarity in (3, 4, 5)}
    # the latest banners with a pickup ★5, so the list beside the curve shows more than one UP
    pickups = sorted(
        (
            (banner, servant)
            for banner in data.banners
            if banner.gacha_type == "stone" and banner.featured_svt_ids and banner.closed_at > now - span
            for servant in (data.get_servant(svt_id) for svt_id in banner.featured_svt_ids)
            if servant is not None and servant.rarity == 5
        ),
        key=lambda pair: pair[0].closed_at,
        reverse=True,
    )[:3]
    if not pickups or not fives or not all(ces.values()) or total < first_at + lucky:
        return []
    golden = sorted(random.sample(range(first_at + 1, total + 1), lucky))

    def row(pull: int, item, kind: str, banner=None) -> dict[str, Any]:
        return {
            "ts": now - span + int(pull * span / total),
            "svt_id": item.svt_id,
            "name": item.display_name or item.name,
            "rarity": item.rarity,
            "kind": kind,
            "banner_id": banner.gacha_id if banner else 0,
            "n": 0,
            "time_exact": True,
        }

    rows = {}
    for index, pull in enumerate(golden):
        if index % 5 < 3:
            banner, servant = pickups[index % len(pickups)]
            rows[pull] = row(pull, servant, "servant", banner)
        else:
            rows[pull] = row(pull, fives[pull % len(fives)], "servant")
    for pull in range(1, total + 1):
        if pull not in rows:
            roll = random.random()
            rows[pull] = row(pull, ces[5 if roll < 0.04 else 4 if roll < 0.16 else 3][pull % 97], "equip")
    return [rows[pull] for pull in range(1, total + 1)]


def _old_account(data: GameData, snapshot: dict[str, Any], records: list[dict[str, Any]], now: int) -> dict[str, Any]:
    """The demo account data as a long-time player's looks: a few hundred earlier banners on record.

    The recent banners keep their counters (minus the pulls the demo records cover). Older
    banners get a counter of their own, dated around the time each opened. Every ★5 servant the
    图鉴 counts but the records do not show came out of one of them: off a banner that featured
    the servant, and that banner's pickup counter says so, or else off some other banner while
    it was summoned, and the servant card's obtain time says so. That is the shape a real
    account's data has.
    """
    covered = {int(record.get("banner_id") or 0) for record in records}
    rows = [dict(entry) for entry in snapshot["gacha_counts"] if int(entry["gacha_id"]) in covered]
    on_record: Counter = Counter(
        int(record.get("svt_id") or 0) for record in records if record.get("kind") == "servant" and int(record.get("rarity") or 0) == 5
    )
    collection = {int(entry["svt_id"]): dict(entry) for entry in snapshot["collection"]}
    owed: Counter = Counter()
    for svt_id, entry in collection.items():
        servant = data.get_servant(svt_id)
        if servant is not None and servant.rarity == 5:
            owed[svt_id] += max(0, int(entry.get("get_num") or 0) - on_record[svt_id])
    closed = [
        banner
        for banner in data.banners
        if banner.gacha_type in ("stone", "chargeStone") and banner.closed_at < now - 60 * 86400
    ]
    featuring: dict[int, list[Any]] = {}
    for banner in closed:
        for svt_id in banner.featured_svt_ids:
            featuring.setdefault(svt_id, []).append(banner)
    used: set[int] = set()
    chosen: list[tuple[Any, int, int]] = []  # (banner, its pickup ★5 servant or 0, its first summon)
    off_banner: list[tuple[int, int]] = []  # (servant, when its card says it came)

    def take(banner: Any, pickup: int = 0) -> int:
        """Put ``banner`` on record with ``pickup`` and return when it was first summoned."""
        used.add(banner.gacha_id)
        first = banner.opened_at + random.randint(3600, max(3601, banner.closed_at - banner.opened_at))
        chosen.append((banner, pickup, first))
        return first

    for svt_id, copies in sorted(owed.items()):
        banners = [banner for banner in featuring.get(svt_id, []) if banner.gacha_id not in used]
        random.shuffle(banners)
        featured = banners[:copies]
        for banner in featured:
            take(banner, svt_id)
        # what no featuring banner is left for came off another banner while it was summoned,
        # soon after its first summon
        spare = [banner for banner in closed if banner.gacha_id not in used]
        for banner in random.sample(spare, copies - len(featured)):
            off_banner.append((svt_id, take(banner) + random.randint(0, 1400)))
    rest = [banner for banner in closed if banner.gacha_id not in used]
    random.shuffle(rest)
    for banner in rest:
        if len(chosen) >= 330:
            break
        pickups = [svt_id for svt_id in banner.featured_svt_ids if svt_id in owed or svt_id in on_record]
        if pickups and random.random() < 0.08:
            # a later copy of a servant the account already had
            svt_id = random.choice(pickups)
            take(banner, svt_id)
            entry = collection.setdefault(svt_id, {"svt_id": svt_id, "total_get": 0, "get_num": 0, "np_max": 0, "first_at": 0, "last_at": 0})
            # the 图鉴 counts every summoned copy, those on record included
            entry["get_num"] = max(int(entry.get("get_num") or 0), on_record[svt_id]) + 1
            entry["total_get"] = int(entry.get("total_get") or 0) + 1
        else:
            take(banner)
    weights = [random.random() ** 3 + 0.05 for _ in chosen]  # many small banners, a few heavy ones
    for (banner, pickup, first), weight in zip(chosen, weights):
        summons = max(1, round(6000 * weight / sum(weights)))
        rows.append(
            {
                "gacha_id": banner.gacha_id,
                "num": summons,
                "created_at": first,
                "category": banner_category(banner, banner.gacha_id),
                "last_pull_at": first + 900,
                "pickup_get": 1 if pickup else 0,
                "pickup_lose": summons - random.randint(1, summons) if pickup else summons,
            }
        )
    # the off-banner copies: their first card is dated inside the sitting they came out of
    dated = dict(off_banner)
    servants = [
        {**entry, "created_at": dated.get(int(entry["svt_id"]), entry["created_at"])} for entry in snapshot["servants"]
    ]
    return {**snapshot, "gacha_counts": rows, "collection": list(collection.values()), "servants": servants}


def build_contexts() -> dict[str, tuple[dict[str, Any], int, str]]:
    """Map ``name -> (context, viewport_width, template)`` for every card."""
    random.seed(7)
    # Fixed date within the bundled Caster campaign so samples stay useful offline.
    now = 1795672800
    data = GameData(json.loads((RESOURCES / "gamedata" / "gamedata_CN.json").read_text(encoding="utf-8")))
    snapshot = parse_toplogin(_demo_toplogin(data, now), data, now=now - 600)
    qq = "123456789"
    account = {"name": owner_label(snapshot["master"]["name"], qq), "server": "android", "bili_uid": "1234567", "key": "cn:a1", "master": "迦勒底御主", "target_banner": 5003754}
    records = _demo_records(data, now)
    result = analyze(records, data, target_banner_id=5003754)
    trend_result = analyze(_trend_records(data, now), data)
    # the account as a long-time player's: its earlier banners are on record too
    old_account = _old_account(data, snapshot, trend_result["records"], now)
    rarity, class_key, keyword, page = parse_box_filters(["5星"])
    return {
        "help": (build_help_context(), CARD_WIDTH, "help/help.html"),
        "help-admin": (build_help_context(2), CARD_WIDTH, "help/help.html"),
        # the handler gives this card only the QQ number: its title is the 御主名 already
        "account": (build_account_context({**account, "name": f"QQ {qq}"}, snapshot, now=now), CARD_WIDTH, "account/account.html"),
        "box": (build_box_context(snapshot, data, min_rarity=rarity, class_key=class_key, keyword=keyword, page=page), CARD_WIDTH, "box/box.html"),
        "inventory": (build_inventory_context(snapshot, data, category="material"), CARD_WIDTH, "inventory/inventory.html"),
        "gacha-counts": (build_gacha_counts_context(old_account, data, records=trend_result["records"]), CARD_WIDTH, "gacha-counts/gacha-counts.html"),
        "analysis": (build_analysis_context(result, account, data, now=now, snapshot=old_account), CARD_WIDTH, "gacha/analysis.html"),
        "pity": (build_pity_context(result, account, now=now, snapshot=old_account, game_data=data), CARD_WIDTH, "gacha/pity.html"),
        "records": (build_record_context(result, account, data, snapshot=old_account), CARD_WIDTH, "gacha/records.html"),
        "five": (build_five_context(result, account, data, snapshot=snapshot), CARD_WIDTH, "gacha/five.html"),
        "trend": (build_trend_context(trend_result, account, data, now=now, snapshot=old_account), CARD_WIDTH, "gacha/trend.html"),
        "trend-local": (
            build_trend_context(trend_result, account, data, now=now, include_history=False),
            CARD_WIDTH,
            "gacha/trend.html",
        ),
        "board": (build_board_context([
            {"name": "迦勒底御主", "total": 331, "five": 3, "avg_five": 110.3, "up_rate": 66.7, "luck": "中规中矩"},
            {"name": "月之珊瑚", "total": 905, "five": 14, "avg_five": 64.6, "up_rate": 71.4, "luck": "欧皇"},
            {"name": "非酋法师", "total": 412, "five": 2, "avg_five": 206.0, "up_rate": 50.0, "luck": "非酋"},
            {"name": "新御主", "total": 90, "five": 1, "avg_five": 90.0, "up_rate": None, "luck": "样本不足"},
        ], scope_label="本群"), CARD_WIDTH, "gacha/board.html"),
        "banners": (build_banners_context(data, now=now), CARD_WIDTH, "banners/banners.html"),
        "banners-upcoming": (build_banners_context(data, upcoming=True, now=now - 7 * 86400), CARD_WIDTH, "banners/banners.html"),
    }


async def main() -> int:
    args = sys.argv[1:]
    out_dir = Path(args.pop(0)) if args and "/" in args[0] else Path("/tmp/chaldea_preview")
    wanted = set(args)
    contexts = build_contexts()
    if wanted - contexts.keys():
        raise SystemExit(f"Unknown previews: {sorted(wanted - contexts.keys())}")
    out_dir.mkdir(parents=True, exist_ok=True)
    renderer = Renderer(RESOURCES, out_dir / "render_cache", 60000)
    failed = 0
    try:
        for name, (ctx, width, template) in contexts.items():
            if wanted and name not in wanted:
                continue
            started = time.time()
            path = await renderer.render_html(template, ctx, viewport_width=width, image_type="jpeg")
            if path is None:
                failed += 1
            else:
                path = path.replace(out_dir / f"{name}.jpg")
            print(f"{name}: {'OK ' + str(path) if path else 'FAILED'} ({time.time() - started:.1f}s)")
    finally:
        await renderer.close()
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
