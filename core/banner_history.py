"""Summons older than the in-game 召唤履历, restored from what the game keeps about them.

The history keeps about two months. Older summons survive only as counts, so nothing here
recreates single pulls. A banner's pull counter (``userGacha``) says how many, its pickup ★5
counter (``userGachaPickupCollateral``) how many pickup ★5 came out of it and how many summons
followed the last one, the 图鉴 (``userSvtCollection.getNum``) how many copies of each servant
summons gave, and a servant card the obtain time of its first copy (``userSvt.createdAt``).
A copy is attributed to a banner by that card time, by that counter, or by its servant having
been on rate-up in exactly one banner open when its card is dated; every other copy is
reported apart in ``unplaced`` and never spread over banners.
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Any

from .account import SNAPSHOT_VERSION, counter_category, is_friend_gacha, summarize_counts
from .analysis import PITY_THRESHOLD, is_daily_rotation, is_five_servant
from .gacha import KIND_EQUIP, KIND_SERVANT
from .gamedata import CLASS_LABELS, GameData, GameItem, normalize_class

GRACE_SECONDS = 15 * 60
"""Length assumed for a sitting whose last summon the game did not date."""
SLACK_SECONDS = 10 * 60
"""Summons after the game's last stamp on a banner that still belong to that sitting."""
SITTING_LIMIT = 6 * 60 * 60
"""First and last summon further apart than this were made on different days."""

BASIS_CARD = "card"
"""The copy's first card carries this obtain time."""
BASIS_COUNTER = "counter"
"""The banner's pickup ★5 counter says the copy came out of it; its time is not kept."""
BASIS_RATE_UP = "rateup"
"""The copy's card is dated while exactly one banner that had its servant on rate-up was open."""

_TITLE_CLASS_RE = re.compile(r"[（(]([^（）()]+)[）)]")


def banner_history(
    records: list[dict[str, Any]], snapshot: dict[str, Any] | None, game_data: GameData
) -> dict[str, Any] | None:
    """Every banner the account summoned on, with its summons beyond the local ``records`` restored.

    ``banners`` holds one row per non friend-point banner, oldest first: ``pulls`` are the
    summons before the records and ``five_rows`` the ★5 servants that came out of them.
    ``unplaced`` holds every copy that belongs to no banner. They count in ``five`` all the same,
    so that no figure falls short; the trend card lays them on the first point of its curve,
    where they do not read as a late run of luck.
    ``None`` without a 图鉴 or without summons. Craft essences and ★4 servants older than the
    history are counted from the cards still held, so they are lower bounds unless ``ce_exact``
    / ``four_exact`` says otherwise.
    """
    if not snapshot or not snapshot.get("collection"):
        return None
    counts = summarize_counts(snapshot)
    if not counts["gacha_pulls"]:
        return None

    on_banner: Counter = Counter()
    first_record: dict[int, int] = {}
    recorded_pulls: set[tuple[int, int]] = set()
    local_servant: Counter = Counter()
    local_five: dict[int, list[int]] = {}
    local_four: Counter = Counter()
    local_four_banner: Counter = Counter()
    local_ce: Counter = Counter()
    card_times: dict[int, int] = {}
    for entry in snapshot.get("servants") or []:
        svt_id = int(entry.get("svt_id") or 0)
        stamp = int(entry.get("created_at") or 0)
        if svt_id and stamp and (svt_id not in card_times or stamp < card_times[svt_id]):
            card_times[svt_id] = stamp
    for record in records:
        banner_id = int(record.get("banner_id") or 0)
        svt_id = int(record.get("svt_id") or 0)
        stamp = int(record.get("ts") or 0)
        on_banner[banner_id] += 1
        if banner_id and stamp and (banner_id not in first_record or stamp < first_record[banner_id]):
            first_record[banner_id] = stamp
        if record.get("kind") == KIND_SERVANT:
            recorded_pulls.add((svt_id, stamp))
            if is_five_servant(record):
                local_servant[svt_id] += 1
                local_five.setdefault(banner_id, []).append(svt_id)
            elif int(record.get("rarity") or 0) == 4:
                local_four[svt_id] += 1
                local_four_banner[banner_id] += 1
        elif record.get("kind") == KIND_EQUIP and int(record.get("rarity") or 0) == 5:
            local_ce[banner_id] += 1

    rows: list[dict[str, Any]] = []
    for entry in snapshot.get("gacha_counts") or []:
        gacha_id = int(entry.get("gacha_id") or 0)
        summons = int(entry.get("num") or 0)
        if gacha_id <= 0 or summons <= 0 or is_friend_gacha(entry):
            continue
        banner = game_data.banner_by_id(gacha_id)
        rows.append(
            {
                "gacha_id": gacha_id,
                # shown under the supplement's title; a pickup is read off the name the game gave it
                "name": banner.display_name if banner is not None else f"卡池 {gacha_id}",
                "label": banner.name if banner is not None else "",
                "closed_at": banner.closed_at if banner is not None else 0,
                "category": counter_category(entry, banner),
                "summons": summons,
                "recorded": min(summons, on_banner.get(gacha_id, 0)),
                "pulls": summons - min(summons, on_banner.get(gacha_id, 0)),
                "recorded_at": int(entry.get("created_at") or 0),
                "last_pull_at": int(entry.get("last_pull_at") or 0),
                "pickup": _announced_pickup(banner, game_data),
                "pickup_inferred": False,
                "pickup_get": entry.get("pickup_get"),
                # a daily banner restarts its count at 0:00; this counter was not checked against that
                "pickup_lose": None if banner is not None and is_daily_rotation(banner) else entry.get("pickup_lose"),
                "five_rows": [],
                "four_rows": [],
                "ce_cards": 0,
                "counter_gap": 0,
            }
        )
    rows.sort(key=lambda row: (row["recorded_at"], row["gacha_id"]))

    # When a banner's summons before the records were made: from its first summon to shortly
    # after the game's last stamp, ending where the records or another banner's sitting begin.
    windows: list[tuple[int, int, int]] = []
    for index, row in enumerate(rows):
        if row["pulls"] <= 0:
            continue
        start, last = row["recorded_at"], row["last_pull_at"]
        limit = first_record.get(row["gacha_id"])
        if index + 1 < len(rows) and rows[index + 1]["recorded_at"] > start:
            following = rows[index + 1]["recorded_at"]
            limit = following if limit is None else min(limit, following)
        spans = [(start, start + GRACE_SECONDS)]
        if last > start:
            if last - start > SITTING_LIMIT:
                spans.append((last - GRACE_SECONDS, last + SLACK_SECONDS))
            else:
                spans = [(start, last + SLACK_SECONDS)]
        for begin, end in spans:
            if limit is not None:
                end = min(end, limit)
            if begin < end:
                windows.append((begin, end, index))

    def owner(stamp: int) -> int | None:
        """Index of the banner whose earlier sitting was under way at ``stamp``; the latest begun wins."""
        hits = [index for begin, end, index in windows if begin <= stamp < end]
        return max(hits, key=lambda index: (rows[index]["recorded_at"], index)) if hits else None

    # Copies the 图鉴 says summons gave, less the ones on record. Without ``getNum`` exchanged
    # and gifted copies cannot be told apart, so nothing is attributed to a banner.
    by_summon = bool(snapshot.get("has_summon_counts", True))
    left: dict[int, int] = {}
    has_total = False
    account_five = 0
    for entry in snapshot["collection"]:
        svt_id = int(entry.get("svt_id") or 0)
        item = game_data.get_servant(svt_id)
        if item is None or item.rarity != 5:
            continue
        summoned = int(entry.get("get_num") or 0)
        total = int(entry.get("total_get") or 0)
        has_total = has_total or total > 0
        copies = summoned if by_summon else total
        account_five += copies
        left[svt_id] = max(0, copies - local_servant[svt_id])

    unplaced: list[dict[str, Any]] = []
    # a first card dated outside every sitting: a pickup counter may still claim its copy
    undated: dict[int, int] = {}
    if by_summon:
        for svt_id in sorted(left):
            if left[svt_id] <= 0:
                continue
            stamp = card_times.get(svt_id, 0)
            # only the first copy has a card time, and only while it is not on record
            if not stamp or (svt_id, stamp) in recorded_pulls:
                continue
            index = owner(stamp)
            if index is None:
                undated[svt_id] = stamp
            else:
                rows[index]["five_rows"].append({"svt_id": svt_id, "ts": stamp, "up": None, "basis": BASIS_CARD})
                left[svt_id] -= 1

        # a banner whose pickup list the game data lacks: the ★5 it gave is the one its title names
        for row in rows:
            if not row["pickup"]:
                named = _named_in(row["label"], [game_data.get_servant(copy["svt_id"]) for copy in row["five_rows"]])
                if named is not None:
                    row["pickup"] = [named]
                    row["pickup_inferred"] = True
            for copy in row["five_rows"]:
                copy["up"] = copy["svt_id"] in row["pickup"] if row["pickup"] else None

        # the pickup counter completes what the card times left open
        for row in rows:
            if row["pulls"] <= 0 or row["pickup_get"] is None or not row["pickup"]:
                continue
            on_record = local_five.get(row["gacha_id"], [])
            placed_up = sum(1 for copy in row["five_rows"] if copy["up"] is True)
            remaining = int(row["pickup_get"]) - sum(on_record.count(svt_id) for svt_id in row["pickup"]) - placed_up
            while remaining > 0:
                svt_id = next((svt_id for svt_id in row["pickup"] if left.get(svt_id, 0) > 0), None)
                if svt_id is None:
                    # the counter names more pickup ★5 than the 图鉴 has copies left: none are invented
                    row["counter_gap"] = remaining
                    break
                row["five_rows"].append({"svt_id": svt_id, "ts": 0, "up": True, "basis": BASIS_COUNTER})
                left[svt_id] -= 1
                remaining -= 1

        # a first card dated outside every sitting, of a servant that exactly one banner open at
        # that moment had on rate-up: it came out of that banner. The sittings of the oldest
        # banners are not dated, so a copy earned an hour into a sitting falls outside their windows
        for svt_id, stamp in sorted(undated.items()):
            if left.get(svt_id, 0) <= 0:
                continue
            rate_up = [
                row
                for row in rows
                if row["pulls"] > 0 and svt_id in row["pickup"] and row["recorded_at"] <= stamp <= row["closed_at"] + SLACK_SECONDS
            ]
            if len(rate_up) == 1:
                rate_up[0]["five_rows"].append({"svt_id": svt_id, "ts": stamp, "up": True, "basis": BASIS_RATE_UP})
                left[svt_id] -= 1
                del undated[svt_id]
    for svt_id in sorted(left):
        # what no banner claims is reported as it is, with the card date when there is one
        for _ in range(left[svt_id]):
            unplaced.append({"svt_id": svt_id, "ts": undated.pop(svt_id, 0)})

    # cards the account still holds date only their first copy, and only since snapshot v3
    equips = snapshot.get("equips") or []
    dated = not equips or any("created_at" in entry for entry in equips)
    if dated:
        for entry in equips:
            stamp = int(entry.get("created_at") or 0)
            item = game_data.get_equip(int(entry.get("svt_id") or 0))
            index = owner(stamp) if stamp and item is not None and item.rarity == 5 else None
            if index is not None:
                rows[index]["ce_cards"] += 1
        if by_summon:
            for entry in snapshot["collection"]:
                svt_id = int(entry.get("svt_id") or 0)
                item = game_data.get_servant(svt_id)
                stamp = card_times.get(svt_id, 0)
                if item is None or item.rarity != 4 or int(entry.get("get_num") or 0) <= local_four[svt_id]:
                    continue
                index = owner(stamp) if stamp and (svt_id, stamp) not in recorded_pulls else None
                if index is not None:
                    rows[index]["four_rows"].append({"svt_id": svt_id, "ts": stamp})

    for row in rows:
        banner_id = row["gacha_id"]
        local_ids = local_five.get(banner_id, [])
        local_up = sum(1 for svt_id in local_ids if row["pickup"] and svt_id in row["pickup"])
        row["local_five"] = len(local_ids)
        row["local_up"] = local_up
        row["local_off"] = len(local_ids) - local_up if row["pickup"] else 0
        row["local_ce"] = local_ce[banner_id]
        row["five"] = len(row["five_rows"])
        # dated copies first, in the order they came out
        row["five_rows"].sort(key=lambda copy: (copy["ts"] == 0, copy["ts"], copy["svt_id"]))
        row["four_rows"].sort(key=lambda copy: (copy["ts"], copy["svt_id"]))
        row["up_five"] = sum(1 for copy in row["five_rows"] if copy["up"] is True)
        row["off_five"] = sum(1 for copy in row["five_rows"] if copy["up"] is False)
        row["unknown_five"] = row["five"] - row["up_five"] - row["off_five"]
        row["five_total"] = row["five"] + len(local_ids)
        row["up_total"] = row["up_five"] + local_up
        row["off_total"] = row["off_five"] + row["local_off"]
        if row["pickup_lose"] is not None:
            row["streak"] = int(row["pickup_lose"])
            # without any pickup ★5 there is no last one; with one at pull 330 the game guaranteed it
            row["last_up_pull"] = max(1, row["summons"] - row["pickup_lose"]) if row["pickup_get"] else None
            row["guaranteed"] = row["last_up_pull"] == PITY_THRESHOLD
        else:
            row["last_up_pull"] = None
            row["streak"] = None
            row["guaranteed"] = False
        # cards still held date only their first copy: before the records they give a lower bound
        earlier = row["pulls"] > 0
        row["four_exact"] = not earlier
        row["ce_exact"] = not earlier
        if earlier and not dated:
            row["four"] = None
            row["ce_five"] = None
        else:
            row["four"] = local_four_banner[banner_id] + len(row["four_rows"])
            row["ce_five"] = row["local_ce"] + row["ce_cards"]

    pulls = sum(row["pulls"] for row in rows)
    five = sum(row["five"] for row in rows) + len(unplaced)
    five = None if not by_summon and not has_total else five
    return {
        "banners": rows,
        "pulls": pulls,
        "five": five,
        "unplaced": unplaced,
        "unattributed": len(unplaced),
        "usable": pulls > 0 and five is not None,
        "account_pulls": counts["gacha_pulls"],
        "account_five": account_five,
        # when the game reported all this; records newer than that know better
        "captured_at": int(snapshot.get("captured_at") or 0),
        # the pickup counters and card dates arrived in v3: older account data cannot attribute per banner
        "stale": int(snapshot.get("version") or 0) < SNAPSHOT_VERSION,
    }


def _announced_pickup(banner: Any, game_data: GameData) -> list[int]:
    """Pickup ★5 servants of ``banner`` as its game data lists them."""
    ids: list[int] = []
    for svt_id in (banner.featured_svt_ids if banner is not None else ()):
        item = game_data.get_servant(svt_id)
        if item is not None and item.rarity == 5 and svt_id not in ids:
            ids.append(svt_id)
    return ids


def _named_in(title: str, items: list[GameItem | None]) -> int | None:
    """The one servant among ``items`` whose name the banner ``title`` announces, or ``None``."""
    hits = [item for item in items if item is not None and item.name and item.name in title]
    # when one name belongs to several servants the title names the class in parentheses
    classes = {klass for word in _TITLE_CLASS_RE.findall(title) if (klass := normalize_class(word)) in CLASS_LABELS}
    if classes:
        hits = [item for item in hits if item.class_name in classes]
    if not hits:
        return None
    longest = max(len(item.name) for item in hits)
    best = {item.svt_id for item in hits if len(item.name) == longest}
    return next(iter(best)) if len(best) == 1 else None
