"""Card contexts and plain-text fallbacks: help, account overview, box, inventory, gacha counts."""

from __future__ import annotations

import re
import time
from typing import Any

from .account import (
    GACHA_CATEGORY_LABELS,
    GACHA_FRIEND,
    GACHA_LUCKY_BAG,
    GACHA_PICKUP,
    GACHA_STORY,
    GACHA_UNKNOWN,
    counter_category,
    current_ap,
    summarize_counts,
)
from .analysis import paginate
from .banner_history import banner_history
from .fgo_cn import server_label
from .gamedata import GameData, GameItem

PLUGIN_VERSION = "0.7.0"
COPYRIGHT_TEXT = "FGO 迦勒底档案室 · 数据来源 Atlas Academy · 仅供学习交流"

SINGLE_PULL_COST = 3
"""Saint quartz for one summon."""

ELEVEN_PULL_COST = 30
"""Saint quartz for an 11-pull (10 summons plus the bonus one)."""

FRAGMENTS_PER_STONE = 7
"""Saint quartz fragments that make one whole quartz."""
FRAGMENT_ITEM_IDS = (11, 16)
CRYSTAL_ITEM_ID = 6999
BOX_PAGE_SIZE = 8
INVENTORY_PAGE_SIZE = 16
GACHA_COUNT_PAGE_SIZE = 6

CLASS_FILTERS: dict[str, str] = {
    "剑": "saber", "剑阶": "saber", "saber": "saber",
    "弓": "archer", "弓阶": "archer", "archer": "archer",
    "枪": "lancer", "枪阶": "lancer", "lancer": "lancer",
    "骑": "rider", "骑阶": "rider", "rider": "rider",
    "术": "caster", "术阶": "caster", "caster": "caster",
    "杀": "assassin", "杀阶": "assassin", "assassin": "assassin",
    "狂": "berserker", "狂阶": "berserker", "berserker": "berserker",
    "盾": "shielder", "裁定": "ruler", "ruler": "ruler", "复仇": "avenger", "avenger": "avenger",
    "化身": "alterego", "他人格": "alterego", "月癌": "mooncancer", "降临": "foreigner", "伪": "pretender",
}


# ── formatting helpers ─────────────────────────────────────────────────────


def fmt_ts(ts: Any, fmt: str = "%Y-%m-%d %H:%M") -> str:
    try:
        stamp = int(ts)
    except (TypeError, ValueError):
        return "-"
    return time.strftime(fmt, time.localtime(stamp)) if stamp > 0 else "-"


def fmt_num(value: Any) -> str:
    try:
        return f"{int(value):,}"
    except (TypeError, ValueError):
        return str(value or "0")


def fmt_compact(value: Any) -> str:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return str(value or "0")
    if number >= 100_000_000:
        return f"{number / 100_000_000:.2f}".rstrip("0").rstrip(".") + "亿"
    if number >= 10_000:
        return f"{number / 10_000:.1f}".rstrip("0").rstrip(".") + "万"
    return str(number)


def fmt_duration(seconds: Any) -> str:
    try:
        remaining = max(0, int(seconds))
    except (TypeError, ValueError):
        return "-"
    days, rest = divmod(remaining, 86400)
    hours, rest = divmod(rest, 3600)
    minutes = rest // 60
    if days:
        return f"{days}天{hours}小时"
    if hours:
        return f"{hours}小时{minutes}分"
    return f"{minutes}分钟"


def fmt_ago(ts: Any, now: int | None = None) -> str:
    stamp = int(ts or 0)
    if stamp <= 0:
        return "未知"
    delta = max(0, (time.time() if now is None else now) - stamp)
    if delta < 60:
        return "刚刚"
    if delta < 3600:
        return f"{int(delta // 60)} 分钟前"
    if delta < 86400:
        return f"{int(delta // 3600)} 小时前"
    if delta < 30 * 86400:
        return f"{int(delta // 86400)} 天前"
    return fmt_ts(stamp, "%Y-%m-%d")


def mask_middle(text: str, keep: int = 2) -> str:
    """Mask the middle of an identifier, keeping ``keep`` characters on each side."""
    raw = str(text or "")
    if len(raw) <= keep * 2:
        return raw[:1] + "*" * max(0, len(raw) - 1)
    return raw[:keep] + "*" * (len(raw) - keep * 2) + raw[-keep:]


OWNER_NAME_LENGTH = 24
"""Characters of a nickname the cards show."""


def owner_label(nickname: Any, sender: Any) -> str:
    """``昵称（QQ号）``: how the cards name the person an account is bound to.

    Falls back to the bare number when there is no usable nickname.
    """
    number = str(sender or "").strip()
    name = " ".join(str(nickname or "").split())[:OWNER_NAME_LENGTH]
    if not name or name in (number, "N/A"):
        return number
    return f"{name}（{number}）"


def split_page(tokens: list[str]) -> tuple[int, list[str]]:
    """Keep the filter tokens in order and take the last stand-alone number as the page."""
    page = 1
    filters = []
    for raw in tokens:
        token = str(raw or "").strip()
        if not token:
            continue
        if token.isdecimal():
            if len(token) <= 9:
                page = max(1, int(token))
        else:
            filters.append(token)
    return page, filters


def parse_box_filters(tokens: list[str]) -> tuple[int | None, str, str, int]:
    """Parse ``fgo从者箱`` arguments into ``(min_rarity, class_key, keyword, page)``."""
    rarity: int | None = None
    class_key = ""
    keyword = ""
    page, filters = split_page(tokens)
    for token in filters:
        lowered = token.casefold()
        if lowered in CLASS_FILTERS:
            class_key = CLASS_FILTERS[lowered]
            continue
        star = parse_rarity_token(token)
        if star is not None:
            rarity = star
            continue
        keyword = token
    return rarity, class_key, keyword, page


_STAR_DIGIT_RE = re.compile(r"^[★☆⋆✦✧](\d{1,2})$|^(\d{1,2})[★☆⋆✦✧]$")


def parse_rarity_token(token: str) -> int | None:
    """Read ``★★★``, ``★5``, ``5★`` and ``5星`` as a rarity, returning ``None`` for anything else."""
    stars = [ch for ch in token if ch in "★☆⋆✦✧"]
    if stars and all(ch in "★☆⋆✦✧" for ch in token):
        return min(5, len(stars))
    match = _STAR_DIGIT_RE.match(token)
    if match:
        return min(5, int(match.group(1) or match.group(2)))
    if token.endswith("星") and token[:-1].isdecimal() and len(token) <= 3:
        return int(token[:-1])
    return None


# ── help ───────────────────────────────────────────────────────────────────

HELP_GROUPS: list[dict[str, Any]] = [
    {
        "group": "开始使用",
        "page": 1,
        "list": [
            {"title": "fgo登录 [安卓/苹果]", "desc": "B 站扫码绑定国服账号"},
            {"title": "fgo同步", "desc": "刷新账号与召唤履历"},
        ],
    },
    {
        "group": "账号信息",
        "page": 1,
        "list": [
            {"title": "fgo信息", "desc": "御主资料与可抽次数"},
            {"title": "fgo从者箱 [星级] [职阶]", "desc": "等级、技能与宝具"},
            {"title": "fgo素材 [分类]", "desc": "素材与棋子库存"},
            {"title": "fgo资源", "desc": "圣晶石、呼符与圣晶片"},
        ],
    },
    {
        "group": "抽卡记录",
        "page": 1,
        "list": [
            {"title": "fgo抽卡", "desc": "抽数、五星与保底概览"},
            {"title": "fgo保底", "desc": "距确定召唤还差几抽"},
            {"title": "fgo走势 [本地]", "desc": "累计五星出率"},
            {"title": "fgo记录 [页码] [星级]", "desc": "逐抽明细"},
            {"title": "fgo五星 [页码] [4星]", "desc": "持有与累计获得"},
            {"title": "fgo欧非榜", "desc": "群内平均出五星抽数"},
        ],
    },
    {
        "group": "卡池",
        "page": 1,
        "list": [
            {"title": "fgo卡池 / fgo卡池预告", "desc": "当前与即将开放的卡池"},
            {"title": "fgo卡池统计 [最多]", "desc": "历年各池抽数与五星"},
        ],
    },
    {
        "group": "账号管理",
        "page": 2,
        "list": [
            {"title": "fgo账号", "desc": "查看绑定账号及序号"},
            {"title": "fgo切换账号 <序号>", "desc": "切换当前账号"},
            {"title": "fgo改名 <名称>", "desc": "修改账号备注"},
            {"title": "fgo删除账号 <序号>", "desc": "删除凭据及本地数据"},
            {"title": "fgo资源 圣晶石 300", "desc": "手动记录资源数量"},
        ],
    },
    {
        "group": "记录管理",
        "page": 2,
        "list": [
            {"title": "fgo目标 <卡池名或ID>", "desc": "指定保底卡池"},
            {"title": "fgo导入 <记录>", "desc": "导入文本或文件"},
            {"title": "fgo导出", "desc": "备份为 JSON"},
            {"title": "fgo清空记录", "desc": "删除本地抽卡记录"},
        ],
    },
    {
        "group": "工具",
        "page": 2,
        "list": [
            {"title": "fgo更新数据", "desc": "刷新游戏资料"},
            {"title": "fgo帮助 [页码]", "desc": "查看指令列表"},
        ],
    },
]


def build_help_context(page: int = 1) -> dict[str, Any]:
    current = min(2, max(1, page))
    return {
        "helpCfg": {"title": "FGO 迦勒底档案室", "subTitle": "常用查询" if current == 1 else "管理与工具"},
        "helpGroup": [group for group in HELP_GROUPS if group["page"] == current],
        "page": current,
        "pages": 2,
        "nextLabel": "账号管理与记录导入",
        "nextTip": "fgo帮助 2" if current == 1 else "",
        "version": PLUGIN_VERSION,
        "copyright": COPYRIGHT_TEXT,
    }


def help_text(ctx: dict[str, Any] | None = None) -> str:
    lines = ["FGO 迦勒底档案室 指令一览（所有指令以 fgo 开头）"]
    for group in ctx["helpGroup"] if ctx else HELP_GROUPS:
        lines.append(f"【{group['group']}】")
        lines.extend(f"  {item['title']}：{item['desc']}" for item in group["list"])
    if ctx and ctx["nextTip"]:
        lines.append(f"{ctx['nextLabel']} {ctx['nextTip']}")
    lines.append(COPYRIGHT_TEXT)
    return "\n".join(lines)


# ── account list ───────────────────────────────────────────────────────────


def account_list_text(user: dict[str, Any] | None, status: dict[str, dict[str, Any]]) -> str:
    if not user or not user.get("accounts"):
        return "你还没有绑定 FGO 账号。发送 `fgo登录` 扫码绑定国服账号。"
    lines = ["你的 FGO 账号（* 为当前账号）："]
    for index, account in enumerate(user["accounts"], 1):
        marker = "*" if account["key"] == user.get("primary_key") else " "
        info = status.get(account["key"]) or {}
        if account.get("server"):
            parts = [server_label(account.get("server"))]
        else:
            parts = ["未登录 · 发送 `fgo登录` 扫码绑定"]
        if account.get("uid"):
            parts.append(f"好友码 {account['uid']}")
        if info.get("snapshot_at"):
            parts.append(f"同步 {fmt_ts(info['snapshot_at'], '%m-%d %H:%M')}")
        if info.get("records"):
            parts.append(f"记录 {info['records']} 条")
        lines.append(f"{marker} {index}. {account.get('name') or '未命名'}（{' · '.join(parts)}）")
    lines.append("切换：`fgo切换账号 序号` · 删除：`fgo删除账号 序号` · 刷新数据：`fgo同步`")
    return "\n".join(lines)


# ── account overview ───────────────────────────────────────────────────────


def estimate_pulls(stones: int, tickets: int, fragments: int = 0) -> int:
    """Summon count affordable with ``stones``, ``tickets`` and ``fragments`` (11-pulls first, then singles)."""
    whole = max(0, int(stones)) + max(0, int(fragments)) // FRAGMENTS_PER_STONE
    elevens, rest = divmod(whole, ELEVEN_PULL_COST)
    return elevens * 11 + rest // SINGLE_PULL_COST + max(0, int(tickets))


def pull_breakdown(stones: int, tickets: int, fragments: int = 0) -> str:
    """How the estimate of :func:`estimate_pulls` splits into 11-pulls, single summons and tickets."""
    whole = max(0, int(stones)) + max(0, int(fragments)) // FRAGMENTS_PER_STONE
    elevens, rest = divmod(whole, ELEVEN_PULL_COST)
    parts = [f"十一连 {elevens} 次（{elevens * 11} 抽）"] if elevens else []
    if rest // SINGLE_PULL_COST:
        parts.append(f"余 {rest} 石单抽 {rest // SINGLE_PULL_COST} 次")
    if int(tickets) > 0:
        parts.append(f"呼符 {int(tickets)}")
    return "，".join(parts) if parts else "石头和呼符都不够单抽"


RESOURCE_LABELS: dict[str, str] = {
    "圣晶石": "quartz", "石头": "quartz", "石英": "quartz",
    "呼符": "tickets", "券": "tickets",
    "圣晶片": "fragments", "碎片": "fragments",
}


def parse_resource_args(tokens: list[str]) -> dict[str, int]:
    """``圣晶石 1200 呼符 30`` → ``{"quartz": 1200, "tickets": 30}``; unknown pairs are ignored."""
    patch: dict[str, int] = {}
    for index, token in enumerate(tokens[:-1]):
        key = RESOURCE_LABELS.get(token)
        value = tokens[index + 1]
        if key and value.isdecimal() and len(value) <= 12:
            patch[key] = int(value)
    return patch


def _int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


RESOURCE_KEYS: tuple[str, ...] = ("quartz", "tickets", "fragments")


def resource_view(account: dict[str, Any] | None, snapshot: dict[str, Any] | None) -> dict[str, Any]:
    """圣晶石 / 呼符 / 圣晶片 as ``fgo信息`` and ``fgo资源`` show them.

    The synced account data is the source. A manual note (``fgo资源 圣晶石 1200``) overrides
    only the fields it names, and only from the moment it was made until the next sync, so
    it can never hide newer game data behind an old number. ``source`` is ``snapshot``,
    ``manual`` or ``none``; ``manual_fields`` lists the overridden fields.
    """
    manual = (account or {}).get("resources") or {}
    values = {key: max(0, _int(manual.get(key))) for key in RESOURCE_KEYS}
    fields = {str(key) for key in (manual.get("fields") or [])} & set(RESOURCE_KEYS)
    if not fields:
        # notes written before ``fields`` existed: every non-zero number was typed in
        fields = {key for key in RESOURCE_KEYS if values[key]}
    master = (snapshot or {}).get("master") or {}
    items = (snapshot or {}).get("items") or []

    def total(ids: tuple[int, ...] | int) -> int:
        wanted = (ids,) if isinstance(ids, int) else ids
        return sum(_int(entry.get("num")) for entry in items if _int(entry.get("id")) in wanted)

    view: dict[str, Any] = {
        "source": "snapshot" if snapshot else "none",
        "at": _int((snapshot or {}).get("captured_at")),
        "quartz": _int(master.get("stone")),
        "free_stone": _int(master.get("free_stone")),
        "charge_stone": _int(master.get("charge_stone")),
        "tickets": _int((snapshot or {}).get("tickets")),
        "fragments": total(FRAGMENT_ITEM_IDS),
        "crystals": total(CRYSTAL_ITEM_ID),
        "manual_fields": [],
    }
    if fields and _int(manual.get("updated_at")) >= view["at"]:
        view.update({key: values[key] for key in fields})
        if "quartz" in fields:
            view["free_stone"] = view["charge_stone"] = 0  # the split is not known for a typed number
        view.update({"source": "manual", "at": _int(manual.get("updated_at")), "manual_fields": sorted(fields)})
    return view


def resources_text(
    account: dict[str, Any] | None,
    snapshot: dict[str, Any] | None,
    *,
    now: int | None = None,
    missing: str = "发送 `fgo同步` 后即可查看。",
) -> str:
    """Plain listing behind ``fgo资源``."""
    name = str((account or {}).get("name") or "当前账号")
    view = resource_view(account, snapshot)
    if view["source"] == "none":
        return f"{name} 还没有资源数据。{missing}"
    if view["source"] == "manual":
        typed = {"quartz": "圣晶石", "tickets": "呼符", "fragments": "圣晶片"}
        lines = [
            f"{name} 资源（{'、'.join(typed[key] for key in view['manual_fields'])} 手动记录于 {fmt_ts(view['at'], '%m-%d %H:%M')}）：",
            f"圣晶石 {fmt_num(view['quartz'])} · 呼符 {fmt_num(view['tickets'])} · 圣晶片 {fmt_num(view['fragments'])}",
            f"约可抽 {estimate_pulls(view['quartz'], view['tickets'], view['fragments'])} 抽："
            + pull_breakdown(view['quartz'], view['tickets'], view['fragments']),
            "手动记录的数字在下次 `fgo同步` 后以游戏数据为准。",
        ]
        return "\n".join(lines)

    stamp = int(time.time() if now is None else now)
    lines = [
        f"{name} 资源（同步于 {fmt_ts(view['at'], '%m-%d %H:%M')}）：",
        f"圣晶石 {fmt_num(view['quartz'])}（无偿 {fmt_num(view['free_stone'])} · 有偿 {fmt_num(view['charge_stone'])}）",
        f"呼符 {fmt_num(view['tickets'])} · 圣晶片 {fmt_num(view['fragments'])} · 传承结晶 {fmt_num(view['crystals'])}",
        f"约可抽 {estimate_pulls(view['quartz'], view['tickets'], view['fragments'])} 抽："
        + pull_breakdown(view['quartz'], view['tickets'], view['fragments']),
    ]
    if view["fragments"]:
        lines[-1] += f"；圣晶片 {FRAGMENTS_PER_STONE} 个折 1 石"
    lines.append(f"数据是 {fmt_ago(view['at'], stamp)}的，发送 `fgo同步` 可刷新")
    return "\n".join(lines)


def build_account_context(
    account: dict[str, Any],
    snapshot: dict[str, Any],
    *,
    now: int,
    show_bilibili: bool = True,
    resources: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Overview card for one synced account snapshot."""
    if resources is not None:
        # an explicit note wins over the one stored with the account
        account = {**account, "resources": resources}
    master = snapshot.get("master") or {}
    counts = summarize_counts(snapshot)
    view = resource_view(account, snapshot)
    stone, tickets, fragments = view["quartz"], view["tickets"], view["fragments"]
    ap_now = current_ap(master, now, captured_at=int(snapshot.get("captured_at") or 0))
    ap_full_in = max(0, int(master.get("act_recover_at") or 0) - now)
    if ap_now >= int(master.get("act_max") or 0):
        ap_sub = "AP 已满"
    elif ap_full_in > 0:
        ap_sub = f"{fmt_duration(ap_full_in)}后回满"
    else:
        ap_sub = ""
    stone_text, ticket_text = fmt_num(stone), fmt_num(tickets)
    manual_stone = view["source"] == "manual" and "quartz" in view["manual_fields"]
    if manual_stone:
        stone_sub = "手动记录于 " + fmt_ago(view["at"], now)
    else:
        stone_sub = f"无偿 {fmt_num(view['free_stone'])} · 有偿 {fmt_num(view['charge_stone'])}"
        if fragments:
            stone_sub += f" · 圣晶片 {fmt_num(fragments)}"
    pulls_est = estimate_pulls(stone, tickets, fragments)

    # the game data carries the B 站 account; fall back to what the QR login stored
    bili_uid = str(master.get("app_uid") or account.get("bili_uid") or "")
    bili_name = str(master.get("app_name") or account.get("bili_name") or "")
    bilibili = {"uid": bili_uid, "name": bili_name} if show_bilibili and (bili_uid or bili_name) else None

    return {
        "title": "账号信息",
        "subtitle": f"{server_label(account.get('server'))} · 同步 {fmt_ago(snapshot.get('captured_at'), now)}",
        "accountName": str(account.get("name") or ""),
        "masterName": str(master.get("name") or "未知御主"),
        "masterLv": int(master.get("lv") or 0),
        "friendCode": str(master.get("friend_code") or ""),
        "bilibili": bilibili,
        "stats": [
            {"label": "圣晶石", "value": stone_text, "sub": stone_sub, "tone": "gold"},
            {"label": "呼符", "value": ticket_text, "sub": "召唤道具", "tone": "gold"},
            {"label": "量子", "value": fmt_compact(master.get("qp")), "sub": f"{fmt_num(master.get('qp'))}", "tone": "qp"},
            {"label": "友情点", "value": fmt_compact(snapshot.get("friend_point")), "sub": "友情点召唤", "tone": "qp"},
            {"label": "AP", "value": f"{ap_now}/{master.get('act_max') or 0}", "sub": ap_sub, "tone": "ap"},
            {"label": "魔力", "value": fmt_num(master.get("mana")), "sub": f"代价上限 {master.get('cost_max') or 0}", "tone": "plain"},
        ],
        "manual": view["source"] == "manual",
        "pullEstimate": f"约 {pulls_est} 抽",
        "pullEstimateNote": f"按十一连 {ELEVEN_PULL_COST} 石、单抽 {SINGLE_PULL_COST} 石估算"
        + (f"，圣晶片 {FRAGMENTS_PER_STONE} 个折 1 石" if fragments and not manual_stone else "")
        + ("（含手动记录）" if view["source"] == "manual" else ""),
        "loginLine": (
            f"连续登录 {int((snapshot.get('login') or {}).get('seq') or 0)} 天 · 累计 {int((snapshot.get('login') or {}).get('total') or 0)} 天"
        ),
        "counts": [
            {"label": "从者", "value": f"{counts['servants']}", "sub": f"{counts['servant_kinds']} 种"},
            {"label": "礼装", "value": f"{counts['equips']}", "sub": f"{counts['equip_kinds']} 种"},
            {"label": "礼物箱", "value": f"{counts['present']}", "sub": f"{counts['items']} 种道具"},
            {
                "label": "历年召唤",
                "value": fmt_num(counts["gacha_pulls"]),
                "sub": f"{counts['gacha_banners']} 个卡池 · 不含友情点",
                "tone": "plain",
            },
        ],
        "capturedAt": fmt_ts(snapshot.get("captured_at")),
        "hint": "数据为上次同步（`fgo同步`）时的状态，AP 为按时间推算的估计值",
        "copyright": COPYRIGHT_TEXT,
    }


def account_text(ctx: dict[str, Any]) -> str:
    lines = [
        f"{ctx['masterName']}（Lv.{ctx['masterLv']}）· {ctx['subtitle']}",
        f"好友码 {ctx['friendCode'] or '-'}",
    ]
    lines.extend(f"{stat['label']} {stat['value']}" + (f"（{stat['sub']}）" if stat.get("sub") else "") for stat in ctx["stats"])
    if ctx.get("bilibili"):
        lines.append(f"B站 {ctx['bilibili']['name']}（{ctx['bilibili']['uid']}）")
    lines.append(ctx["loginLine"])
    lines.extend(f"{item['label']} {item['value']}（{item['sub']}）" for item in ctx["counts"])
    lines.append(f"可抽：{ctx['pullEstimate']}（{ctx['pullEstimateNote']}）· 同步时间 {ctx['capturedAt']}")
    return "\n".join(lines)


# ── servant box ────────────────────────────────────────────────────────────


def _servant_tile(entry: dict[str, Any], item: GameItem) -> dict[str, Any]:
    skills = [int(value) for value in (entry.get("skills") or [0, 0, 0])]
    return {
        "name": item.display_name or item.name,
        "rarity": item.rarity,
        "face": item.face,
        "classLabel": item.class_label,
        "lv": int(entry.get("lv") or 0),
        "ascension": int(entry.get("ascension") or 0),
        "skills": "/".join(str(value) for value in skills),
        "skillsMax": all(value >= 10 for value in skills) and len(skills) == 3,
        "np": int(entry.get("np") or 0),
        "grail": int(entry.get("grail") or 0),
        "locked": bool(entry.get("locked")),
        "storage": bool(entry.get("storage")),
    }


def build_box_context(
    snapshot: dict[str, Any],
    game_data: GameData,
    *,
    min_rarity: int | None = None,
    class_key: str = "",
    keyword: str = "",
    page: int = 1,
    page_size: int = BOX_PAGE_SIZE,
) -> dict[str, Any]:
    """Servant box card for one snapshot with rarity/class/keyword filters and paging."""
    rows: list[dict[str, Any]] = []
    for entry in snapshot.get("servants") or []:
        item = game_data.get_servant(int(entry.get("svt_id") or 0))
        if item is None:
            continue
        if min_rarity is not None and item.rarity < min_rarity:
            continue
        if class_key and item.class_name != class_key:
            continue
        if keyword and keyword.casefold() not in (item.display_name or item.name).casefold():
            continue
        rows.append(_servant_tile(entry, item))
    rows.sort(key=lambda row: (-row["rarity"], -row["lv"], row["name"]))
    slice_rows, current, pages = paginate(rows, page, page_size)
    filters = []
    if min_rarity is not None:
        filters.append(f"{min_rarity}星及以上")
    if class_key:
        filters.append(class_key)
    if keyword:
        filters.append(f"“{keyword}”")
    five = sum(1 for row in rows if row["rarity"] == 5)
    args = [f"{min_rarity}星" if min_rarity is not None else "", class_key, keyword, str(current + 1)]
    next_cmd = "fgo从者箱 " + " ".join(arg for arg in args if arg)
    return {
        "title": "从者箱",
        "subtitle": " · ".join(filters) if filters else "全部从者",
        "total": len(rows),
        "five": five,
        "page": current,
        "pages": pages,
        "rows": slice_rows,
        "capturedAt": fmt_ts(snapshot.get("captured_at")),
        "nextTip": next_cmd if current < pages else "",
        "copyright": COPYRIGHT_TEXT,
    }


def box_text(ctx: dict[str, Any]) -> str:
    lines = [f"从者箱（{ctx['subtitle']}）：共 {ctx['total']} 位，其中五星 {ctx['five']} 位（第 {ctx['page']}/{ctx['pages']} 页）"]
    for row in ctx["rows"]:
        extras = []
        if row["grail"]:
            extras.append(f"杯{row['grail']}")
        if row["storage"]:
            extras.append("仓库")
        lines.append(
            f"  ★{row['rarity']} {row['name']} Lv.{row['lv']} 再临{row['ascension']} 技能 {row['skills']} 宝具{row['np']}"
            + (" ".join(extras))
        )
    if ctx["nextTip"]:
        lines.append(f"下一页：{ctx['nextTip']}")
    return "\n".join(lines)


# ── inventory ──────────────────────────────────────────────────────────────

CATEGORY_LABELS: dict[str, str] = {
    "material": "养成素材",
    "piece": "棋子",
    "coin": "从者硬币",
    "summon": "召唤道具",
    "other": "其他",
}
CATEGORY_ORDER: tuple[str, ...] = ("material", "piece", "coin", "summon", "other")
"""Default tab order when no category was requested."""


def classify_item(game_data: GameData, item: GameItem) -> str:
    if item.svt_id == 4001:
        return "summon"
    kind = item.class_name
    if kind == "tdLvUp":
        return "piece"
    if kind == "svtCoin":
        return "coin"
    if game_data.item_uses(item.svt_id):
        return "material"
    if kind in ("eventItem", "eventPoint", "itemSelect", "dice", "eventPassiveSkillGiven"):
        return "event"
    return "other"


def build_inventory_context(
    snapshot: dict[str, Any],
    game_data: GameData,
    *,
    category: str = "",
    page: int = 1,
    page_size: int = INVENTORY_PAGE_SIZE,
) -> dict[str, Any]:
    """Inventory card listing items held in the snapshot (event items hidden by default)."""
    buckets: dict[str, list[dict[str, Any]]] = {}
    totals: dict[str, int] = {}
    for entry in snapshot.get("items") or []:
        item = game_data.get_item(int(entry.get("id") or 0))
        if item is None:
            continue
        kind = classify_item(game_data, item)
        if kind == "event":
            continue
        totals[kind] = totals.get(kind, 0) + 1
        buckets.setdefault(kind, []).append(
            {"name": item.display_name or item.name, "num": int(entry.get("num") or 0), "face": item.face, "category": kind}
        )
    preferred = (category,) if category in buckets else ()
    wanted = next((key for key in preferred + CATEGORY_ORDER if key in buckets), "")
    rows = sorted(buckets.get(wanted, []), key=lambda row: -row["num"])
    slice_rows, current, pages = paginate(rows, page, page_size)
    return {
        "title": "素材库存",
        "subtitle": CATEGORY_LABELS.get(wanted, "暂无数据"),
        "category": wanted,
        "tabs": [
            {"key": key, "label": label, "count": totals.get(key, 0), "active": key == wanted}
            for key, label in CATEGORY_LABELS.items()
            if totals.get(key)
        ],
        "total": len(rows),
        "page": current,
        "pages": pages,
        "rows": slice_rows,
        "capturedAt": fmt_ts(snapshot.get("captured_at")),
        "nextTip": f"fgo素材 {CATEGORY_LABELS[wanted]} {current + 1}" if current < pages else "",
        "copyright": COPYRIGHT_TEXT,
    }


def inventory_text(ctx: dict[str, Any]) -> str:
    lines = [f"素材库存 · {ctx['subtitle']}（{ctx['total']} 种，第 {ctx['page']}/{ctx['pages']} 页）"]
    lines.extend(f"  {row['name']} ×{row['num']}" for row in ctx["rows"])
    tabs = " / ".join(f"{tab['label']}({tab['count']})" for tab in ctx["tabs"])
    if tabs:
        lines.append(f"分类：{tabs} · 切换：fgo素材 <分类>")
    if ctx["nextTip"]:
        lines.append(f"下一页：{ctx['nextTip']}")
    return "\n".join(lines)


# ── gacha counts (from the snapshot) ──────────────────────────────────────


def build_gacha_counts_context(
    snapshot: dict[str, Any],
    game_data: GameData,
    *,
    page: int = 1,
    page_size: int = GACHA_COUNT_PAGE_SIZE,
    most: bool = False,
    records: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Every banner the account ever summoned on, with the game's own records of it (``userGacha``).

    Totals leave out friend-point and newbie summons, the same way other community tools
    count. With ``records`` (the analyzed local summons) :func:`core.banner_history.banner_history`
    adds what came out of each banner: its ★5 servants, placed by the banner's pickup
    counter and the servant cards, the pull of its last pickup ★5 and the summons since.
    """
    history = banner_history(records or [], snapshot, game_data)
    restored = {row["gacha_id"]: row for row in history["banners"]} if history else {}
    rows: list[dict[str, Any]] = []
    for entry in snapshot.get("gacha_counts") or []:
        gacha_id = int(entry.get("gacha_id") or 0)
        banner = game_data.banner_by_id(gacha_id)
        category = counter_category(entry, banner)
        featured = []
        for svt_id in (banner.featured_svt_ids if banner else [])[:4]:
            item = game_data.get_servant(svt_id)
            if item is not None and item.rarity >= 4:
                featured.append({"name": item.display_name or item.name, "face": item.face, "rarity": item.rarity})
        featured.sort(key=lambda row: -row["rarity"])
        # the banner's own open date when known, otherwise the date the game created the record
        stamp = banner.opened_at if banner is not None and banner.opened_at > 0 else int(entry.get("created_at") or 0)
        game = restored.get(gacha_id)
        rows.append(
            {
                "gachaId": gacha_id,
                "name": banner.display_name if banner else f"卡池 {gacha_id}",
                "num": int(entry.get("num") or 0),
                "recordedAt": fmt_ts(entry.get("created_at"), "%Y-%m-%d"),
                "openedAt": fmt_ts(stamp, "%Y-%m-%d"),
                "featured": featured[:3],
                "open": bool(banner and banner.is_open_at(time.time())),
                "category": category,
                "categoryLabel": GACHA_CATEGORY_LABELS[category],
                "friend": category == GACHA_FRIEND,
                "order": (stamp, gacha_id),
                # what the game says came out of the banner, before and on record alike
                "five": game["five_total"] if game else None,
                "upFive": game["up_total"] if game else 0,
                "offFive": game["off_total"] if game else 0,
                "ceFive": game["ce_five"] if game else None,
                "ceExact": bool(game and game["ce_exact"]),
                "lastUpPull": game["last_up_pull"] if game else None,
                "lastUpGuaranteed": bool(game and game["guaranteed"]),
                "streak": game["streak"] if game else None,
                "recorded": game["recorded"] if game else 0,
            }
        )
    if most:
        # friend-point summons go last: their counters would otherwise crowd out every real banner
        rows.sort(key=lambda row: (row["friend"], -row["num"], -row["gachaId"]))
    else:
        rows.sort(key=lambda row: (-row["order"][0], -row["order"][1]))
    slice_rows, current, pages = paginate(rows, page, page_size)

    def total(category: str) -> int:
        return sum(row["num"] for row in rows if row["category"] == category)

    regular = [row for row in rows if not row["friend"]]
    summary = [{"label": "推荐召唤", "value": f"{fmt_num(total(GACHA_PICKUP))} 抽"}]
    if total(GACHA_STORY) or any(row["category"] == GACHA_STORY for row in rows):
        summary.append({"label": "剧情 / 常驻", "value": f"{fmt_num(total(GACHA_STORY))} 抽"})
    bags = sum(1 for row in regular if row["category"] == GACHA_LUCKY_BAG)
    if bags:
        summary.append({"label": "福袋 / 有偿", "value": f"{bags} 次 · {fmt_num(total(GACHA_LUCKY_BAG))} 抽"})
    unknown = sum(1 for row in regular if row["category"] == GACHA_UNKNOWN)
    if unknown:
        summary.append({"label": "未知卡池", "value": f"{unknown} 个 · {fmt_num(total(GACHA_UNKNOWN))} 抽"})
    summary.append({"label": "友情点", "value": f"{fmt_num(total(GACHA_FRIEND))} 抽 · 不计入合计"})
    five_summary: dict[str, str] | None = None
    if history is not None and any(row["five"] is not None for row in regular):
        up = sum(row["upFive"] for row in regular)
        off = sum(row["offFive"] for row in regular)
        # copies that belong to no banner count all the same, so that the total falls short of nothing
        loose = history["unattributed"]
        five_total = sum(row["five"] or 0 for row in regular) + loose
        five_summary = {
            "label": "五星从者",
            "value": f"{fmt_num(five_total)} 张 · UP {fmt_num(up)} / 歪 {fmt_num(off)}" + (f" · 未归属 {fmt_num(loose)}" if loose else ""),
        }
    return {
        "title": "卡池召唤统计",
        "subtitle": "游戏记录的历年每个卡池的召唤次数（toplogin 的 userGacha 表）与五星从者",
        "note": "召唤次数与召唤履历逐抽一致；五星从者来自各卡池的 UP 计数和从者卡片。标 ≥ 的数字只统计仍持有的卡片，是下限。",
        "totalPulls": sum(row["num"] for row in regular),
        "bannerCount": len(regular),
        "summary": summary,
        "fiveSummary": five_summary,
        "sortedByMost": bool(most),
        "page": current,
        "pages": pages,
        "rows": slice_rows,
        "capturedAt": fmt_ts(snapshot.get("captured_at")),
        "nextTip": f"fgo卡池统计 {current + 1}{' 最多' if most else ''}" if current < pages else "",
        "copyright": COPYRIGHT_TEXT,
    }


def gacha_counts_text(ctx: dict[str, Any]) -> str:
    lines = [
        f"卡池召唤统计：共 {ctx['totalPulls']} 抽，涉及 {ctx['bannerCount']} 个卡池（第 {ctx['page']}/{ctx['pages']} 页）"
    ]
    lines.append("（" + ctx["subtitle"] + "；" + ctx["note"] + "）")
    lines.append(" · ".join(f"{item['label']} {item['value']}" for item in ctx["summary"]))
    if ctx.get("fiveSummary"):
        lines.append(f"{ctx['fiveSummary']['label']} {ctx['fiveSummary']['value']}")
    for row in ctx["rows"]:
        names = " / ".join(entry["name"] for entry in row["featured"])
        tagged = row["friend"] or row["category"] in (GACHA_LUCKY_BAG, GACHA_UNKNOWN)
        tag = f"[{row['categoryLabel']}] " if tagged else ""
        found = ""
        if row.get("five") is not None:
            found = f" · 五星从者 {row['five']}"
            if row["upFive"] or row["offFive"]:
                found += f"（UP {row['upFive']} / 歪 {row['offFive']}）"
            if row["ceFive"]:
                found += f" · 五星礼装 {'=' if row['ceExact'] else '≥'}{row['ceFive']}"
            if row["lastUpPull"]:
                found += f" · 最后一次 UP 第 {row['lastUpPull']} 抽" + ("（确定召唤）" if row.get("lastUpGuaranteed") else "")
            if row["streak"] is not None:
                found += f" · 已垫 {row['streak']} 抽"
        lines.append(f"  {row['num']:>4} 抽 · {tag}{row['name']}" + (f"（{names}）" if names else "") + found)
    if ctx["nextTip"]:
        lines.append(f"下一页：{ctx['nextTip']}")
    return "\n".join(lines)


