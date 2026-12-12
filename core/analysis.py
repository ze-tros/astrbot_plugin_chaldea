"""Gacha analysis: banner attribution, UP/off-banner judgement, 330 pity and box summaries.

Pure functions over normalized records (see :mod:`core.gacha`) and :class:`core.gamedata.GameData`.
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Any

from .gacha import KIND_EQUIP, KIND_SERVANT
from .gamedata import Banner, GameData

PITY_THRESHOLD = 330
"""On a limited pickup summon, the 330th summon guarantees a pickup ★5 if none came earlier."""

FIVE_SERVANT_RATE = 0.01
"""Chance for one summon to give a ★5 servant: the in-game 概率公示 lists ★5 servants at 1%."""

CURVE_POINTS = 1500
"""Coordinates a rate curve keeps at most besides every ★5 servant and the first and last pull."""

CN_TZ_OFFSET = 8
"""UTC offset of 国服; daily-rotation banners reset at 0:00 Beijing time."""

_DAILY_ROTATION_RE = re.compile(r"每日替换|日替|每天替换")
_DAY_SECONDS = 86400


def is_daily_rotation(banner: Any) -> bool:
    """True when a single banner id changes its lineup every day.

    Most daily banners get one id per day in the game data and need nothing special;
    this catches the few that keep one id across days.
    """
    return bool(
        banner is not None
        and _DAILY_ROTATION_RE.search(banner.name)
        and banner.closed_at - banner.opened_at > _DAY_SECONDS + 3600
    )


def day_index(ts: int, tz_offset: int) -> int:
    """Serial day number of ``ts`` in the given UTC offset."""
    return (int(ts) + int(tz_offset) * 3600) // _DAY_SECONDS

SESSION_GAP_SECONDS = 30 * 60
"""Pulls closer together than this are treated as one sitting on the same banner."""

LONG_BANNER_SECONDS = 400 * 86400
"""Banners open longer than this (永久/福袋) are not guessed as a session's banner."""


def ordered_records(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Records sorted oldest first, keeping batch order (``n``) inside one timestamp."""
    clean = [r for r in (records or []) if isinstance(r, dict)]
    return sorted(clean, key=lambda r: (_ts(r), _n(r)))


def _ts(record: dict[str, Any]) -> int:
    try:
        return int(record.get("ts") or 0)
    except (TypeError, ValueError):
        return 0


def _n(record: dict[str, Any]) -> int:
    try:
        return int(record.get("n") or 0)
    except (TypeError, ValueError):
        return 0


def _rarity(record: dict[str, Any]) -> int:
    try:
        return int(record.get("rarity") or 0)
    except (TypeError, ValueError):
        return 0


def _svt_id(record: dict[str, Any]) -> int:
    try:
        return int(record.get("svt_id") or 0)
    except (TypeError, ValueError):
        return 0


def _banner_id(record: dict[str, Any]) -> int:
    try:
        return int(record.get("banner_id") or 0)
    except (TypeError, ValueError):
        return 0


def is_five_servant(record: dict[str, Any]) -> bool:
    return record.get("kind") == KIND_SERVANT and _rarity(record) == 5


def _infer_banner(chunk: list[dict[str, Any]], candidates: list[Banner]) -> int:
    """Guess the stone banner a sitting of pulls was made on (``0`` = 常驻 / unknown)."""
    if not candidates:
        return 0

    # A featured servant appearing in the pulls is the strongest hint; weight by rarity.
    hits: dict[int, int] = {}
    for record in chunk:
        svt_id = _svt_id(record)
        if not svt_id or record.get("kind") != KIND_SERVANT:
            continue
        for banner in candidates:
            if svt_id in banner.featured_svt_ids:
                hits[banner.gacha_id] = hits.get(banner.gacha_id, 0) + _rarity(record)
    if hits:
        return max(hits.items(), key=lambda pair: (pair[1], pair[0]))[0]

    featured = [banner for banner in candidates if banner.featured_svt_ids]
    limited = [
        banner for banner in featured if banner.closed_at - banner.opened_at < LONG_BANNER_SECONDS
    ]
    pool = limited or featured
    if pool:
        return max(pool, key=lambda banner: (banner.opened_at, banner.gacha_id)).gacha_id
    return 0


def assign_banners(records: list[dict[str, Any]], game_data: GameData) -> list[dict[str, Any]]:
    """Return chronological copies with ``banner_id`` resolved and ``banner_inferred`` flagged.

    An explicit ``banner_id`` wins. Records of one sitting without one inherit the explicit id
    used by the rest of that sitting, or otherwise the banner inferred for the sitting.
    """
    out = [dict(row) for row in ordered_records(records)]
    # Both lists are chronological. For sessions without an explicit id, only consider
    # banners open throughout the session, advancing through the schedule just once.
    active: list[Banner] = []
    schedule = iter(game_data.banners)
    upcoming = next(schedule, None)
    start = 0
    for index in range(1, len(out) + 1):
        boundary = index == len(out) or _ts(out[index]) - _ts(out[index - 1]) > SESSION_GAP_SECONDS
        if not boundary:
            continue
        chunk = out[start:index]
        explicit = Counter(
            _banner_id(record) for record in chunk if game_data.banner_by_id(_banner_id(record))
        )
        if explicit:
            chosen = explicit.most_common(1)[0][0]
            for record in chunk:
                record["banner_inferred"] = not game_data.banner_by_id(_banner_id(record))
                if record["banner_inferred"]:
                    record["banner_id"] = chosen
        else:
            first_ts, last_ts = _ts(chunk[0]), _ts(chunk[-1])
            while upcoming is not None and upcoming.opened_at <= first_ts:
                if upcoming.gacha_type == "stone" and upcoming.closed_at > last_ts:
                    active.append(upcoming)
                upcoming = next(schedule, None)
            active = [banner for banner in active if banner.closed_at > last_ts]
            inferred = _infer_banner(chunk, active)
            for record in chunk:
                record["banner_id"] = inferred
                record["banner_inferred"] = True
        start = index
    return out


def _up_state(record: dict[str, Any], banner) -> bool | None:
    """``True`` pickup, ``False`` off-banner, ``None`` when the banner has no pickup list."""
    svt_id = _svt_id(record)
    if banner is None or record.get("kind") != KIND_SERVANT or not banner.featured_svt_ids or not svt_id:
        return None
    return svt_id in banner.featured_svt_ids


def luck_grade(avg_five: float | None, total: int) -> str:
    """A light-hearted rating from the average summons per 5★ servant (expected: 100)."""
    if avg_five is None or total < 200:
        return "样本不足"
    if avg_five <= 60:
        return "欧皇"
    if avg_five <= 80:
        return "欧气冲天"
    if avg_five <= 110:
        return "中规中矩"
    if avg_five <= 140:
        return "有点非"
    return "非酋"


def analyze(
    records: list[dict[str, Any]],
    game_data: GameData,
    *,
    target_banner_id: int = 0,
    tz_offset: int = CN_TZ_OFFSET,
) -> dict[str, Any]:
    """Compute overall totals, per-banner statistics, the 5★ history and 确定召唤 progress."""
    ordered = assign_banners(records, game_data)
    five_history: list[dict[str, Any]] = []
    five_gaps: list[int] = []
    up_five = off_five = unknown_five = 0
    by_banner: dict[int, list[dict[str, Any]]] = {}
    # pulls on a banner since its previous ★5 servant. FGO's 確定召喚 is counted per banner
    # and never carries over, so a streak across banners is not a meaningful number.
    banner_streak: Counter = Counter()
    counter = Counter()

    for record in ordered:
        counter["total"] += 1
        banner_id = _banner_id(record)
        by_banner.setdefault(banner_id, []).append(record)
        banner_streak[banner_id] += 1
        rarity = _rarity(record)
        if record.get("kind") == KIND_EQUIP:
            counter[f"equip{rarity}"] += 1
            continue
        if record.get("kind") == KIND_SERVANT:
            counter[f"servant{rarity}"] += 1
        if not is_five_servant(record):
            continue
        banner = game_data.banner_by_id(_banner_id(record))
        state = _up_state(record, banner)
        if state is True:
            up_five += 1
        elif state is False:
            off_five += 1
        else:
            unknown_five += 1
        # pulls on this banner up to and including this ★5, counted from the banner's previous ★5
        gap = banner_streak[banner_id]
        five_gaps.append(gap)
        five_history.append(
            {
                "ts": _ts(record),
                "name": str(record.get("name") or ""),
                "svt_id": _svt_id(record),
                "gap": gap,
                # running total of summons when this ★5 came, oldest first
                "pull": counter["total"],
                "up": state,
                "banner_id": banner_id,
                "banner_name": banner.display_name if banner else "",
                "inferred": bool(record.get("banner_inferred")),
            }
        )
        banner_streak[banner_id] = 0

    banners: list[dict[str, Any]] = []
    for banner_id, chunk in by_banner.items():
        banners.append(_banner_stats(banner_id, chunk, game_data, tz_offset))
    banners.sort(key=lambda entry: (entry["last_ts"], entry["banner_id"]), reverse=True)

    total = counter["total"]
    five_servants = len(five_history)
    avg_five = round(total / five_servants, 1) if five_servants else None
    # An unassigned pull (id 0) is valid when the data snapshot has no matching banner.
    # Prefer the newest eligible banner, falling back to a known non-pickup for its note.
    selected = target_banner_id
    if not selected or not game_data.banner_by_id(selected):
        selected = next((row["banner_id"] for row in banners if row["has_pity"]), 0)
        if not selected:
            selected = next((row["banner_id"] for row in banners if game_data.banner_by_id(row["banner_id"])), 0)
    target = pity_progress(ordered, game_data, selected, tz_offset=tz_offset) if selected else None
    return {
        "total": total,
        "five_servants": five_servants,
        "five_equips": counter["equip5"],
        "four_servants": counter["servant4"],
        "three_servants": counter["servant3"],
        "avg_five": avg_five,
        # shortest / longest number of pulls a ★5 servant took inside its own banner
        "best_gap": min(five_gaps) if five_gaps else None,
        "worst_gap": max(five_gaps) if five_gaps else None,
        "up_five": up_five,
        "off_five": off_five,
        "unknown_five": unknown_five,
        "luck": luck_grade(avg_five, total),
        "first_ts": _ts(ordered[0]) if ordered else 0,
        "last_ts": _ts(ordered[-1]) if ordered else 0,
        "unresolved": sum(1 for record in ordered if not _svt_id(record)),
        "untimed": sum(1 for record in ordered if not record.get("time_exact", True)),
        "banners": banners,
        "five_history": list(reversed(five_history)),
        "target": target,
        "records": ordered,
    }


def _banner_stats(
    banner_id: int,
    chunk: list[dict[str, Any]],
    game_data: GameData,
    tz_offset: int = CN_TZ_OFFSET,
) -> dict[str, Any]:
    banner = game_data.banner_by_id(banner_id)
    streak = 0
    five_rows: list[dict[str, Any]] = []
    five_count = up_count = off_count = four_up = 0
    for record in chunk:
        streak += 1
        if record.get("kind") == KIND_SERVANT and _rarity(record) in (3, 4):
            state = _up_state(record, banner)
            if state is True and _rarity(record) == 4:
                four_up += 1
        if not is_five_servant(record):
            continue
        state = _up_state(record, banner)
        five_count += 1
        if state is True:
            up_count += 1
        elif state is False:
            off_count += 1
        five_rows.append({"svt_id": _svt_id(record), "name": record.get("name"), "gap": streak, "up": state, "ts": _ts(record)})
        streak = 0
    featured = _featured_servants(banner, game_data) if banner else []
    targets = _pickup_five(banner, game_data) if banner else []
    pity_counter, _resets, _copies, _daily = (
        _count_pity(chunk, banner, {row["svt_id"] for row in targets}, tz_offset)
        if targets
        else (0, [], Counter(), False)
    )
    return {
        "banner_id": banner_id,
        "name": banner.display_name if banner else "常驻 / 未标注卡池",
        "inferred": any(record.get("banner_inferred") for record in chunk),
        "total": len(chunk),
        "five": five_count,
        "up_five": up_count,
        "off_five": off_count,
        "four_up": four_up,
        "streak": streak,
        "first_ts": _ts(chunk[0]),
        "last_ts": _ts(chunk[-1]),
        "featured": featured,
        "five_rows": five_rows,
        "has_pity": bool(targets),
        "pity": pity_counter if targets else None,
        "to_pity": max(0, PITY_THRESHOLD - pity_counter) if targets else None,
    }


def _featured_servants(banner, game_data: GameData) -> list[dict[str, Any]]:
    """Pickup servants of a banner with their icon, 5★ first."""
    rows = []
    for svt_id in banner.featured_svt_ids:
        item = game_data.get_servant(svt_id)
        if item is not None:
            rows.append({"svt_id": svt_id, "name": item.display_name or item.name, "rarity": item.rarity, "face": item.face, "class_label": item.class_label})
    rows.sort(key=lambda row: -row["rarity"])
    return rows


def _pickup_five(banner: Any, game_data: GameData) -> list[dict[str, Any]]:
    """The pickup ★5 servants of a banner, i.e. the targets of 确定召唤."""
    rows = []
    for svt_id in (banner.featured_svt_ids if banner else ()):
        item = game_data.get_servant(svt_id)
        if item is not None and item.rarity == 5:
            rows.append({"svt_id": svt_id, "name": item.display_name or item.name, "face": item.face})
    return rows


def _count_pity(
    chunk: list[dict[str, Any]],
    banner: Any,
    target_ids: set[int],
    tz_offset: int,
) -> tuple[int, list[dict[str, Any]], Counter, bool]:
    """Walk one banner's summons in order and apply the in-game 确定召唤 counting rule.

    Every summon counts, the "+1" bonus summon included. Summoning any pickup ★5
    restarts the count. Nothing is carried over from other banners; a banner whose
    lineup changes daily restarts at each 0:00.
    """
    counter = 0
    resets: list[dict[str, Any]] = []
    copies: Counter = Counter()
    day: int | None = None
    daily = is_daily_rotation(banner)
    for record in chunk:
        if daily:
            current = day_index(_ts(record), tz_offset)
            if day is not None and current != day:
                counter = 0
            day = current
        counter += 1
        svt_id = _svt_id(record)
        if svt_id in target_ids and is_five_servant(record):
            resets.append({"at": counter, "svt_id": svt_id, "ts": _ts(record)})
            copies[svt_id] += 1
            counter = 0
    return counter, resets, copies, daily


def pity_progress(
    ordered: list[dict[str, Any]],
    game_data: GameData,
    banner_id: int,
    *,
    tz_offset: int = CN_TZ_OFFSET,
) -> dict[str, Any] | None:
    """确定召唤 progress of ``banner_id`` from the records attributed to that banner.

    Follows the official rule: per-banner counting, reset by any pickup ★5, no
    carry-over. Only locally recorded summons are counted, so the number is a lower
    bound when the history is incomplete.
    """
    banner = game_data.banner_by_id(banner_id)
    if banner is None:
        return None
    daily = is_daily_rotation(banner)
    base: dict[str, Any] = {
        "banner_id": banner.gacha_id,
        "banner_name": banner.display_name,
        "daily": daily,
        "targets": [],
        "pulled": 0,
        "counter": 0,
        "to_pity": PITY_THRESHOLD,
        "percent": 0,
        "resets": [],
        "note": "",
    }
    targets = _pickup_five(banner, game_data)
    if not targets:
        base["note"] = "该卡池没有标注 UP 五星从者，不适用确定召唤"
        return base
    chunk = [record for record in ordered if _banner_id(record) == banner.gacha_id]
    base["inferred"] = any(row.get("banner_inferred") for row in chunk)
    names = {row["svt_id"]: row["name"] for row in targets}
    counter, resets, copies, daily = _count_pity(chunk, banner, set(names), tz_offset)
    base.update(
        {
            "daily": daily,
            "targets": [
                {**row, "obtained": copies[row["svt_id"]] > 0, "copies": copies[row["svt_id"]]}
                for row in targets
            ],
            "pulled": len(chunk),
            "counter": counter,
            "to_pity": max(0, PITY_THRESHOLD - counter),
            "percent": min(100, round(counter / PITY_THRESHOLD * 100)),
            "resets": [{**reset, "name": names.get(reset["svt_id"], "")} for reset in reversed(resets)],
        }
    )
    return base


def cumulative_rate(ordered: list[dict[str, Any]]) -> dict[str, Any]:
    """Cumulative ★5 servant rate over ``ordered`` summons, oldest first.

    ``points`` are the ``(cumulative pulls, rate)`` coordinates a line chart connects: the
    first pull, every ★5 servant, every ``stride``-th pull and the last one. The rate only
    sinks a little between two summons without a ★5, so long histories fit into about
    ``CURVE_POINTS`` coordinates without a visible kink.
    """
    total = len(ordered)
    stride = max(1, -(-total // CURVE_POINTS))
    points: list[tuple[int, float]] = []
    five = 0
    for pull, record in enumerate(ordered, 1):
        if is_five_servant(record):
            five += 1
        elif pull != 1 and pull % stride and pull != total:
            continue
        points.append((pull, five / pull))
    return {"total": total, "five": five, "rate": five / total if total else None, "points": points}


def _rarity_of(svt_id: int, game_data: GameData) -> int:
    item = game_data.get_servant(svt_id)
    return item.rarity if item else 0


def owned_servants(
    ordered: list[dict[str, Any]], game_data: GameData, *, min_rarity: int = 5
) -> list[dict[str, Any]]:
    """Servants obtained through recorded summons with copy counts (NP level estimate)."""
    owned: dict[int, dict[str, Any]] = {}
    for record in ordered:
        if record.get("kind") != KIND_SERVANT or _rarity(record) < min_rarity or not _svt_id(record):
            continue
        entry = owned.setdefault(
            _svt_id(record),
            {
                "svt_id": _svt_id(record),
                "name": record.get("name"),
                "rarity": _rarity(record),
                "class_label": "",
                "face": "",
                "copies": 0,
                "first_ts": _ts(record),
                "last_ts": _ts(record),
            },
        )
        entry["copies"] += 1
        entry["last_ts"] = _ts(record)
        item = game_data.get_servant(_svt_id(record))
        if item is not None:
            entry["name"] = item.display_name or item.name
            entry["class_label"] = item.class_label
            entry["face"] = item.face
    rows = list(owned.values())
    for entry in rows:
        entry["np"] = min(5, entry["copies"])
    rows.sort(key=lambda entry: (-entry["rarity"], -entry["copies"], entry["svt_id"]))
    return rows


def summarize_for_board(name: str, records: list[dict[str, Any]], game_data: GameData) -> dict[str, Any] | None:
    """Compact per-account summary used by the group luck leaderboard."""
    if not records:
        return None
    result = analyze(records, game_data)
    return {
        "name": name,
        "total": result["total"],
        "five": result["five_servants"],
        "avg_five": result["avg_five"],
        "up_five": result["up_five"],
        "up_rate": round(result["up_five"] / result["five_servants"] * 100, 1) if result["five_servants"] and (result["up_five"] + result["off_five"]) else None,
        "luck": result["luck"],
    }


def paginate(items: list[Any], page: int, page_size: int) -> tuple[list[Any], int, int]:
    """Return ``(slice, current_page, total_pages)`` with ``page`` clamped into range."""
    per_page = max(1, int(page_size))
    pages = max(1, (len(items) + per_page - 1) // per_page)
    current = min(max(1, int(page or 1)), pages)
    start = (current - 1) * per_page
    return items[start : start + per_page], current, pages
