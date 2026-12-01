"""Account snapshots: decode a 国服 ``toplogin`` response into plain data.

The response comes from the plugin's own read-only login (see :mod:`fgo_cn` and
:mod:`sync`); this module only reads what it contains.
"""

from __future__ import annotations

import base64
import json
import re
from typing import Any
from urllib.parse import unquote

from .gamedata import GameData

SNAPSHOT_FORMAT = "astrbot_plugin_chaldea.snapshot"
SNAPSHOT_VERSION = 3
"""v2 adds the servant collection (``userSvtCollection``) and the gacha category of each banner.

v3 keeps what restores the summons older than the in-game history: the pickup ★5 counter and
last summon time of each banner, the obtain time of each craft essence, and whether the 图鉴
counts the copies that came out of summons.
"""
SNAPSHOT_REGION = "cn"

PICKUP_ROW_TOLERANCE = 5
"""Seconds between a banner's first summon and the creation of its pickup ★5 counter row."""
EXTRA_ROW_TOLERANCE = 4 * 60
"""Seconds after a banner's first summon within which its bonus-counter row was created."""

COLLECTION_OBTAINED = 2
"""``userSvtCollection.status``: 1 = met only, 2 = contracted (obtained)."""

GACHA_FRIEND = "friend"
GACHA_LUCKY_BAG = "lucky_bag"
GACHA_PICKUP = "pickup"
GACHA_STORY = "story"
GACHA_UNKNOWN = "unknown"
GACHA_CATEGORY_LABELS: dict[str, str] = {
    GACHA_FRIEND: "友情点",
    GACHA_LUCKY_BAG: "福袋 / 有偿",
    GACHA_PICKUP: "推荐召唤",
    GACHA_STORY: "剧情 / 常驻",
    GACHA_UNKNOWN: "未知卡池",
}
FRIEND_GACHA_MAX_ID = 100
"""Banner ids below this are the friend-point and newbie summons, as in other community tools."""

TICKET_ITEM_ID = 4001
AP_RECOVER_SECONDS = 300
AP_LEVEL_CAP = 160

USER_GAME_PATHS: tuple[tuple[str, ...], ...] = (
    ("cache", "replaced", "userGame"),
    ("cache", "updated", "userGame"),
    ("replaced", "userGame"),
    ("userGame",),
)


def decode_toplogin(raw: Any) -> dict[str, Any] | None:
    """Accept parsed JSON, plain JSON text, or the URL-encoded base64 wrapper the game uses."""
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, bytes):
        text = raw.decode("utf-8-sig", errors="replace").strip()
    else:
        text = str(raw or "").strip()
    if not text:
        return None
    try:
        data = json.loads(text)
    except ValueError:
        data = None
    if isinstance(data, dict):
        return data
    try:
        value = unquote(text)
        value += "=" * (-len(value) % 4)
        decoded = base64.b64decode(value.encode("ascii"), altchars=b"-_", validate=True)
        data = json.loads(decoded)
    except (UnicodeDecodeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _dig(data: dict[str, Any], path: tuple[str, ...]) -> Any:
    node: Any = data
    for key in path:
        if not isinstance(node, dict):
            return None
        node = node.get(key)
    return node


def _int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _str(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _table(data: dict[str, Any], name: str) -> list[dict[str, Any]]:
    """All rows of one user table from ``cache.replaced`` plus later ``cache.updated`` rows."""
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for base in (("cache", "replaced"), ("cache", "updated"), ("replaced",), ("updated",)):
        table = _dig(data, base + (name,))
        if not isinstance(table, list):
            continue
        for row in table:
            if not isinstance(row, dict):
                continue
            fingerprint = json.dumps(row, sort_keys=True, ensure_ascii=False, default=str)
            if fingerprint in seen:
                continue
            seen.add(fingerprint)
            rows.append(row)
    return rows


def table_sizes(data: dict[str, Any] | None) -> dict[str, int]:
    """Row count of every table in a game response, for diagnostics; row contents stay out of it.

    Tables under ``cache.updated`` get a ``+`` so partial updates are told apart from full ones.
    """
    sizes: dict[str, int] = {}
    cache = data.get("cache") if isinstance(data, dict) else None
    for section in ("replaced", "updated"):
        block = cache.get(section) if isinstance(cache, dict) else None
        if not isinstance(block, dict):
            continue
        for name, rows in block.items():
            if isinstance(rows, list):
                sizes[f"{name}{'+' if section == 'updated' else ''}"] = len(rows)
    return sizes


def collection_totals(snapshot: dict[str, Any] | None, game_data: GameData, rarity: int = 5) -> tuple[int, int, int | None]:
    """``(copies held, servants held, copies ever obtained)`` for servants of ``rarity``.

    The last value is ``None`` when the 图鉴 table is missing from the account data or does
    not carry a total, so callers never show a made-up zero.
    """
    collection = (snapshot or {}).get("collection") or []
    if not collection:
        return 0, 0, None
    wanted = {
        int(entry["svt_id"])
        for entry in collection
        if (item := game_data.get_servant(int(entry["svt_id"]))) is not None and item.rarity == rarity
    }
    held = [entry for entry in (snapshot or {}).get("servants") or [] if int(entry.get("svt_id") or 0) in wanted]
    totals = [int(entry.get("total_get") or 0) for entry in collection if int(entry["svt_id"]) in wanted]
    return len(held), len({int(entry["svt_id"]) for entry in held}), (sum(totals) if any(totals) else None)


def banner_category(banner: Any, gacha_id: int = 0) -> str:
    """Sort a ``userGacha`` row into friend / paid lucky bag / pickup / story / unknown."""
    if gacha_id < FRIEND_GACHA_MAX_ID or (banner is not None and banner.gacha_type == "friendPoint"):
        return GACHA_FRIEND
    if banner is None:
        return GACHA_UNKNOWN
    if banner.gacha_type == "chargeStone":
        return GACHA_LUCKY_BAG
    return GACHA_PICKUP if banner.is_pickup else GACHA_STORY


def counter_category(entry: dict[str, Any], banner: Any) -> str:
    """Category of a ``userGacha`` counter, decided by what the game data knows now.

    A snapshot keeps the category as it was at sync time. A banner the data has learned about
    since, such as one from the early-CN supplement, is classified by the banner itself instead
    of by the stored "unknown", so old snapshots need no new sync.
    """
    gacha_id = _int(entry.get("gacha_id"))
    if banner is not None:
        return banner_category(banner, gacha_id)
    return _str(entry.get("category")) or banner_category(None, gacha_id)


def is_friend_gacha(entry: dict[str, Any]) -> bool:
    """True for friend-point / newbie summon counters, also in snapshots saved before categories existed."""
    category = entry.get("category")
    if category:
        return category == GACHA_FRIEND
    return _int(entry.get("gacha_id")) < FRIEND_GACHA_MAX_ID


def clean_master_name(name: Any) -> str:
    """Strip the ``[FF0000]`` / ``[-]`` color markup the game stores inside master names."""
    text = re.sub(r"\[[0-9A-Za-z_-]+\]", "", _str(name))
    return text.strip()


def is_toplogin(data: dict[str, Any] | None) -> bool:
    """True when ``data`` carries a ``userGame`` row, i.e. looks like a ``toplogin`` response."""
    if not isinstance(data, dict):
        return False
    for path in USER_GAME_PATHS:
        rows = _dig(data, path)
        if isinstance(rows, list) and any(isinstance(row, dict) for row in rows):
            return True
    return False


def current_ap(master: dict[str, Any], at: int, captured_at: int = 0) -> int:
    """AP at time ``at``, extrapolated from the snapshot's ``master`` block.

    AP recovers 1 per 5 minutes until ``act_recover_at``; ``captured_at`` is when the
    snapshot was taken, so the result is an estimate that assumes no AP was spent since.
    """
    act_max = _int(master.get("act_max"))
    recover_at = _int(master.get("act_recover_at"))
    missing = max(0.0, (recover_at - captured_at) / AP_RECOVER_SECONDS)
    regen = max(0.0, (at - captured_at) / AP_RECOVER_SECONDS)
    ap = min(float(act_max), act_max - missing + regen)
    return int(ap) + _int(master.get("act_carry"))


def parse_toplogin(data: dict[str, Any] | None, game_data: GameData, *, now: int = 0) -> dict[str, Any] | None:
    """Build the normalized account snapshot stored by the plugin; ``None`` if not ``toplogin``."""
    if not is_toplogin(data):
        return None
    captured_at = now or _int(_dig(data, ("cache", "serverTime")))
    user_game_row = next(
        (
            row
            for path in USER_GAME_PATHS
            for row in ((_dig(data, path) or []) if isinstance(_dig(data, path), list) else [])
            if isinstance(row, dict)
        ),
        {},
    )
    user_game = dict(user_game_row)
    user_game["capturedAt"] = captured_at

    items = sorted(
        (
            {"id": _int(row.get("itemId")), "num": max(0, _int(row.get("num")))}
            for row in _table(data, "userItem")
            if _int(row.get("itemId"))
        ),
        key=lambda entry: entry["id"],
    )
    items = [entry for entry in items if entry["num"] > 0]

    servants, equips, other_cards = _split_cards(data, game_data)
    login_rows = _table(data, "userLogin")
    tbl_rows = _table(data, "tblUserGame")
    # every banner the account ever summoned on, with the game's own pull counter
    gacha_counts = _gacha_counts(data, game_data)
    # the in-game 图鉴: one row per servant ever met or obtained, with the total obtained
    collection, collection_skipped = _collection(data, game_data)
    has_summon_counts = any(
        _int(row.get("status")) == COLLECTION_OBTAINED and "getNum" in row for row in _table(data, "userSvtCollection")
    )
    present: dict[tuple[int, int], int] = {}
    for row in _table(data, "userPresentBox"):
        key = (_int(row.get("objectId")), _int(row.get("giftType")))
        present[key] = present.get(key, 0) + max(0, _int(row.get("num")))
    snapshot = {
        "format": SNAPSHOT_FORMAT,
        "version": SNAPSHOT_VERSION,
        "region": SNAPSHOT_REGION,
        "captured_at": captured_at,
        "master": {
            "name": clean_master_name(user_game.get("name")),
            "lv": _int(user_game.get("lv")),
            "exp": _int(user_game.get("exp")),
            "qp": _int(user_game.get("qp")),
            "stone": _int(user_game.get("stone")),
            "free_stone": _int(user_game.get("freeStone")),
            "charge_stone": _int(user_game.get("chargeStone")),
            "act_max": _int(user_game.get("actMax")),
            "act_recover_at": _int(user_game.get("actRecoverAt")),
            "act_carry": _int(user_game.get("carryOverActPoint")),
            "cost_max": _int(user_game.get("costMax")),
            "friend_code": _str(user_game.get("friendCode")),
            "mana": _int(user_game.get("mana")),
            "rare_pri": _int(user_game.get("rarePri")),
            "svt_keep": _int(user_game.get("svtKeep")),
            "svt_equip_keep": _int(user_game.get("svtEquipKeep")),
            "created_at": _int(user_game.get("createdAt")),
            "app_uid": _str(user_game.get("appuid")),
            "app_name": _str(user_game.get("appname")),
        },
        "friend_point": _int(tbl_rows[0].get("friendPoint")) if tbl_rows else 0,
        "login": (
            {
                "seq": _int(login_rows[0].get("seqLoginCount")),
                "total": _int(login_rows[0].get("totalLoginCount")),
                "last_at": _int(login_rows[0].get("lastLoginAt")),
            }
            if login_rows
            else {"seq": 0, "total": 0, "last_at": 0}
        ),
        "tickets": next((entry["num"] for entry in items if entry["id"] == TICKET_ITEM_ID), 0),
        "items": items,
        "servants": servants,
        "equips": equips,
        "other_cards": other_cards,
        "gacha_counts": gacha_counts,
        "collection": collection,
        "collection_skipped": collection_skipped,
        # a 图鉴 without ``getNum`` cannot tell summoned copies from exchanged or gifted ones
        "has_summon_counts": has_summon_counts,
        "present_box": [
            {"object_id": object_id, "gift_type": gift_type, "num": num}
            for (object_id, gift_type), num in sorted(present.items(), key=lambda pair: -pair[1])
        ],
        "command_codes": sorted({_int(row.get("commandCodeId")) for row in _table(data, "userCommandCode")}),
    }
    return snapshot


def _gacha_counts(data: dict[str, Any], game_data: GameData) -> list[dict[str, Any]]:
    """``userGacha`` rows with what the game kept beside each banner's pull counter.

    ``userGacha.createdAt`` is the banner's first summon; the row is never stamped again. The
    banner's pickup ★5 counter (``userGachaPickupCollateral``, created with the first summon)
    and its bonus counter (``userGachaExtraCount``, created during the first sitting) are, so
    the later of their stamps is the last summon the game dated. The counter row also holds
    how many pickup ★5 came out and how many summons followed the last one.
    """
    collateral = [row for row in _table(data, "userGachaPickupCollateral") if _int(row.get("rarity") or 5) == 5]
    extra = _table(data, "userGachaExtraCount")
    entries: list[dict[str, Any]] = []
    for row in _table(data, "userGacha"):
        gacha_id = _int(row.get("gachaId"))
        if not gacha_id:
            continue
        first = _int(row.get("createdAt"))
        pickup = next(
            (
                entry
                for entry in collateral
                if first > 0 and _int(entry.get("createdAt")) > 0 and abs(_int(entry.get("createdAt")) - first) <= PICKUP_ROW_TOLERANCE
            ),
            None,
        )
        stamps = [
            _int(entry.get("updatedAt"))
            for entry in extra
            if first > 0 and 0 <= _int(entry.get("createdAt")) - first <= EXTRA_ROW_TOLERANCE
        ]
        if pickup is not None:
            stamps.append(_int(pickup.get("updatedAt")))
        entries.append(
            {
                "gacha_id": gacha_id,
                "num": max(0, _int(row.get("num"))),
                "created_at": first,
                "category": banner_category(game_data.banner_by_id(gacha_id), gacha_id),
                "last_pull_at": max((stamp for stamp in stamps if stamp >= first), default=0),
                "pickup_get": max(0, _int(pickup.get("getNum"))) if pickup is not None else None,
                "pickup_lose": max(0, _int(pickup.get("stackLoseNum"))) if pickup is not None else None,
            }
        )
    return sorted(entries, key=lambda entry: (entry["created_at"], entry["gacha_id"]), reverse=True)


def _split_cards(
    data: dict[str, Any], game_data: GameData
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int]:
    """Split ``userSvt`` / ``userSvtStorage`` rows into servants, craft essences and other cards."""
    servants: list[dict[str, Any]] = []
    equips: list[dict[str, Any]] = []
    other_cards = 0
    for table, in_storage in (("userSvt", False), ("userSvtStorage", True)):
        for row in _table(data, table):
            svt_id = _int(row.get("svtId"))
            if not svt_id:
                continue
            if game_data.get_servant(svt_id) is not None and game_data.is_obtainable_servant(svt_id):
                servants.append(
                    {
                        "svt_id": svt_id,
                        "user_svt_id": _int(row.get("id")),
                        "lv": _int(row.get("lv")),
                        "ascension": _int(row.get("limitCount")),
                        "grail": _int(row.get("exceedCount")),
                        "skills": [
                            _int(row.get("skillLv1")),
                            _int(row.get("skillLv2")),
                            _int(row.get("skillLv3")),
                        ],
                        "np": _int(row.get("treasureDeviceLv1")),
                        "hp": _int(row.get("hp")),
                        "atk": _int(row.get("atk")),
                        "locked": _int(row.get("isLock")) == 1 or _int(row.get("status")) & 1 == 1,
                        "storage": in_storage,
                        "created_at": _int(row.get("createdAt")),
                    }
                )
            elif game_data.get_equip(svt_id) is not None:
                equips.append(
                    {
                        "svt_id": svt_id,
                        "lv": _int(row.get("lv")),
                        "locked": _int(row.get("isLock")) == 1 or _int(row.get("status")) & 1 == 1,
                        "storage": in_storage,
                        # the first copy's obtain time: copies merged into the card lose theirs
                        "created_at": _int(row.get("createdAt")),
                        "limit_count": _int(row.get("limitCount")),
                    }
                )
            else:
                other_cards += 1
    servants.sort(key=lambda entry: (-_servant_rarity(entry["svt_id"], game_data), entry["svt_id"], -entry["lv"]))
    equips.sort(key=lambda entry: entry["svt_id"])
    return servants, equips, other_cards


def _collection(data: dict[str, Any], game_data: GameData) -> tuple[list[dict[str, Any]], int]:
    """``userSvtCollection`` rows of obtained servants.

    Returns them with the number of obtained rows left out because they are not ordinary
    servants: enemy-only 图鉴 entries and servants the game data does not know.
    """
    rows: list[dict[str, Any]] = []
    unknown = 0
    for row in _table(data, "userSvtCollection"):
        svt_id = _int(row.get("svtId"))
        if not svt_id or _int(row.get("status")) != COLLECTION_OBTAINED:
            continue
        if game_data.get_servant(svt_id) is None or not game_data.is_obtainable_servant(svt_id):
            unknown += 1
            continue
        rows.append(
            {
                "svt_id": svt_id,
                "total_get": max(0, _int(row.get("totalGetNum"))),
                "get_num": max(0, _int(row.get("getNum"))),
                "np_max": _int(row.get("treasureDeviceLv1")),
                "first_at": _int(row.get("createdAt")),
                "last_at": _int(row.get("updatedAt")),
            }
        )
    rows.sort(key=lambda entry: entry["svt_id"])
    return rows, unknown


def _servant_rarity(svt_id: int, game_data: GameData) -> int:
    item = game_data.get_servant(svt_id)
    return item.rarity if item else 0


def looks_like_snapshot(data: Any) -> bool:
    """True for this plugin's own snapshot export (``format`` marker present)."""
    return isinstance(data, dict) and data.get("format") == SNAPSHOT_FORMAT


def summarize_counts(snapshot: dict[str, Any]) -> dict[str, int]:
    """Quick totals used by the account card and text fallbacks.

    ``gacha_pulls`` / ``gacha_banners`` leave out friend-point and newbie summons; the paid
    lucky bags are counted per banner (one paid summon per bag).
    """
    counts = snapshot.get("gacha_counts") or []
    regular = [entry for entry in counts if not is_friend_gacha(entry)]
    return {
        "servants": len(snapshot.get("servants") or []),
        "servant_kinds": len({entry["svt_id"] for entry in snapshot.get("servants") or []}),
        "equips": len(snapshot.get("equips") or []),
        "equip_kinds": len({entry["svt_id"] for entry in snapshot.get("equips") or []}),
        "other_cards": _int(snapshot.get("other_cards")),
        "gacha_banners": len(regular),
        "gacha_pulls": sum(_int(entry.get("num")) for entry in regular),
        "friend_point_pulls": sum(_int(entry.get("num")) for entry in counts if is_friend_gacha(entry)),
        "lucky_bags": sum(1 for entry in regular if entry.get("category") == GACHA_LUCKY_BAG),
        "collection_kinds": len(snapshot.get("collection") or []),
        "collection_total": sum(_int(entry.get("total_get")) for entry in snapshot.get("collection") or []),
        "items": len(snapshot.get("items") or []),
        "present": sum(_int(entry.get("num")) for entry in snapshot.get("present_box") or []),
    }
