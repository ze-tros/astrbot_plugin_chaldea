"""Card contexts and plain-text fallbacks for gacha analysis, records, banners and the board."""

from __future__ import annotations

import time
from bisect import bisect_left
from collections import Counter
from typing import Any

from .account import banner_category, collection_totals, is_friend_gacha, summarize_counts
from .analysis import (
    FIVE_SERVANT_RATE,
    PITY_THRESHOLD,
    cumulative_rate,
    is_five_servant,
    luck_grade,
    owned_servants,
    paginate,
)
from .cards import COPYRIGHT_TEXT, fmt_duration, fmt_num, fmt_ts
from .charts import count_ceiling, fmt_tick, line_chart, nice_ceiling
from .fgo_cn import server_label
from .gacha import KIND_SERVANT
from .gamedata import GameData

RECORD_PAGE_SIZE = 20
BANNER_PAGE_SIZE = 8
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


def pity_block(target: dict[str, Any] | None, game_pulls: int | None = None) -> dict[str, Any]:
    """View-model of the 确定召唤 panel shared by the analysis and pity cards.

    ``game_pulls`` is the summon count recorded by the game for the same banner (from a
    snapshot); when it exceeds the locally recorded pulls the progress is incomplete.
    """
    target = target or {}
    pulled = int(target.get("pulled") or 0)
    counter = int(target.get("counter") or 0)
    known = int(game_pulls) if game_pulls is not None else None
    return {
        "bannerName": target.get("banner_name") or "",
        "bannerId": int(target.get("banner_id") or 0),
        "daily": bool(target.get("daily")),
        "targets": [
            {
                "name": row.get("name") or "",
                "face": row.get("face") or "",
                "obtained": bool(row.get("obtained")),
                "copies": int(row.get("copies") or 0),
            }
            for row in target.get("targets") or []
        ],
        "pulled": pulled,
        "counter": counter,
        "toPity": int(target.get("to_pity") or 0),
        "percent": int(target.get("percent") or 0),
        "resets": [
            {"name": row.get("name") or "", "at": int(row.get("at") or 0)}
            for row in (target.get("resets") or [])[:4]
        ],
        "gamePulls": known,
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
    if not block["complete"]:
        notes.append("本地记录不全，进度可能偏小")
    if block["daily"]:
        notes.append("日替卡池每日 0:00 重新计数")
    if notes:
        lines.append(f"{indent}（{' · '.join(notes)}）")
    for reset in block["resets"]:
        lines.append(f"{indent}第 {reset['at']} 抽获得 {reset['name']}，重新计数")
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
) -> dict[str, Any]:
    """Summary card for :func:`core.analysis.analyze` output."""
    stamp = time.time() if now is None else now
    account = account or {}
    banner_rows = []
    for entry in result["banners"][:12]:
        banner_rows.append(
            {
                "name": entry["name"],
                "inferred": bool(entry.get("inferred")),
                "total": entry["total"],
                "five": entry["five"],
                "upFive": entry["up_five"],
                "offFive": entry["off_five"],
                "fourUp": entry["four_up"],
                "streak": entry["streak"],
                "avg": round(entry["total"] / entry["five"], 1) if entry["five"] else None,
                "period": f"{fmt_ts(entry['first_ts'], '%m-%d')} ~ {fmt_ts(entry['last_ts'], '%m-%d')}",
                "hasPity": bool(entry.get("has_pity")),
                        "pity": entry.get("pity"),
                        "toPity": entry.get("to_pity"),
                        "fiveRows": [{"name": row["name"], "gap": row["gap"], "tag": _tag(row["up"])} for row in entry["five_rows"]],
                    }
                )

    target = pity_block(result.get("target"), game_pulls)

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
    return {
        "title": "抽卡分析",
        "subtitle": f"统计 {len(result['banners'])} 个卡池 · {result['luck']}",
        "accountName": str(account.get("name") or ""),
        "serverLabel": server_label(account.get("server")),
        "luck": result["luck"],
        "stats": [
            {"label": "总抽数", "value": fmt_num(result["total"])},
            {"label": "五星从者", "value": fmt_num(result["five_servants"]), "sub": f"礼装 {result['five_equips']}"},
            {"label": "平均出五星", "value": f"{result['avg_five']}抽" if result["avg_five"] is not None else "-", "sub": "期望 100 抽"},
            {
                "label": "本池已垫",
                "value": f"{latest['streak']}抽" if latest else "0抽",
                "sub": "最近抽取的卡池",
            },
            {"label": "UP / 歪", "value": f"{result['up_five']} / {result['off_five']}", "sub": f"未知 {result['unknown_five']}"},
        ],
        "range": (
            f"{fmt_ts(result['first_ts'], '%Y-%m-%d')} ~ {fmt_ts(result['last_ts'], '%Y-%m-%d')}"
            if result["first_ts"]
            else ""
        ),
        "bannerRows": banner_rows,
        "bannerCount": len(result["banners"]),
        "target": target,
        "fiveHistory": five_history,
        "dataNote": _data_note(result),
        "generatedAt": fmt_ts(stamp),
        "copyright": COPYRIGHT_TEXT,
    }


def analysis_text(ctx: dict[str, Any]) -> str:
    lines = [f"抽卡分析 · {ctx['subtitle']}"]
    lines.extend(f"{stat['label']} {stat['value']}" + (f"（{stat['sub']}）" if stat.get("sub") else "") for stat in ctx["stats"])
    for row in ctx["bannerRows"]:
        tag = "（推断卡池）" if row["inferred"] else ""
        lines.append(
            f"【{row['name']}】{tag} {row['period']} · {row['total']} 抽 · 五星 {row['five']}（UP {row['upFive']} / 歪 {row['offFive']}）· 已垫 {row['streak']}"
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
    """The account's earlier banners, one entry each, oldest first.

    The game's counters cover every banner the account ever summoned on; the local records
    cover part of it. What is left of each banner's counter is that banner's earlier pulls.
    How many ★5 servants came out of them is not recorded anywhere, only their total is
    (the 图鉴 total minus the ★5 servants on record), so per-banner rates can only be
    estimated from it. ``usable`` says whether the stretch can be drawn at all.
    """
    if not snapshot or not snapshot.get("collection"):
        return None
    counts = summarize_counts(snapshot)
    if not counts["gacha_pulls"]:
        return None
    _held, _kinds, obtained = collection_totals(snapshot, game_data, 5)
    local_five = sum(1 for record in result["records"] if is_five_servant(record))
    on_record: dict[int, int] = Counter(int(record.get("banner_id") or 0) for record in result["records"])
    banners: list[dict[str, Any]] = []
    for entry in snapshot.get("gacha_counts") or []:
        gacha_id = int(entry.get("gacha_id") or 0)
        if is_friend_gacha(entry):
            continue
        pulls = int(entry.get("num") or 0) - on_record.get(gacha_id, 0)
        if pulls <= 0:
            continue
        banner = game_data.banner_by_id(gacha_id)
        banners.append(
            {
                "gacha_id": gacha_id,
                "name": banner.name if banner is not None else f"卡池 {gacha_id}",
                "category": entry.get("category") or banner_category(banner, gacha_id),
                "pulls": pulls,
                "recorded_at": int(entry.get("created_at") or 0),
            }
        )
    banners.sort(key=lambda row: (row["recorded_at"], row["gacha_id"]))
    pulls = sum(row["pulls"] for row in banners)
    five = None if obtained is None else max(0, obtained - local_five)
    return {
        "banners": banners,
        "pulls": pulls,
        "five": five,
        "usable": pulls > 0 and five is not None,
        "account_pulls": counts["gacha_pulls"],
        "account_five": obtained,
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
    earlier banner opens it as one estimated point, and the local pulls continue from there
    one by one. ``include_history=False`` draws the local records alone.
    """
    stamp = time.time() if now is None else now
    account = account or {}
    curve = cumulative_rate(result["records"])
    local_total, local_five = curve["total"], curve["five"]
    history = history_lead(result, snapshot, game_data) if include_history else None
    merge = bool(history and history["usable"])
    base_pulls = history["pulls"] if merge else 0
    base_five = history["five"] if merge else 0
    base_rate = base_five / base_pulls if merge else 0.0
    # every earlier banner is one point, at the rate estimated for the whole stretch
    lead: list[tuple[int, float]] = []
    pulled = 0
    for banner in history["banners"] if merge else []:
        pulled += banner["pulls"]
        lead.append((pulled, base_rate))
    if merge:
        points = [(base_pulls, base_rate)] + [
            (base_pulls + pull, (base_five + round(rate * pull)) / (base_pulls + pull))
            for pull, rate in curve["points"]
        ]
    else:
        points = list(curve["points"])
    total, five = base_pulls + local_total, base_five + local_five
    percent = (five / total * 100) if total else 0.0
    expected = FIVE_SERVANT_RATE * 100

    # One early ★5 sends the rate soaring (a ★5 among the first ten pulls is already 10%), so
    # the first tenth of the record must not set the scale or the rest of the line ends up flat.
    settled = [value for pull, value in points if pull > total // 10]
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
        split=base_pulls if merge else None,
    )
    clipped = [pull for pull, value in points if value * 100 > y_max]

    recent = []
    for row in result["five_history"][:TREND_RECENT]:
        item = game_data.get_servant(row["svt_id"])
        recent.append(
            {
                "name": row["name"],
                "face": item.face if item is not None else "",
                "pull": base_pulls + row["pull"],
                "date": fmt_ts(row["ts"], "%m-%d"),
                "tag": _tag(row["up"]),
            }
        )

    average = f"{total / five:.1f}".rstrip("0").rstrip(".") if five else ""
    offset = percent - expected
    comparison = (
        "与期望持平"
        if abs(offset) < 0.0005
        else f"高出 {offset:.3f} 个百分点"
        if offset > 0
        else f"低于 {-offset:.3f} 个百分点"
    )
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
            "sub": f"礼装 {fmt_num(result['five_equips'])} · 期望 {total * FIVE_SERVANT_RATE:.1f} 个",
        },
    ]

    lead_info: dict[str, Any] | None = None
    if merge:
        banners = history["banners"]
        history_note = (
            f"虚线部分是更早的 {len(banners)} 个卡池，每个卡池一个点（空心），按时间先后排列，"
            f"横坐标是游戏计数里各卡池的抽数，共 {fmt_num(base_pulls)} 抽。这些卡池各出了几个五星游戏没有记录，"
            f"只有总数 {fmt_num(base_five)} 个，出率按这个总平均摊到各卡池，是估算；之后的实线来自本地记录。"
            "图鉴的累计获得含福袋、兑换等非召唤途径，估算可能略偏高。"
        )
        biggest = sorted(banners, key=lambda banner: -banner["pulls"])[:TREND_BIGGEST]
        lead_info = {
            "banners": len(banners),
            "pulls": base_pulls,
            "five": base_five,
            "rate": base_rate * 100,
            "biggest": [
                {
                    "name": banner["name"],
                    "pulls": banner["pulls"],
                    "isBag": banner["category"] == "lucky_bag",
                }
                for banner in biggest
            ],
        }
    elif history is not None:
        if history["five"] is None:
            history_note = "账号数据里的图鉴没有累计获得数，算不出更早卡池的出率；折线只画本地记录。"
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
            f"出率按总平均估算为 {lead['rate']:.3f}%（每个卡池一个点）；之后是本地记录的 {fmt_num(ctx['localPulls'])} 抽"
        )
        if lead["biggest"]:
            lines.append("其中抽数最多的卡池（出率为估算）：")
            lines.extend(
                f"    {fmt_num(row['pulls'])} 抽 {row['name']}" + ("（福袋 / 有偿）" if row["isBag"] else "")
                for row in lead["biggest"]
            )
    if ctx.get("historyNote"):
        lines.append(ctx["historyNote"])
    if ctx["recentFives"]:
        lines.append("五星从者（按获得先后，第 N 抽 = 累计到第几抽时获得）")
        lines.extend(f"    第 {row['pull']} 抽 {row['name']}（{row['tag']}）{row['date']}" for row in reversed(ctx["recentFives"]))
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
) -> dict[str, Any]:
    """Focused card for the 确定召唤 progress of the target banner."""
    block = pity_block(result.get("target"), game_pulls)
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
) -> dict[str, Any]:
    """Paginated pull-by-pull list, newest first."""
    records = list(reversed(result["records"]))
    if rarity is not None:
        records = [record for record in records if int(record.get("rarity") or 0) == rarity]
    slice_rows, current, pages = paginate(records, page, page_size)
    rows = []
    previous_ts: int | None = None
    for record in slice_rows:
        svt_id = int(record.get("svt_id") or 0)
        is_servant = record.get("kind") == KIND_SERVANT
        item = (game_data.get_servant(svt_id) if is_servant else game_data.get_equip(svt_id)) or None
        banner = game_data.banner_by_id(int(record.get("banner_id") or 0))
        up = None
        if banner and banner.featured_svt_ids and is_servant and svt_id:
            up = svt_id in banner.featured_svt_ids
        stamp = int(record.get("ts") or 0)
        rows.append(
            {
                "name": record.get("name") or "?",
                "rarity": int(record.get("rarity") or 0),
                "stars": rarity_stars(record.get("rarity")),
                "isServant": is_servant,
                "face": item.face if item is not None else "",
                "bannerName": banner.name if banner else "常驻 / 未标注",
                "showBanner": stamp != previous_ts,
                "inferred": bool(record.get("banner_inferred")),
                "time": fmt_ts(stamp),
                "tag": (UP_TEXT["up" if up is True else "off" if up is False else "unknown"] if is_servant and up is not None else ""),
            }
        )
        previous_ts = stamp
    next_cmd = f"fgo记录 {current + 1}" + (f" {rarity}星" if rarity is not None else "")
    return {
        "title": "抽卡记录" + (f" · {rarity}星" if rarity is not None else ""),
        "accountName": str((account or {}).get("name") or ""),
        "total": len(records),
        "page": current,
        "pages": pages,
        "rows": rows,
        "nextTip": next_cmd if current < pages else "",
        "generatedAt": fmt_ts(time.time()),
        "copyright": COPYRIGHT_TEXT,
    }


def record_text(ctx: dict[str, Any]) -> str:
    lines = [f"{ctx['title']}：共 {ctx['total']} 条（第 {ctx['page']}/{ctx['pages']} 页）"]
    lines.extend(f"  {row['time']} {row['stars']} {row['name']} [{row['tag']}] {row['bannerName']}" for row in ctx["rows"])
    if ctx["nextTip"]:
        lines.append(f"下一页：{ctx['nextTip']}")
    return "\n".join(lines)


def summon_statistics(snapshot: dict[str, Any] | None, game_data: GameData) -> dict[str, Any] | None:
    """What the game itself keeps about an account's summons, read from the login response.

    ``userGacha`` holds the pull counter of every banner the account ever summoned on and
    ``userSvtCollection`` the number of copies of every servant ever obtained, servants that
    were sold or used as material included.
    """
    if not snapshot or not snapshot.get("collection"):
        return None
    counts = summarize_counts(snapshot)
    held: dict[int, dict[str, int]] = {}
    for entry in snapshot.get("servants") or []:
        slot = held.setdefault(int(entry.get("svt_id") or 0), {"copies": 0, "np": 0})
        slot["copies"] += 1
        slot["np"] += int(entry.get("np") or 0)
    rows: list[dict[str, Any]] = []
    for entry in snapshot["collection"]:
        svt_id = int(entry.get("svt_id") or 0)
        item = game_data.get_servant(svt_id)
        if item is None:
            continue
        copies = held.get(svt_id, {"copies": 0, "np": 0})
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
                "first_ts": int(entry.get("first_at") or 0),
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
    }


def build_five_context(
    result: dict[str, Any],
    account: dict[str, Any] | None,
    game_data: GameData,
    *,
    page: int = 1,
    snapshot: dict[str, Any] | None = None,
    min_rarity: int = 5,
    page_size: int = 24,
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
        rows = [
            {
                "name": row["name"],
                "face": row["face"],
                "rarity": row["rarity"],
                "classLabel": row["class_label"],
                "np": row["np"],
                "copies": row["copies"],
                "totalGet": row["total_get"] if stats["has_total"] else None,
                "firstAt": "",
                "gone": not row["copies"],
            }
            for row in slice_rows
        ]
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
            "hint": "持有与累计获得来自游戏的从者图鉴；累计获得含福袋、兑换、活动赠送等非召唤途径。",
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
        + (" 已不在从者箱" if row.get("gone") else "")
        + (f" {row['firstAt']}" if row.get("firstAt") else "")
        for row in ctx["rows"]
    )
    return "\n".join(lines)


def build_board_context(entries: list[dict[str, Any]], *, scope_label: str) -> dict[str, Any]:
    """Group luck leaderboard from locally stored records."""
    ranked = sorted(
        entries,
        key=lambda row: (row["luck"] == "样本不足" or row["avg_five"] is None, row["avg_five"] or 0),
    )
    rows = []
    for rank, entry in enumerate(ranked, 1):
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
    return "\n".join(lines)


def build_banners_context(game_data: GameData, *, upcoming: bool = False, now: int | None = None, limit: int = BANNER_PAGE_SIZE) -> dict[str, Any]:
    """Current (or upcoming) limited banners with countdowns and pickup servants."""
    stamp = time.time() if now is None else now
    if upcoming:
        pool = [b for b in game_data.banners if b.gacha_type == "stone" and b.featured_svt_ids and b.opened_at > stamp]
        pool.sort(key=lambda b: (b.opened_at, b.gacha_id))
        title, subtitle = "卡池预告", f"即将开放 {len(pool)} 个，显示前 {min(limit, len(pool))} 个"
    else:
        pool = [b for b in game_data.banners if b.gacha_type == "stone" and b.featured_svt_ids and b.is_open_at(stamp)]
        pool.sort(key=lambda b: b.closed_at)
        title, subtitle = "当前卡池", f"{region_of(game_data)}进行中 {len(pool)} 个，按结束时间显示前 {min(limit, len(pool))} 个"
    rows = []
    for banner in pool[:limit]:
        featured = []
        for svt_id in banner.featured_svt_ids:
            item = game_data.get_servant(svt_id)
            if item is not None and item.rarity >= 4:
                featured.append({"name": item.display_name or item.name, "face": item.face, "rarity": item.rarity})
        featured.sort(key=lambda row: -row["rarity"])
        rows.append(
            {
                "gachaId": banner.gacha_id,
                "name": banner.name,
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
        "rows": rows,
        "total": len(pool),
        "dataVersion": fmt_ts(game_data.updated_at),
        "generatedAt": fmt_ts(stamp),
        "copyright": COPYRIGHT_TEXT,
    }


def banners_text(ctx: dict[str, Any]) -> str:
    lines = [f"{ctx['title']}（共 {ctx['total']} 个，显示前 {len(ctx['rows'])} 个）"]
    for row in ctx["rows"]:
        names = " / ".join(entry["name"] for entry in row["featured"])
        timing = f"开启于 {row['startsAt']}" if ctx["title"] == "卡池预告" else f"{row['endsIn']}后结束"
        lines.append(f"  {row['name'][:48]}（{names}）· {timing}")
    return "\n".join(lines)


def region_of(game_data: GameData) -> str:
    """Display name of the server behind ``game_data``; only 国服 data is shipped."""
    return "国服" if (game_data.region or "").upper() == "CN" else str(game_data.region or "国服")
