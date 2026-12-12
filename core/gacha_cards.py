"""Card contexts and plain-text fallbacks for gacha analysis, records, banners and the board."""

from __future__ import annotations

import time
from bisect import bisect_left
from typing import Any

from .account import summarize_counts
from .analysis import (
    FIVE_SERVANT_RATE,
    PITY_THRESHOLD,
    cumulative_rate,
    luck_grade,
    owned_servants,
    paginate,
)
from .banner_history import banner_history
from .cards import COPYRIGHT_TEXT, fmt_duration, fmt_num, fmt_ts
from .charts import count_ceiling, fmt_tick, line_chart, nice_ceiling
from .fgo_cn import server_label
from .gacha import KIND_EQUIP, KIND_SERVANT
from .gamedata import GameData

RECORD_PAGE_SIZE = 10
BANNER_PAGE_SIZE = 6
BOARD_PAGE_SIZE = 10
TREND_RECENT = 7
"""★5 servants listed next to the rate curve."""
TREND_CHECKPOINTS = 8
"""Points of the rate curve quoted in the plain-text fallback."""
TREND_BIGGEST = 5
"""Earlier banners listed by pulls next to the rate curve."""
STAR_LABELS: dict[int, str] = {5: "★★★★★", 4: "★★★★", 3: "★★★", 2: "★★", 1: "★", 0: "?"}

UP_TEXT: dict[str, str] = {"up": "UP", "off": "歪", "unknown": "-"}


def rarity_stars(rarity: Any) -> str:
    try:
        return STAR_LABELS.get(int(rarity), "?")
    except (TypeError, ValueError):
        return "?"


def pity_block(
    target: dict[str, Any] | None,
    game_pulls: int | None = None,
    history: dict[str, Any] | None = None,
    records_until: int = 0,
) -> dict[str, Any]:
    """View-model of the 确定召唤 panel shared by the analysis and pity cards.

    ``game_pulls`` is the summon count recorded by the game for the same banner; when it
    exceeds the locally recorded pulls the progress is incomplete. ``history`` (from
    :func:`core.banner_history.banner_history`) brings what the game itself counts: the
    summons since the banner's last pickup ★5 and how many of them came out. Those cover
    the whole banner, so they replace the local count unless the records are newer than the
    account data (``records_until`` against its ``captured_at``).
    """
    target = target or {}
    pulled = int(target.get("pulled") or 0)
    counter = int(target.get("counter") or 0)
    targets = [
        {
            "name": row.get("name") or "",
            "face": row.get("face") or "",
            "obtained": bool(row.get("obtained")),
            "copies": int(row.get("copies") or 0),
        }
        for row in target.get("targets") or []
    ]
    banner_id = int(target.get("banner_id") or 0)
    restored = next((row for row in (history or {}).get("banners") or [] if row["gacha_id"] == banner_id), None)
    known = int(game_pulls) if game_pulls is not None else None
    if known is None and restored is not None:
        known = int(restored["summons"])
    streak = restored["streak"] if restored is not None else None
    from_game = streak is not None and int((history or {}).get("captured_at") or 0) >= records_until
    if from_game:
        pulled = max(pulled, known or 0)
        counter = int(streak)
        # one pickup ★5: its counter says how many copies of it came out of the banner
        if len(targets) == 1 and restored["pickup_get"] is not None:
            targets[0].update(obtained=bool(restored["pickup_get"]), copies=int(restored["pickup_get"]))
    last_up = restored["last_up_pull"] if from_game and restored["last_up_pull"] else None
    return {
        "bannerName": target.get("banner_name") or "",
        "bannerId": banner_id,
        "daily": bool(target.get("daily")),
        "inferred": bool(target.get("inferred")),
        "targets": targets,
        "pulled": pulled,
        "counter": counter,
        "toPity": max(0, PITY_THRESHOLD - counter),
        "percent": min(100, round(counter / PITY_THRESHOLD * 100)),
        "resets": [
            {"name": row.get("name") or "", "at": int(row.get("at") or 0)}
            for row in (target.get("resets") or [])[:4]
        ],
        "gamePulls": known,
        # the count is the game's own, not a lower bound rebuilt from the records
        "fromGame": from_game,
        "lastUpPull": int(last_up) if last_up else None,
        # the pickup ★5 came out of the 330th summon of its streak: the game's 确定召唤
        "lastUpGuaranteed": bool(last_up and restored["guaranteed"]),
        "complete": known is None or known <= pulled,
        "note": target.get("note") or "",
        "threshold": PITY_THRESHOLD,
    }


def _pity_lines(block: dict[str, Any], indent: str = "    ") -> list[str]:
    """Plain-text rendering of a :func:`pity_block`."""
    if not block["targets"]:
        return [f"{indent}{block['note'] or '该卡池没有标注 UP 五星从者，不适用确定召唤。'}"]
    lines = [
        f"{indent}本轮已召唤 {block['counter']} / {block['threshold']} 次，距确定召唤还差 {block['toPity']} 抽"
    ]
    states = "、".join(
        f"{row['name']}（{'已获得 ×' + str(row['copies']) if row['obtained'] else '未获得'}）"
        for row in block["targets"]
    )
    lines.append(f"{indent}本卡池累计 {block['pulled']} 抽 · UP 五星：{states}")
    notes = []
    if block["gamePulls"] is not None:
        notes.append(f"游戏内统计 {block['gamePulls']} 抽")
    if block["fromGame"]:
        notes.append("已召唤与已垫为游戏内计数")
    if not block["complete"]:
        notes.append("本地记录不全，进度可能偏小")
    if block["daily"]:
        notes.append("日替卡池每日 0:00 重新计数")
    if notes:
        lines.append(f"{indent}（{' · '.join(notes)}）")
    for reset in block["resets"]:
        lines.append(f"{indent}第 {reset['at']} 抽获得 {reset['name']}，重新计数")
    if block["lastUpPull"]:
        how = "确定召唤" if block["lastUpGuaranteed"] else "游戏内计数"
        lines.append(f"{indent}最后一次获得 UP：第 {block['lastUpPull']} 抽（{how}）")
    return lines


def _tag(up: Any) -> str:
    return UP_TEXT["up" if up is True else "off" if up is False else "unknown"]


def _data_note(result: dict[str, Any]) -> str:
    """What is imperfect about the records, or an empty string."""
    return " · ".join(
        part
        for part, on in (
            (f"{result['unresolved']} 条未能匹配游戏数据", result["unresolved"]),
            (f"{result['untimed']} 条时间为估计值", result["untimed"]),
        )
        if on
    )


def build_analysis_context(
    result: dict[str, Any],
    account: dict[str, Any] | None,
    game_data: GameData,
    *,
    now: int | None = None,
    game_pulls: int | None = None,
    snapshot: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Summary card for :func:`core.analysis.analyze` output.

    With ``snapshot`` the totals cover the whole account: the summons older than the records
    are added from the game's counters, and each banner's 确定召唤 count is the game's own.
    """
    stamp = time.time() if now is None else now
    account = account or {}
    history = banner_history(result.get("records") or [], snapshot, game_data) if snapshot is not None else None
    restored = {row["gacha_id"]: row for row in history["banners"]} if history else {}
    # the account data is older than the records: they know things it cannot
    outdated = bool(history) and int(history["captured_at"]) < result["last_ts"]
    banner_rows = []
    for entry in result["banners"][:12]:
        game = restored.get(entry["banner_id"])
        counted = game is not None and game["streak"] is not None and not outdated
        pity = int(game["streak"]) if counted else entry.get("pity")
        banner_rows.append(
            {
                "name": entry["name"],
                "inferred": bool(entry.get("inferred")),
                "total": entry["total"],
                "gamePulls": int(game["summons"]) if game is not None else None,
                "five": entry["five"],
                "earlierFive": int(game["five"]) if game is not None else 0,
                "upFive": entry["up_five"],
                "offFive": entry["off_five"],
                "fourUp": entry["four_up"],
                "streak": entry["streak"],
                "avg": round(entry["total"] / entry["five"], 1) if entry["five"] else None,
                "period": f"{fmt_ts(entry['first_ts'], '%m-%d')} ~ {fmt_ts(entry['last_ts'], '%m-%d')}",
                "hasPity": bool(entry.get("has_pity")),
                "pity": pity,
                "toPity": max(0, PITY_THRESHOLD - pity) if entry.get("has_pity") and pity is not None else entry.get("to_pity"),
                # the count since the banner's last pickup ★5 as the game keeps it, not a lower bound
                "pityFromGame": bool(entry.get("has_pity")) and counted,
                "lastUpPull": int(game["last_up_pull"]) if counted and game["last_up_pull"] else None,
                "lastUpGuaranteed": bool(counted and game["guaranteed"]),
                "fiveRows": [{"name": row["name"], "gap": row["gap"], "tag": _tag(row["up"])} for row in entry["five_rows"]],
            }
        )

    target = pity_block(result.get("target"), game_pulls, history, result["last_ts"])

    five_history = [
        {
            "name": row["name"],
            # pulls it took on this banner, counted from the banner's previous ★5 servant;
            # the same number as the ★5 chips of that banner below
            "gap": row["gap"],
            "tag": _tag(row["up"]),
            "date": fmt_ts(row["ts"], "%y-%m-%d"),
            "bannerName": row.get("banner_name") or "常驻 / 未标注卡池",
        }
        for row in result["five_history"][:10]
    ]
    latest = result["banners"][0] if result["banners"] else None
    counted = history["banners"][-1] if history and history["banners"] else None
    if latest is not None:
        counted = restored.get(latest["banner_id"])
    if counted is not None and counted["streak"] is not None and not outdated:
        streak, streak_note = f"{counted['streak']}抽", "最近抽取的卡池 · 游戏内计数"
    elif latest is not None or history is None:
        streak, streak_note = f"{latest['streak']}抽" if latest else "0抽", "最近抽取的卡池"
    else:
        # nothing on record and the game keeps no counter for the last banner
        streak, streak_note = "—", "最近抽取的卡池 · 游戏内没有计数"

    earlier = [row for row in restored.values() if row["pulls"] > 0]
    earlier_pulls = sum(row["pulls"] for row in earlier)
    loose = history["unattributed"] if history else 0
    earlier_five = sum(row["five"] for row in earlier) + loose
    total = result["total"] + earlier_pulls
    five = result["five_servants"] + earlier_five
    average = round(total / five, 1) if five else None
    up_five = result["up_five"] + sum(row["up_five"] for row in earlier)
    off_five = result["off_five"] + sum(row["off_five"] for row in earlier)
    unknown_five = result["unknown_five"] + sum(row["unknown_five"] for row in earlier) + loose
    # ★5 craft essences older than the records are only counted from the cards still held
    ce_extra, ce_known = 0, True
    for row in earlier:
        if row["ce_five"] is None:
            ce_known = False
        else:
            ce_extra += row["ce_five"] - row["local_ce"]
    luck = luck_grade(average, total) if history else result["luck"]
    history_note = ""
    if earlier_pulls:
        placed_five = earlier_five - loose
        history_note = (
            f"更早的 {len(earlier)} 个卡池共 {fmt_num(earlier_pulls)} 抽、五星从者 {fmt_num(placed_five)} 个，"
            "来自游戏的卡池计数与从者卡片，已计入以上数字；逐池明细见 fgo卡池统计。"
        )
        if loose:
            history_note += f"另有 {fmt_num(loose)} 张五星从者归不到具体卡池，计入总数，算作最早获得的。"
        if history["stale"]:
            history_note += "账号数据是旧版本同步的，归属可能不全；发送 fgo同步 可补全。"
    stats = [
        {"label": "总抽数", "value": fmt_num(total), **({"sub": f"本地记录 {fmt_num(result['total'])} · 更早 {fmt_num(earlier_pulls)}"} if earlier_pulls else {})},
        {
            "label": "五星从者",
            "value": fmt_num(five),
            "sub": f"礼装 {fmt_num(result['five_equips'])}"
            + (f" · 更早 ≥{fmt_num(ce_extra)}" if earlier_pulls and ce_known and ce_extra else ""),
        },
        {"label": "平均出五星", "value": f"{average}抽" if average is not None else "-", "sub": "期望 100 抽"},
        {"label": "本池已垫", "value": streak, "sub": streak_note},
        {"label": "UP / 歪", "value": f"{up_five} / {off_five}", "sub": f"未知 {unknown_five}"},
    ]
    return {
        "title": "抽卡分析",
        "subtitle": f"统计 {len(result['banners'])} 个卡池 · {luck}",
        "accountName": str(account.get("name") or ""),
        "serverLabel": server_label(account.get("server")),
        "luck": luck,
        "stats": stats,
        "range": (
            f"{fmt_ts(result['first_ts'], '%Y-%m-%d')} ~ {fmt_ts(result['last_ts'], '%Y-%m-%d')}"
            if result["first_ts"]
            else ""
        ),
        "bannerRows": banner_rows,
        "hasCounters": bool((snapshot or {}).get("gacha_counts")),
        "staleHistory": bool(history and history["stale"]),
        "bannerCount": len(result["banners"]),
        "historyNote": history_note,
        "target": target,
        "fiveHistory": five_history,
        "dataNote": _data_note(result),
        "generatedAt": fmt_ts(stamp),
        "copyright": COPYRIGHT_TEXT,
    }


def analysis_text(ctx: dict[str, Any]) -> str:
    lines = [f"抽卡分析 · {ctx['subtitle']}"]
    lines.extend(f"{stat['label']} {stat['value']}" + (f"（{stat['sub']}）" if stat.get("sub") else "") for stat in ctx["stats"])
    if ctx.get("historyNote"):
        lines.append(ctx["historyNote"])
    for row in ctx["bannerRows"]:
        tag = "（推断卡池）" if row["inferred"] else ""
        game = f"（游戏计数 {row['gamePulls']}）" if row["gamePulls"] is not None and row["gamePulls"] > row["total"] else ""
        earlier = f"（更早 {row['earlierFive']}）" if row["earlierFive"] else ""
        counted = row["pity"] if row["pityFromGame"] else row["streak"]
        lines.append(
            f"【{row['name']}】{tag} {row['period']} · {row['total']} 抽{game} · 五星 {row['five']}{earlier}"
            f"（UP {row['upFive']} / 歪 {row['offFive']}）· 已垫 {counted}"
            + ("（游戏内计数）" if row["pityFromGame"] else "")
            + (f" · 最后一次 UP 第 {row['lastUpPull']} 抽" + ("（确定召唤）" if row["lastUpGuaranteed"] else "") if row["lastUpPull"] else "")
        )
        lines.extend(f"    {item['name']}（本池 {item['gap']}抽 {item['tag']}）" for item in row["fiveRows"])
    if ctx["fiveHistory"]:
        lines.append("最近出金（N 抽 = 本卡池内距上个五星的抽数）")
        lines.extend(f"    {row['gap']}抽 {row['name']}（{row['tag']}）{row['date']} · {row['bannerName']}" for row in ctx["fiveHistory"])
    if ctx["target"]["targets"] or ctx["target"]["bannerName"]:
        lines.append(f"确定召唤 · {ctx['target']['bannerName'] or '未指定目标卡池'}")
        lines.extend(_pity_lines(ctx["target"]))
    if ctx["dataNote"]:
        lines.append(ctx["dataNote"])
    return "\n".join(lines)


def _checkpoints(points: list[tuple[int, float]], count: int = TREND_CHECKPOINTS) -> list[str]:
    """Up to ``count`` evenly spaced points of a rate curve, for the plain-text fallback."""
    if not points:
        return []
    pulls = [pull for pull, _ in points]
    rows: list[str] = []
    for index in range(1, count + 1):
        target = round(pulls[-1] * index / count)
        spot = bisect_left(pulls, target)
        pull, value = points[min((p for p in (spot - 1, spot) if 0 <= p < len(pulls)), key=lambda p: abs(pulls[p] - target))]
        row = f"第 {pull} 抽 {value * 100:.3f}%"
        if not rows or rows[-1] != row:
            rows.append(row)
    return rows


def history_lead(
    result: dict[str, Any], snapshot: dict[str, Any] | None, game_data: GameData
) -> dict[str, Any] | None:
    """The account's summons before the local records, one entry per banner, oldest first.

    The game's counters cover every banner the account ever summoned on; the local records
    cover part of it. What is left of each banner's counter is that banner's earlier pulls,
    and :mod:`core.banner_history` restores which ★5 servants came out of them (``five`` per
    banner) and which copies belong to no banner at all (``unplaced``). ``usable`` says
    whether the stretch can be drawn.
    """
    history = banner_history(result["records"], snapshot, game_data)
    if history is None:
        return None
    return {**history, "banners": [row for row in history["banners"] if row["pulls"] > 0]}


def _restored_five(
    copy: dict[str, Any], banner_name: str, fallback_ts: int, game_data: GameData
) -> dict[str, Any]:
    """A ★5 servant that came out before the records, as the trend card lists it."""
    item = game_data.get_servant(int(copy.get("svt_id") or 0))
    return {
        "ts": int(copy.get("ts") or 0) or fallback_ts,
        "name": (item.display_name or item.name) if item is not None else str(copy.get("svt_id")),
        "face": item.face if item is not None else "",
        # at which pull it came out is exactly what the game did not keep
        "pull": None,
        "date": fmt_ts(copy.get("ts"), "%Y-%m-%d") if copy.get("ts") else "时间未记录",
        "tag": _tag(copy.get("up")),
        "banner": banner_name or "卡池未记录",
    }


def build_trend_context(
    result: dict[str, Any],
    account: dict[str, Any] | None,
    game_data: GameData,
    *,
    now: int | None = None,
    snapshot: dict[str, Any] | None = None,
    include_history: bool = True,
) -> dict[str, Any]:
    """Line chart of the cumulative ★5 servant rate over the summons, against the expected 1%.

    With ``snapshot`` (the synced account data) the curve covers the whole account: every
    earlier banner ends at the rate its own summons reached, and the local pulls continue
    from there one by one. ``include_history=False`` draws the local records alone.
    """
    stamp = time.time() if now is None else now
    account = account or {}
    curve = cumulative_rate(result["records"])
    local_total, local_five = curve["total"], curve["five"]
    history = history_lead(result, snapshot, game_data) if include_history else None
    merge = bool(history and history["usable"])
    base_pulls = history["pulls"] if merge else 0
    base_five = history["five"] if merge else 0
    banners = history["banners"] if merge else []
    # Every earlier banner is one point, at the rate its summons really reached. The ★5 copies
    # that belong to no banner are on record too and must not go missing from the figures: they
    # are laid on the very first point, as if they had come first. There the curve only settles
    # from a high start; on the last point of the stretch they read as a late run of luck.
    loose = history["unattributed"] if merge else 0
    lead: list[tuple[int, float]] = []
    pulled = placed = 0
    for banner in banners:
        pulled += banner["pulls"]
        placed += banner["five"]
        lead.append((pulled, (placed + loose) / pulled))
    base_rate = base_five / base_pulls if base_pulls else 0.0
    if merge and local_total:
        points = [(base_pulls, base_rate)] + [
            (base_pulls + pull, (base_five + round(rate * pull)) / (base_pulls + pull))
            for pull, rate in curve["points"]
        ]
    elif merge:
        # nothing on record yet: the restored stretch is the whole curve
        points = [(base_pulls, base_rate)]
    else:
        points = list(curve["points"])
    total, five = base_pulls + local_total, base_five + local_five
    percent = (five / total * 100) if total else 0.0
    expected = FIVE_SERVANT_RATE * 100

    # One early ★5 sends the rate soaring (a ★5 among the first ten pulls is already 10%), so
    # the first tenth of the record must not set the scale or the rest of the line ends up flat.
    # What follows the first tenth does set it, copies laid on the first point included: an old
    # account gets a taller axis and a curve low in the picture, but its start stays in sight.
    settled = [value for pull, value in lead + points if pull > total // 10]
    y_step, y_max = nice_ceiling(max(2 * expected, max(settled, default=0.0) * 100))
    x_step, x_max = count_ceiling(total)
    five_history = list(reversed(result["five_history"]))  # oldest first
    chart = line_chart(
        [(pull, value * 100) for pull, value in points],
        x_max=x_max,
        y_max=y_max,
        x_step=x_step,
        y_step=y_step,
        reference=(expected, f"期望 {fmt_tick(expected)}%"),
        marks=[
            (base_pulls + row["pull"], (base_five + rank) / (base_pulls + row["pull"]) * 100)
            for rank, row in enumerate(five_history, 1)
        ],
        end_label=f"{percent:.3f}%",
        x_title="累计抽数（抽）",
        y_title="五星从者出率（%）",
        lead=[(pull, value * 100) for pull, value in lead],
        split=base_pulls if merge and local_total else None,
    )
    clipped = [pull for pull, value in lead + points if value * 100 > y_max]

    # every ★5 servant of the account, newest first: the recorded ones at their pull, the
    # restored ones with the date their card carries
    fives: list[dict[str, Any]] = []
    for row in result["five_history"]:
        item = game_data.get_servant(row["svt_id"])
        fives.append(
            {
                "ts": row["ts"],
                "name": row["name"],
                "face": item.face if item is not None else "",
                "pull": base_pulls + row["pull"],
                "date": fmt_ts(row["ts"], "%m-%d"),
                "tag": _tag(row["up"]),
                "banner": row.get("banner_name") or "",
            }
        )
    if merge:
        for banner in banners:
            fives.extend(_restored_five(copy, banner["name"], banner["recorded_at"], game_data) for copy in banner["five_rows"])
        fives.extend(_restored_five(copy, "", 0, game_data) for copy in history["unplaced"])
        # what is on record is known to the pull, so it wins a tie against a restored copy
        fives.sort(key=lambda row: (-row["ts"], row["pull"] is None))
    recent = fives[:TREND_RECENT]

    average = f"{total / five:.1f}".rstrip("0").rstrip(".") if five else ""
    offset = percent - expected
    comparison = (
        "与期望持平"
        if abs(offset) < 0.0005
        else f"高出 {offset:.3f} 个百分点"
        if offset > 0
        else f"低于 {-offset:.3f} 个百分点"
    )
    # ★5 craft essences older than the records are only counted from the cards still held
    ce_extra, ce_known = 0, True
    for banner in banners:
        if banner["ce_five"] is None:
            ce_known = False
        else:
            ce_extra += banner["ce_five"] - banner["local_ce"]
    ce_text = f"礼装 {fmt_num(result['five_equips'])}"
    if banners:
        ce_text = f"礼装 ≥{fmt_num(result['five_equips'] + ce_extra)}" if ce_known else f"{ce_text}（本地记录）"
    stats = [
        {"label": "累计五星从者出率", "value": f"{percent:.3f}%", "sub": f"期望 {fmt_tick(expected)}% · {comparison}"},
        {
            "label": "累计抽数",
            "value": f"{fmt_num(total)}抽",
            "sub": f"平均 {average} 抽出 1 个五星从者" if five else "还没有出过五星从者",
        },
        {
            "label": "累计五星从者",
            "value": f"{fmt_num(five)}骑",
            "sub": f"{ce_text} · 期望 {total * FIVE_SERVANT_RATE:.1f} 个",
        },
    ]

    lead_info: dict[str, Any] | None = None
    if merge:
        history_note = (
            f"虚线部分是召唤履历保留期之前的 {len(banners)} 个卡池，每个卡池一个点（空心），按时间先后排列，"
            f"共 {fmt_num(base_pulls)} 抽。抽数来自游戏的卡池计数，五星从者 {fmt_num(placed)} 个来自各卡池的 UP 计数"
            "和从者卡片的获得时间；池内第几抽没有记录，按直线相连。之后的实线来自本地记录，逐抽相连。"
        )
        if loose:
            history_note += (
                f"另有 {fmt_num(loose)} 张五星从者归不到具体卡池，计入总数，算作最早获得的："
                "折线从它们起步，开头一段因此偏高。"
            )
        gaps = sum(banner["counter_gap"] for banner in banners)
        if gaps:
            history_note += f"有 {fmt_num(gaps)} 张 UP 的卡池无法确认（UP 计数多于图鉴里剩余的张数），未计入。"
        if history["stale"]:
            history_note += "账号数据是旧版本同步的，没有各卡池的 UP 计数和卡片时间，归属可能不全；发送 fgo同步 可补全。"
        biggest = sorted(banners, key=lambda banner: -banner["pulls"])[:TREND_BIGGEST]
        lead_info = {
            "banners": len(banners),
            "pulls": base_pulls,
            "five": base_five,
            "unattributed": loose,
            "rate": base_rate * 100,
            "biggest": [
                {
                    "name": banner["name"],
                    "pulls": banner["pulls"],
                    "five": banner["five"],
                    "isBag": banner["category"] == "lucky_bag",
                }
                for banner in biggest
            ],
        }
    elif history is not None:
        if history["five"] is None:
            history_note = "账号数据里的图鉴没有召唤获得的张数，算不出更早卡池的出率；折线只画本地记录。"
        else:
            history_note = "本地记录已经覆盖账号数据里的全部召唤次数，没有更早的卡池可以补。"
    else:
        history_note = ""
    return {
        "title": "五星出率走势",
        "subtitle": "累计出率"
        + ("，含更早的卡池" if merge else "（仅本地记录）" if not include_history else "按本地记录"),
        "accountName": str(account.get("name") or ""),
        "serverLabel": server_label(account.get("server")),
        # graded on the whole account when its history is part of the curve
        "luck": luck_grade(total / five if merge and five else None, total) if merge else result["luck"],
        "stats": stats,
        "range": (
            f"{fmt_ts(result['first_ts'], '%Y-%m-%d')} ~ {fmt_ts(result['last_ts'], '%Y-%m-%d')}"
            if result["first_ts"]
            else ""
        ),
        "chartSvg": chart,
        "staleHistory": bool(history and history["stale"]),
        "expected": f"{fmt_tick(expected)}%",
        "yMax": fmt_tick(y_max),
        # last pull before which some points lie above the axis; 0 when every point is drawn
        "clippedPulls": max(clipped, default=0),
        "lead": lead_info,
        "localPulls": local_total,
        "localFive": local_five,
        "historyNote": history_note,
        "recentFives": recent,
        "checkpoints": _checkpoints(lead + points),
        "dataNote": _data_note(result),
        "generatedAt": fmt_ts(stamp),
        "copyright": COPYRIGHT_TEXT,
    }


def trend_text(ctx: dict[str, Any]) -> str:
    lines = [f"{ctx['title']} · {ctx['subtitle']}"]
    lines.extend(f"{stat['label']} {stat['value']}" + (f"（{stat['sub']}）" if stat.get("sub") else "") for stat in ctx["stats"])
    if ctx.get("lead"):
        lead = ctx["lead"]
        lines.append(
            f"更早的卡池：{lead['banners']} 个，共 {fmt_num(lead['pulls'])} 抽，五星从者 {fmt_num(lead['five'])} 个，"
            f"出率 {lead['rate']:.3f}%（每个卡池一个点，按游戏计数）；之后是本地记录的 {fmt_num(ctx['localPulls'])} 抽"
        )
        if lead["biggest"]:
            lines.append("其中抽数最多的卡池：")
            lines.extend(
                f"    {fmt_num(row['pulls'])} 抽 {row['name']}（五星从者 {row['five']} 个）"
                + ("（福袋 / 有偿）" if row["isBag"] else "")
                for row in lead["biggest"]
            )
    if ctx.get("historyNote"):
        lines.append(ctx["historyNote"])
    if ctx["recentFives"]:
        lines.append("五星从者（按获得先后；本地记录的第 N 抽 = 累计到第几抽时获得）")
        for row in reversed(ctx["recentFives"]):
            if row["pull"] is None:
                lines.append(f"    {row['date']} {row['name']}（{row['tag']}）{row['banner']}")
            else:
                lines.append(f"    第 {row['pull']} 抽 {row['name']}（{row['tag']}）{row['date']}")
    lines.append(f"累计出率折线（期望基准 {ctx['expected']}）")
    lines.extend(f"    {row}" for row in ctx["checkpoints"])
    if ctx["clippedPulls"]:
        lines.append(f"开头到第 {ctx['clippedPulls']} 抽之间有超出纵轴上界 {ctx['yMax']}% 的点，图上未画出")
    if ctx["dataNote"]:
        lines.append(ctx["dataNote"])
    return "\n".join(lines)


def build_pity_context(
    result: dict[str, Any],
    account: dict[str, Any] | None,
    *,
    now: int | None = None,
    game_pulls: int | None = None,
    snapshot: dict[str, Any] | None = None,
    game_data: GameData | None = None,
) -> dict[str, Any]:
    """Focused card for the 确定召唤 progress of the target banner.

    With ``snapshot`` and ``game_data`` the count is the game's own for the whole banner.
    """
    history = None
    if snapshot is not None and game_data is not None:
        history = banner_history(result.get("records") or [], snapshot, game_data)
    block = pity_block(result.get("target"), game_pulls, history, int(result.get("last_ts") or 0))
    block["accountName"] = str((account or {}).get("name") or "")
    return {
        "title": "确定召唤进度",
        "subtitle": block["bannerName"] or "未指定目标卡池",
        "accountName": block["accountName"],
        **block,
        "hint": "329 次内未获得 UP ★5 时，第 330 次必得；获得后重新计数；次数不继承到其他卡池；＋1 额外召唤同样计数。",
        "generatedAt": fmt_ts(time.time() if now is None else now),
        "copyright": COPYRIGHT_TEXT,
    }


def pity_text(ctx: dict[str, Any]) -> str:
    lines = [f"确定召唤进度 · {ctx['subtitle']}"]
    lines.extend(_pity_lines(ctx))
    lines.append(ctx["hint"])
    return "\n".join(lines)


def build_record_context(
    result: dict[str, Any],
    account: dict[str, Any] | None,
    game_data: GameData,
    *,
    page: int = 1,
    page_size: int = RECORD_PAGE_SIZE,
    rarity: int | None = None,
    snapshot: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Paginated pull-by-pull list, newest first.

    With ``snapshot`` the ★5 and ★4 servants obtained before the in-game history join the
    list at the date of their first card, or at their banner's first summon when even that
    date is gone. Such rows carry a ``source``: the game kept no single pull from that time.
    """
    # (when, 0 for a recorded pull and 1 for a restored one, row); a recorded pull wins a tie
    entries: list[tuple[int, int, dict[str, Any]]] = []
    for record in reversed(result["records"]):
        svt_id = int(record.get("svt_id") or 0)
        is_servant = record.get("kind") == KIND_SERVANT
        item = (game_data.get_servant(svt_id) if is_servant else game_data.get_equip(svt_id)) or None
        banner = game_data.banner_by_id(int(record.get("banner_id") or 0))
        up = None
        if banner and banner.featured_svt_ids and is_servant and svt_id:
            up = svt_id in banner.featured_svt_ids
        stamp = int(record.get("ts") or 0)
        entries.append(
            (
                stamp,
                0,
                {
                    "name": record.get("name") or "?",
                    "rarity": int(record.get("rarity") or 0),
                    "stars": rarity_stars(record.get("rarity")),
                    "isServant": is_servant,
                    "typeLabel": "从者" if is_servant else "礼装" if record.get("kind") == KIND_EQUIP else "未知",
                    "face": item.face if item is not None else "",
                    "bannerName": banner.display_name if banner else "常驻 / 未标注",
                    "showBanner": False,
                    "inferred": bool(record.get("banner_inferred")),
                    "time": fmt_ts(stamp),
                    "tag": (UP_TEXT["up" if up is True else "off" if up is False else "unknown"] if is_servant and up is not None else ""),
                    "source": "",
                },
            )
        )
    entries.extend(_restored_entries(result, snapshot, game_data))
    if rarity is not None:
        entries = [entry for entry in entries if entry[2]["rarity"] == rarity]
    entries.sort(key=lambda entry: (-entry[0], entry[1]))
    slice_rows, current, pages = _record_page(entries, page, page_size)
    next_cmd = f"fgo记录 {current + 1}" + (f" {rarity}星" if rarity is not None else "")
    return {
        "title": "抽卡记录" + (f" · {rarity}星" if rarity is not None else ""),
        "accountName": str((account or {}).get("name") or ""),
        "total": len(entries),
        "restored": sum(1 for entry in entries if entry[1]),
        "page": current,
        "pages": pages,
        "rows": [row for _stamp, _kind, row in slice_rows],
        "nextTip": next_cmd if current < pages else "",
        "generatedAt": fmt_ts(time.time()),
        "copyright": COPYRIGHT_TEXT,
    }


def _record_page(
    entries: list[tuple[int, int, dict[str, Any]]], page: int, page_size: int,
) -> tuple[list[tuple[int, int, dict[str, Any]]], int, int]:
    """Allow up to ten pulls, charging extra space for each session heading."""
    limit = max(1, page_size)
    budget = max(2, limit + limit // 2)
    starts = [0]
    used = 0
    previous = None
    for index, (stamp, restored, row) in enumerate(entries):
        group = (stamp, row["bannerName"], row["inferred"])
        heading = bool(restored or group != previous)
        if index - starts[-1] >= limit or used + 1 + heading > budget:
            starts.append(index)
            used, heading = 0, True
        row["showBanner"] = heading
        row["showName"] = not used or previous is None or group[1:] != previous[1:]
        used += 1 + heading
        previous = None if restored else group
    current = min(max(1, page), len(starts))
    end = starts[current] if current < len(starts) else len(entries)
    return entries[starts[current - 1]:end], current, len(starts)


def _restored_entries(
    result: dict[str, Any], snapshot: dict[str, Any] | None, game_data: GameData
) -> list[tuple[int, int, dict[str, Any]]]:
    """Rows of the ★5 and ★4 servants the account obtained before the records, as :func:`build_record_context` lists them."""
    history = banner_history(result["records"], snapshot, game_data)
    if history is None:
        return []
    entries: list[tuple[int, int, dict[str, Any]]] = []

    def add(copy: dict[str, Any], rarity: int, banner_name: str, up: bool | None, when: int, undated: str) -> None:
        svt_id = int(copy.get("svt_id") or 0)
        stamp = int(copy.get("ts") or 0)
        item = game_data.get_servant(svt_id)
        entries.append(
            (
                stamp or when,
                1,
                {
                    "name": (item.display_name or item.name) if item is not None else "?",
                    "rarity": rarity,
                    "stars": rarity_stars(rarity),
                    "isServant": True,
                    "typeLabel": "从者",
                    "face": item.face if item is not None else "",
                    "bannerName": banner_name,
                    "showBanner": True,
                    "inferred": False,
                    "time": fmt_ts(stamp) if stamp else "时间未记录",
                    "tag": UP_TEXT["up" if up is True else "off" if up is False else "unknown"] if up is not None else "",
                    # what dates the row: the servant card's obtain time, or only a count
                    "source": "卡片时间" if stamp else undated,
                },
            )
        )

    for banner in history["banners"]:
        found = game_data.banner_by_id(banner["gacha_id"])
        featured = found.featured_svt_ids if found is not None else ()
        for copy in banner["five_rows"]:
            add(copy, 5, banner["name"], copy.get("up"), banner["recorded_at"], "卡池计数")
        for copy in banner["four_rows"]:
            add(copy, 4, banner["name"], copy["svt_id"] in featured if featured else None, banner["recorded_at"], "卡池计数")
    # copies that belong to no banner the account still counts: only the 图鉴 knows them
    for copy in history["unplaced"]:
        add(copy, 5, "卡池未记录", None, 0, "图鉴计数")
    return entries


def record_text(ctx: dict[str, Any]) -> str:
    lines = [f"{ctx['title']}：共 {ctx['total']} 条（第 {ctx['page']}/{ctx['pages']} 页）"]
    lines.extend(
        f"  {row['time']} {row['stars']} {row['name']} [{row['tag']}] {row['bannerName']}"
        + (f"（{row['source']}）" if row.get("source") else "")
        for row in ctx["rows"]
    )
    if ctx.get("restored"):
        lines.append(f"其中 {ctx['restored']} 条是召唤履历保留期之前获得的四星以上从者，游戏只留下了它们的获得时间。")
    if ctx["nextTip"]:
        lines.append(f"下一页：{ctx['nextTip']}")
    return "\n".join(lines)


def summon_statistics(snapshot: dict[str, Any] | None, game_data: GameData) -> dict[str, Any] | None:
    """What the game itself keeps about an account's summons, read from the login response.

    ``userGacha`` holds the pull counter of every banner the account ever summoned on.
    ``userSvtCollection`` holds, for every servant ever obtained, the copies that came out of
    summons (``get_num``) and the copies ever obtained, exchanged or gifted ones included
    (``total_get``). A servant card carries the obtain time of its first copy, the only copy
    the game dates; the 图鉴 row's own timestamps are not obtain dates.
    """
    if not snapshot or not snapshot.get("collection"):
        return None
    counts = summarize_counts(snapshot)
    by_summon = bool(snapshot.get("has_summon_counts", True))
    held: dict[int, dict[str, int]] = {}
    for entry in snapshot.get("servants") or []:
        svt_id = int(entry.get("svt_id") or 0)
        slot = held.setdefault(svt_id, {"copies": 0, "np": 0, "first": 0})
        slot["copies"] += 1
        slot["np"] += int(entry.get("np") or 0)
        stamp = int(entry.get("created_at") or 0)
        if stamp and (not slot["first"] or stamp < slot["first"]):
            slot["first"] = stamp
    rows: list[dict[str, Any]] = []
    for entry in snapshot["collection"]:
        svt_id = int(entry.get("svt_id") or 0)
        item = game_data.get_servant(svt_id)
        if item is None:
            continue
        copies = held.get(svt_id, {"copies": 0, "np": 0, "first": 0})
        rows.append(
            {
                "svt_id": svt_id,
                "name": item.display_name or item.name,
                "rarity": item.rarity,
                "class_label": item.class_label,
                "face": item.face,
                "copies": copies["copies"],
                "np": copies["np"] if copies["copies"] else 0,
                "total_get": int(entry.get("total_get") or 0),
                "summoned": int(entry.get("get_num") or 0) if by_summon else None,
                "first_ts": copies["first"],
            }
        )
    rows.sort(key=lambda row: (-row["rarity"], -row["total_get"], -row["copies"], row["svt_id"]))
    by_rarity: dict[int, dict[str, int]] = {}
    for rarity in (5, 4):
        subset = [row for row in rows if row["rarity"] == rarity]
        by_rarity[rarity] = {
            "kinds": sum(1 for row in subset if row["copies"]),
            "copies": sum(row["copies"] for row in subset),
            "total": sum(row["total_get"] for row in subset),
            "summoned": sum(row["summoned"] or 0 for row in subset),
        }
    return {
        "rows": rows,
        "by_rarity": by_rarity,
        "total_pulls": counts["gacha_pulls"],
        "banners": counts["gacha_banners"],
        "friend_pulls": counts["friend_point_pulls"],
        "lucky_bags": counts["lucky_bags"],
        "skipped_servants": int(snapshot.get("collection_skipped") or 0),
        # a response without ``totalGetNum`` would leave every total at zero
        "has_total": any(row["total_get"] for row in rows),
        "by_summon": by_summon,
    }


def build_five_context(
    result: dict[str, Any],
    account: dict[str, Any] | None,
    game_data: GameData,
    *,
    page: int = 1,
    snapshot: dict[str, Any] | None = None,
    min_rarity: int = 5,
    page_size: int = 10,
) -> dict[str, Any]:
    """★5 (or ★4+) servants with the copies held and ever obtained.

    Prefers the game's own 图鉴 numbers from the login response; falls back to the local
    summon records for account data saved before the collection was read.
    """
    account_name = str((account or {}).get("name") or "")
    stats = summon_statistics(snapshot, game_data)
    page_tip = f"fgo五星 {{page}}{' 4星' if min_rarity == 4 else ''}"
    if stats is not None:
        listed = [row for row in stats["rows"] if row["rarity"] >= min_rarity and (row["copies"] or row["total_get"])]
        slice_rows, current, pages = paginate(listed, page, page_size)
        five, four = stats["by_rarity"][5], stats["by_rarity"][4]
        tiles = [
            {
                "label": "历年召唤",
                "value": fmt_num(stats["total_pulls"]),
                "sub": f"{stats['banners']} 个卡池 · 不含友情点",
                "tone": "gold",
            },
            {
                "label": "五星从者",
                "value": fmt_num(five["copies"]),
                "sub": f"持有 {five['kinds']} 位" + (f" · 累计获得 {fmt_num(five['total'])} 张" if stats["has_total"] else ""),
                "tone": "plain",
            },
            {
                "label": "四星从者",
                "value": fmt_num(four["copies"]),
                "sub": f"持有 {four['kinds']} 位" + (f" · 累计获得 {fmt_num(four['total'])} 张" if stats["has_total"] else ""),
                "tone": "plain",
            },
        ]
        if stats["lucky_bags"]:
            tiles.append({"label": "福袋 / 有偿", "value": f"{stats['lucky_bags']} 次", "sub": "按卡池计", "tone": "plain"})
        # a servant whose cards are all gone: the records still date its first copy
        record_first: dict[int, int] = {}
        for record in result.get("records") or []:
            if record.get("kind") != KIND_SERVANT:
                continue
            svt_id = int(record.get("svt_id") or 0)
            stamp = int(record.get("ts") or 0)
            if svt_id and stamp and (svt_id not in record_first or stamp < record_first[svt_id]):
                record_first[svt_id] = stamp
        rows = []
        for row in slice_rows:
            first = row["first_ts"] or record_first.get(row["svt_id"], 0)
            rows.append(
                {
                    "name": row["name"],
                    "face": row["face"],
                    "rarity": row["rarity"],
                    "classLabel": row["class_label"],
                    "np": row["np"],
                    "copies": row["copies"],
                    "totalGet": row["total_get"] if stats["has_total"] else None,
                    "summoned": row["summoned"],
                    "firstAt": fmt_ts(first, "%Y-%m-%d") if first else "",
                    "gone": not row["copies"],
                }
            )
        return {
            "title": "五星从者" if min_rarity >= 5 else "四星以上从者",
            "subtitle": f"按游戏图鉴统计 · 共 {len(listed)} 位",
            "accountName": account_name,
            "tiles": tiles,
            "total": len(listed),
            "page": current,
            "pages": pages,
            "rows": rows,
            "nextTip": page_tip.format(page=current + 1) if current < pages else "",
            "hint": "持有与累计获得来自游戏的从者图鉴；累计获得 = 召唤获得 + 兑换、活动赠送等非召唤途径，日期是该从者首张的获得时间。",
            "copyright": COPYRIGHT_TEXT,
        }

    owned = owned_servants(result["records"], game_data, min_rarity=min_rarity)
    slice_rows, current, pages = paginate(owned, page, page_size)
    rows = [
        {
            "name": row["name"],
            "face": row["face"],
            "rarity": row["rarity"],
            "classLabel": row["class_label"],
            "np": row["np"],
            "copies": row["copies"],
            "totalGet": None,
            "firstAt": fmt_ts(row["first_ts"], "%Y-%m-%d"),
            "gone": False,
        }
        for row in slice_rows
    ]
    return {
        "title": "五星从者" if min_rarity >= 5 else "四星以上从者",
        "subtitle": f"按本地抽卡记录统计 · 共 {len(owned)} 位",
        "accountName": account_name,
        "tiles": [],
        "total": len(owned),
        "page": current,
        "pages": pages,
        "rows": rows,
        "nextTip": page_tip.format(page=current + 1) if current < pages else "",
        "hint": "账号数据里没有从者图鉴，宝具等级按抽卡记录中的重复获得次数估算；发送 `fgo同步` 可改用游戏记录。",
        "copyright": COPYRIGHT_TEXT,
    }


def five_text(ctx: dict[str, Any]) -> str:
    lines = [f"{ctx['title']}：{ctx['subtitle']}（第 {ctx['page']}/{ctx['pages']} 页）"]
    for tile in ctx.get("tiles") or []:
        lines.append(f"  {tile['label']} {tile['value']}（{tile['sub']}）")
    lines.extend(
        "  "
        + "★" * int(row["rarity"])
        + f" {row['name']} 宝具{row['np']}（持有 {row['copies']} 张）"
        + (f" 累计获得 {row['totalGet']} 张" if row.get("totalGet") is not None else "")
        + (
            f"（召唤获得 {row['summoned']} 张）"
            if row.get("summoned") is not None and row.get("totalGet") is not None and row["summoned"] != row["totalGet"]
            else f" 召唤获得 {row['summoned']} 张"
            if row.get("summoned") is not None and row.get("totalGet") is None
            else ""
        )
        + (" 已不在从者箱" if row.get("gone") else "")
        + (f" {row['firstAt']}" if row.get("firstAt") else "")
        for row in ctx["rows"]
    )
    return "\n".join(lines)


def build_board_context(
    entries: list[dict[str, Any]], *, scope_label: str, page: int = 1
) -> dict[str, Any]:
    """Group luck leaderboard from locally stored records."""
    ranked = sorted(
        entries,
        key=lambda row: (row["luck"] == "样本不足" or row["avg_five"] is None, row["avg_five"] or 0),
    )
    rows = []
    visible, current, pages = paginate(ranked, page, BOARD_PAGE_SIZE)
    for rank, entry in enumerate(visible, (current - 1) * BOARD_PAGE_SIZE + 1):
        rows.append(
            {
                "rank": rank,
                "name": entry["name"],
                "total": entry["total"],
                "five": entry["five"],
                "avg": entry["avg_five"],
                "upRate": entry["up_rate"],
                "luck": entry["luck"],
            }
        )
    return {
        "title": "欧非榜",
        "page": current,
        "pages": pages,
        "nextTip": f"fgo欧非榜 {current + 1}" if current < pages else "",
        "subtitle": f"{scope_label} · 按平均出五星排序",
        "rows": rows,
        "generatedAt": fmt_ts(time.time()),
        "copyright": COPYRIGHT_TEXT,
    }


def board_text(ctx: dict[str, Any]) -> str:
    lines = [f"{ctx['title']} · {ctx['subtitle']}"]
    for row in ctx["rows"]:
        avg = f"{row['avg']}抽" if row["avg"] is not None else "-"
        up = f"UP率 {row['upRate']}%" if row["upRate"] is not None else ""
        lines.append(f"  #{row['rank']} {row['name']}：{row['total']} 抽 · 五星 {row['five']} · 平均 {avg} · {row['luck']} {up}")
    if ctx["nextTip"]:
        lines.append(f"下一页 {ctx['nextTip']}")
    return "\n".join(lines)


def build_banners_context(
    game_data: GameData, *, upcoming: bool = False, now: int | None = None,
    limit: int = BANNER_PAGE_SIZE, page: int = 1,
) -> dict[str, Any]:
    """Current (or upcoming) limited banners with countdowns and pickup servants."""
    stamp = time.time() if now is None else now
    if upcoming:
        pool = [b for b in game_data.banners if b.gacha_type == "stone" and b.featured_svt_ids and b.opened_at > stamp]
        pool.sort(key=lambda b: (b.opened_at, b.gacha_id))
        title, subtitle = "卡池预告", f"即将开放 {len(pool)} 个"
    else:
        pool = [b for b in game_data.banners if b.gacha_type == "stone" and b.featured_svt_ids and b.is_open_at(stamp)]
        pool.sort(key=lambda b: b.closed_at)
        title, subtitle = "当前卡池", f"{region_of(game_data)}进行中 {len(pool)} 个，按结束时间排序"
    rows = []
    visible, current, pages = paginate(pool, page, limit)
    for banner in visible:
        featured = []
        for svt_id in banner.featured_svt_ids:
            item = game_data.get_servant(svt_id)
            if item is not None and item.rarity >= 4:
                featured.append({"name": item.display_name or item.name, "face": item.face, "rarity": item.rarity})
        featured.sort(key=lambda row: -row["rarity"])
        rows.append(
            {
                "gachaId": banner.gacha_id,
                "name": banner.display_name,
                "featured": featured[:3],
                "endsIn": fmt_duration(banner.closed_at - stamp),
                "startsIn": fmt_duration(banner.opened_at - stamp),
                "endsAt": fmt_ts(banner.closed_at),
                "startsAt": fmt_ts(banner.opened_at),
            }
        )
    return {
        "title": title,
        "subtitle": subtitle,
        "upcoming": bool(upcoming),
        "page": current,
        "pages": pages,
        "nextTip": f"fgo{'卡池预告' if upcoming else '卡池'} {current + 1}" if current < pages else "",
        "rows": rows,
        "total": len(pool),
        "dataVersion": fmt_ts(game_data.updated_at),
        "generatedAt": fmt_ts(stamp),
        "copyright": COPYRIGHT_TEXT,
    }


def banners_text(ctx: dict[str, Any]) -> str:
    lines = [f"{ctx['title']}（共 {ctx['total']} 个，第 {ctx['page']}/{ctx['pages']} 页）"]
    for row in ctx["rows"]:
        names = " / ".join(entry["name"] for entry in row["featured"])
        timing = f"开启于 {row['startsAt']}" if ctx["title"] == "卡池预告" else f"{row['endsIn']}后结束"
        lines.append(f"  {row['name'][:48]}（{names}）· {timing}")
    if ctx["nextTip"]:
        lines.append(f"下一页 {ctx['nextTip']}")
    return "\n".join(lines)


def region_of(game_data: GameData) -> str:
    """Display name of the server behind ``game_data``; only 国服 data is shipped."""
    return "国服" if (game_data.region or "").upper() == "CN" else str(game_data.region or "国服")
