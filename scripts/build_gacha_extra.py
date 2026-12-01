"""Build the CN banner supplement ``resources/gamedata/gacha_extra_CN.json``.

Only 国服 data takes part: Atlas Academy's CN export gives the ids, the names the CN server
uses and the servant list, and Mooncell (fgo.wiki) its CN banner rows. Where sources disagree,
Mooncell decides.

Two gaps in Atlas Academy's CN banner table are closed here.

The table starts on 2018-02-06, so every summon of the sixteen months before it is counted
under a bare gacha id. That gap is filled from two community sources, one checked against the
other:

* Chaldea's data repository (``static/mstGachaCNExtra.json``) maps the old ids to a name, a
  type and the open / close times. Its users collected them from their own 国服 accounts.
* Mooncell lists every 国服 banner with the servants on rate-up. A record is matched to the
  row that starts at the same minute; the pickup nickname in the record's name must then be
  one of that row's servants. The daily sub-banners of one event share a single row, so for
  them the nickname is the pickup list and the row only confirms it. A nickname that no row
  confirms anywhere is not trusted.

Pickup lists (``featuredSvtIds``) only exist from 2025-07-27 on. For a banner before that,
Mooncell decides wherever it has the banner:

* The row with the banner's window, told from other rows of the same minutes by the banner's
  own name, gives the pickup list. Atlas Academy dates the start of a 国服 banner up to five
  hours earlier than Mooncell, so windows are compared with that slack.
* A banner that is one daily part of a longer row takes its servants from the rotation table
  (``卡池日替情况``) on the row's page: whoever was on rate-up while that part ran. The table is
  kept on pages from 2018 to 2022; a page whose table carries the schedule of another server is
  recognized by its dates and left alone.
* A daily part with no such table only learns that it is a pickup banner.
* Where Mooncell has no row at all, the pickup is read off the banner's own name
  (``新年2025 光之高扬斯卡娅推荐召唤``); against Atlas Academy's own lists this reading was never
  wrong.

Mooncell's title replaces a name only where Atlas Academy made one up itself (``新年卡池0224``);
a name the game gave the banner is kept.

Usage:
    python scripts/build_gacha_extra.py                 # download everything
    python scripts/build_gacha_extra.py --from-dir DIR  # read the downloads from DIR

The script needs the standard library, the pure ``core.gamedata`` module and the bundled
``resources/gamedata/gamedata_CN.json``, which resolves servant names and tells which ids
Atlas Academy already has.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
import unicodedata
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.gamedata import CLASS_LABELS, GameData, GameItem, normalize_class, normalize_name  # noqa: E402

CHALDEA_URL = "https://raw.githubusercontent.com/chaldea-center/chaldea-data/main/static/mstGachaCNExtra.json"
MOONCELL_API = "https://fgo.wiki/api.php"
MOONCELL_PAGE = "https://fgo.wiki/w/卡池一览"
USER_AGENT = "astrbot-plugin-chaldea-gacha-extra-builder/0.1"
QUERY_MARGIN_SECONDS = 60 * 86400
"""Mooncell rows are asked for this far before the first and after the last Chaldea record."""
DAY = 86400
SAME_WINDOW_SECONDS = 3600
"""A row ending within this of a record describes the same banner, not one daily part of it."""
END_TOLERANCE_SECONDS = 6 * 3600
"""Atlas Academy and Mooncell may differ this much on when a banner ends."""
START_SLACK_SECONDS = 25 * 3600
"""Atlas Academy dates the start of a CN banner up to this much earlier than Mooncell does."""
ALIKE = 0.6
"""How much of its name a banner must share with a Mooncell title for the two to be the same banner."""
EXTRA_VERSION = 2
TARGET = ROOT / "resources" / "gamedata" / "gacha_extra_CN.json"

GACHA_TYPES: dict[int, str] = {1: "stone", 7: "chargeStone"}
"""Numeric gacha types in Chaldea's table, named the way Atlas Academy names them."""

NICKNAMES: dict[str, str] = {
    "呆毛": "阿尔托莉雅·潘德拉贡",
    "闪闪": "吉尔伽美什",
    "阿蒂拉": "阿蒂拉",
    "月神": "俄里翁",
    "金时": "坂田金时",
    "贞德": "贞德",
    "玉藻前": "玉藻前",
    "德雷克": "弗朗西斯·德雷克",
    "诸葛孔明": "诸葛孔明〔埃尔梅罗Ⅱ世〕",
    "冲田总司": "冲田总司",
    "斯卡哈": "斯卡哈",
    "杰克": "雾都弃子",
    "莫德雷德": "莫德雷德",
    "特斯拉": "尼古拉·特斯拉",
    "X呆": "谜之女主角X",
    "布伦希尔德": "布伦希尔德",
    "花嫁尼禄": "尼禄·克劳狄乌斯〔新娘〕",
    "花嫁": "尼禄·克劳狄乌斯〔新娘〕",
    "两仪式": "两仪式〔Assassin〕",
    "天草四郎": "天草四郎",
    "天草": "天草四郎",
    "大公": "弗拉德三世",
    "岩窟王": "岩窟王",
    "迦尔纳": "迦尔纳",
    "阿周那": "阿周那",
    "黑贞": "贞德〔Alter〕",
    "大帝": "伊斯坎达尔",
    "孔明": "诸葛孔明〔埃尔梅罗Ⅱ世〕",
    "梅芙": "女王梅芙",
    "南丁": "南丁格尔",
    "黑狗": "库·丘林〔Alter〕",
    "酒吞童子": "酒吞童子",
    "三藏": "西行者",
    "源赖光": "源赖光",
    "拉二": "奥斯曼狄斯",
    "白枪呆": "阿尔托莉雅·潘德拉贡〔Lancer〕",
    "达芬奇": "莱昂纳多·达·芬奇",
    "水玉藻": "玉藻前〔Lancer〕",
    "弓呆": "阿尔托莉雅·潘德拉贡〔Archer〕",
    "伊莉雅": "伊莉雅丝菲尔·冯·爱因兹贝伦",
    "阿尔托莉雅": "阿尔托莉雅·潘德拉贡",
    "弓凛": "伊什塔尔",
    "艳后": "克娄巴特拉",
    "羽蛇神": "魁札尔·科亚特尔",
    "恩奇都": "恩奇都",
    "梅林": "梅林",
}
"""What the pickup part of a Chaldea record's name calls the servant on rate-up."""

NAME_ALIASES: dict[str, str] = {
    "开膛手杰克": "雾都弃子",
    "玄奘三藏": "西行者",
    "荆轲": "匕见",
    "呼延灼": "吾绰〔Assassin〕",
    "杀生院祈荒(MoonCancer)": "瞑生院祈荒〔月之癌〕",
    "杀生院祈荒": "瞑生院祈荒",
    "始皇帝": "祖政",
    "项羽": "重瞳",
    "秦良玉": "忠贞",
    "哪吒": "莲偶",
    "虞美人": "雏罂〔Assassin〕",
    "赤兔马": "丹驹",
    "吕布奉先": "虎狼",
    "徐福": "方巿",
    "司马懿〔莱妮丝〕": "莱妮丝",
    "武则天(Caster)": "周照〔Caster〕",
    "武则天": "周照〔Assassin〕",
    "神枪 李书文": "李书文〔Lancer〕",
    "杨贵妃": "琰女",
}
"""Mooncell page titles of servants the CN server calls by another name.

Each was checked through the page's own 图鉴 number against Atlas Academy's CN export; no
other server's data takes part.
"""
CODENAME_ALIASES: dict[str, str] = {
    "新宿的Assassin": "燕青",
    "新宿的Avenger": "黑森·罗伯",
    "新宿的Archer": "詹姆斯·莫里亚蒂〔Archer〕",
    "不夜城的Caster": "山鲁佐德",
    "不夜城的Assassin": "周照〔Assassin〕",
    "黄金国的Berserker": "彭忒西勒亚",
    "米德拉什的Caster": "示巴女王",
    "Assassin Paraiso": "望月千代女",
    "反抗军的Rider": "克里斯托弗·哥伦布",
    "俄刻阿诺斯的Caster": "喀耳刻",
    "Archer Inferno": "巴御前〔Archer〕",
}
"""Pages Mooncell still titles by the class name a servant had before its own was revealed."""
NAME_ALIASES.update(CODENAME_ALIASES)

SAME_TITLE_SINCE: dict[str, tuple[int, str, str]] = {
    # the page 两仪式 is the ★5 Saber of 2024; the lists before that year meant the ★4 Assassin
    "两仪式": (1_704_067_200, "两仪式", "两仪式〔Assassin〕"),
}
"""Mooncell titles that changed servants: when they began to, and what they named before."""
ASSASSIN_SHIKI = "两仪式〔Assassin〕"
_SSR_RE = re.compile(r"[\(（]SSR[\)）]", re.I)
NOT_SERVANTS = frozenset({"color", "richh", "ruby", "bgColor", "黑幕", "b"})
"""Templates inside a table cell that are not a servant's icon."""

_TUTORIAL_GACHA_MAX_ID = 101
"""The friend-point and newbie summons, which no banner of Mooncell lists."""

_PICKUP_SPLIT_RE = re.compile("[、,，]")


@dataclass(frozen=True)
class Row:
    """One banner of Mooncell's list."""

    start: int
    end: int
    title: str
    servants: tuple[str, ...]
    lucky_bag: bool
    page: str = ""
    """The wiki page behind the banner, where its daily rotation is written out."""


@dataclass
class Entry:
    """One banner of the supplement."""

    gacha_id: int
    name: str
    gacha_type: str
    opened_at: int
    closed_at: int
    featured: list[int]
    source: str


def fetch(url: str, retries: int = 3) -> Any:
    last_error: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(request, timeout=180) as response:
                return json.loads(response.read().decode("utf-8"))
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            print(f"  第 {attempt} 次下载失败: {exc}", file=sys.stderr)
            time.sleep(3 * attempt)
    raise SystemExit(f"下载失败: {url} ({last_error})")


def mooncell_url(year: int) -> str:
    """The Semantic MediaWiki query for every CN banner that started in ``year``."""
    query = (
        f"[[SummonStartCN::>={year}-01-01]][[SummonStartCN::<={year}-12-31]]"
        "|?SummonTitleCN|?SummonStartCN#ISO|?SummonEndCN#ISO|?推荐召唤从者|?SummonLuckybag"
        "|limit=500|sort=SummonStartCN|order=asc"
    )
    return MOONCELL_API + "?" + urllib.parse.urlencode(
        {"action": "ask", "query": query, "format": "json", "formatversion": 2}
    )


def pages_url(titles: list[str]) -> str:
    """The query for the wikitext of a batch of banner pages."""
    return MOONCELL_API + "?" + urllib.parse.urlencode(
        {
            "action": "query",
            "prop": "revisions",
            "rvprop": "content",
            "rvslots": "main",
            "titles": "|".join(titles),
            "format": "json",
            "formatversion": 2,
        }
    )


def fetch_pages(rows: list[Row]) -> dict[str, str]:
    """The wikitext of every banner page, in batches of forty."""
    pages: dict[str, str] = {}
    wanted = sorted({row.page for row in rows if row.page})
    for index in range(0, len(wanted), 40):
        data = fetch(pages_url(wanted[index : index + 40]))
        for page in (data.get("query") or {}).get("pages") or []:
            revisions = page.get("revisions") or []
            content = ((revisions[0].get("slots") or {}).get("main") or {}).get("content") if revisions else None
            pages[str(page.get("title"))] = content or ""
        time.sleep(2)
    return pages


def mooncell_years(records: list[dict[str, Any]], now: float) -> range:
    """The years to ask Mooncell about: from the first Chaldea record to today."""
    first = int(min(int(r["openedAt"]) for r in records) - QUERY_MARGIN_SECONDS)
    return range(int(time.strftime("%Y", time.gmtime(first))), int(time.strftime("%Y", time.gmtime(now))) + 1)


def mooncell_rows(payload: dict[str, Any]) -> list[Row]:
    """Banners of Semantic MediaWiki ``ask`` answers, oldest first."""
    rows: list[Row] = []
    for answer in payload if isinstance(payload, list) else [payload]:
        results = (answer.get("query") or {}).get("results") or {}
        for item in results.values() if isinstance(results, dict) else results:
            printout = (item or {}).get("printouts") or {}
            try:
                start = int(printout["SummonStartCN"][0]["timestamp"])
                end = int(printout["SummonEndCN"][0]["timestamp"])
            except (KeyError, IndexError, TypeError, ValueError):
                continue
            titles = printout.get("SummonTitleCN") or [""]
            rows.append(
                Row(
                    start=start,
                    end=end,
                    title=str(titles[0]),
                    servants=tuple(str(s.get("fulltext") or "") for s in printout.get("推荐召唤从者") or []),
                    lucky_bag="t" in (printout.get("SummonLuckybag") or []),
                    page=str(item.get("fulltext") or "") if isinstance(item, dict) else "",
                )
            )
    return sorted({*rows}, key=lambda row: (row.start, row.end, row.title))


def pickups_of(name: str) -> list[str]:
    """Nicknames after the last ``-`` of a Chaldea record's name."""
    _head, sep, tail = name.rpartition("-")
    return [part for part in _PICKUP_SPLIT_RE.split(tail) if part] if sep else []


_STRIP_RE = re.compile(
    r"[\s·・,，.。!！?？\"“”'‘’()（）\[\]【】〔〕《》「」『』～~:：\-—－&/]|推荐召唤|召唤|复刻|每日替换|纪念|活动"
)
"""What is left out when two banner names are compared."""


_BEFORE_PICKUP_RE = re.compile(r"(?P<name>[^\n「」『』]+?)(?:[（(](?P<cls>[^（）()]+)[）)])?推荐召唤(?:[（(【]每日替换[）)】])?$")
_LINE_SERVANT_RE = re.compile(r"^(?P<name>[^&\n（(]+)(?P<notes>(?:[（(][^（）()]*[）)])*)&")
_PAREN_RE = re.compile(r"[（(]")


def named_pickups(game_data: GameData, words: list[str], hinted: str | None) -> list[int]:
    """The one ★5 servant called by the last of ``words``; empty when none or several are."""
    suits = lambda svt_id: hinted is None or game_data.get_servant(svt_id).class_name == hinted
    wanted = [(item.svt_id, normalize_name(item.name)) for item in game_data.servants if item.rarity == 5 and game_data.is_obtainable_servant(item.svt_id)]
    for end in range(len(words), 0, -1):
        phrase = "".join(words[-end:]).strip()
        if len(phrase) < 2:
            continue
        folded = normalize_name(phrase)
        hits = {svt_id for svt_id, name in wanted if name == folded and suits(svt_id)}
        if len(hits) == 1:
            return [hits.pop()]
        if hits:
            return []  # servants share the name and the banner name gives no class
        # the event may be written straight against the name (情人节2024阿蒂拉): the longest
        # servant name the words end with
        tails = [(svt_id, name) for svt_id, name in wanted if len(name) >= 2 and folded.endswith(name) and suits(svt_id)]
        if tails:
            longest = max(len(name) for _svt_id, name in tails)
            best = {svt_id for svt_id, name in tails if len(name) == longest}
            return list(best) if len(best) == 1 else []
    return []


def title_pickups(game_data: GameData, label: str) -> list[int]:
    """The ★5 servants a banner's own name says are on rate-up.

    ``<event> <servant>推荐召唤`` is the game's wording, and ``（class）`` behind the servant
    tells same-named ones apart. A second line of the form ``<servant>（class）&<礼装>``
    is read the same way. A name that names nobody, or leaves several candidates, gives nothing.
    """
    text = unicodedata.normalize("NFKC", str(label or "")).replace("\r", "")
    text = re.sub(r"\n(?=&)", "", text)
    match = _BEFORE_PICKUP_RE.search(text)
    if match:
        cls_key = normalize_class(match.group("cls"))
        hinted = cls_key if cls_key in CLASS_LABELS else None
        other_name = named_pickups(game_data, [match.group("cls")], None) if match.group("cls") and hinted is None else []
        # 「梅柳齐娜（妖精骑士兰斯洛特）」 is one servant written two ways, and the game calls it
        # by the second; the first may be a different servant of its own
        return other_name or named_pickups(game_data, match.group("name").split(" "), hinted)
    for line in text.split("\n")[1:]:
        match = _LINE_SERVANT_RE.match(line.strip())
        if match:
            notes = re.findall(r"[（(]([^（）()]+)[）)]", match.group("notes"))
            hinted = next((klass for klass in map(normalize_class, notes) if klass in CLASS_LABELS), None)
            return named_pickups(game_data, [match.group("name")], hinted)
    return []


class Resolver:
    """Servant names as Atlas Academy spells them in CN; answers are cached per row date."""

    def __init__(self, game_data: GameData) -> None:
        self._game_data = game_data
        self._cache: dict[tuple[str, bool], GameItem | None] = {}

    def __call__(self, name: str, at: int = 0) -> GameItem | None:
        since = SAME_TITLE_SINCE.get(name)
        key = (name, bool(since and at >= since[0]))
        if key not in self._cache:
            wanted = since[1] if since and at >= since[0] else since[2] if since else NAME_ALIASES.get(name, name)
            ssr = _SSR_RE.search(wanted)
            wanted = _SSR_RE.sub("", wanted)
            item = self._game_data.find_item_by_name(wanted, kind="servant")
            if item is not None and ssr:
                # Mooncell marks the ★5 of two same-named servants, e.g. BB(SSR)
                item = next((one for one in self._game_data.candidates_for_name(wanted) if one.rarity == 5), item)
            self._cache[key] = item
        return self._cache[key]


def row_servants(row: Row, resolve: Resolver) -> list[int]:
    """The servants of one Mooncell row, as Atlas Academy's ids."""
    return sorted({item.svt_id for name in row.servants if (item := resolve(name, row.start))})


def build(records: list[dict[str, Any]], rows: list[Row], resolve: Resolver, pages: dict[str, str]) -> tuple[list[Entry], list[str]]:
    """Turn Chaldea's records into supplement entries, with what could not be confirmed."""
    problems: list[str] = []
    row_ids = {row: row_servants(row, resolve) for row in rows}
    confirmed: dict[str, int] = {}
    """Nicknames that Mooncell showed on rate-up beside a record naming them."""
    used: set[Row] = set()
    entries: list[Entry] = []

    for record in records:
        gacha_id, name = int(record.get("id") or 0), str(record.get("name") or "")
        gacha_type = GACHA_TYPES.get(int(record.get("type") or 0), "")
        opened, closed = int(record.get("openedAt") or 0), int(record.get("closedAt") or 0)
        if gacha_type != "stone":
            entries.append(Entry(gacha_id, name, gacha_type, opened, closed, [], "chaldea"))
            continue
        expected: list[tuple[str, int]] = []
        for nick in pickups_of(name):
            item = resolve(NICKNAMES.get(nick, nick))
            if item is None:
                problems.append(f"{gacha_id} {name}: 认不出昵称「{nick}」")
            else:
                expected.append((nick, item.svt_id))
        # rows starting at the record's minute, else any row running at the same time
        same_start = [row for row in rows if row.start == opened and not row.lucky_bag]
        around = same_start or [row for row in rows if row.start < closed and row.end > opened and not row.lucky_bag]
        for nick, svt_id in expected:
            if any(svt_id in row_ids[row] for row in around):
                confirmed.setdefault(nick, svt_id)
        scored = [(sum(1 for _nick, svt_id in expected if svt_id in row_ids[row]), row) for row in around]
        best = max((score for score, _row in scored), default=0)
        hits = [row for score, row in scored if score == best and best > 0]
        row = hits[0] if len(hits) == 1 else None

        if row is not None:
            used.add(row)
            # a row that spans a whole event lists every daily pickup, so only a record that
            # begins and ends with the row takes the whole list; a daily part keeps its own nicknames
            whole_banner = row.start == opened and abs(row.end - closed) <= SAME_WINDOW_SECONDS
            featured = row_ids[row] if whole_banner else [svt_id for _n, svt_id in expected]
            if not whole_banner:
                # the row's page may spell out who was on rate-up on this very day
                spans, missing, _table = rotation(row, pages, resolve)
                that_day = on_rate_up(spans, opened, closed)
                if missing:
                    problems.append(f"{gacha_id} {name}: Mooncell 日替表里解析不了的从者名（已跳过）{sorted(missing)}")
                if that_day and set(that_day) != set(featured):
                    problems.append(f"{gacha_id} {name}: 日替表 {that_day} 与昵称 {featured} 不同，按 Mooncell")
                featured = that_day or featured
        else:
            # no row of its own: a nickname counts only where Mooncell showed it elsewhere
            featured = [confirmed[nick] for nick, svt_id in expected if confirmed.get(nick) == svt_id]
            if len(featured) < len(expected):
                problems.append(f"{gacha_id} {name}: Mooncell 没有确认 {sorted(nick for nick, _s in expected)}")
        if not featured:
            problems.append(f"{gacha_id} {name}: 没有可确认的 UP 名单，未收录")
            continue
        entries.append(
            Entry(gacha_id, name, gacha_type, opened, closed, featured, "chaldea+mooncell" if expected else "chaldea")
        )

    unresolved = sorted({name for row in used for name in row.servants if resolve(name, row.start) is None})
    if unresolved:
        problems.append(f"Mooncell 名单里解析不了的从者名（已跳过）: {unresolved}")
    return entries, problems


CN_TIME = timezone(timedelta(hours=8))
"""The time every 国服 date of Mooncell is written in."""
_POINT_RE = re.compile(r"(?P<mo>\d{1,2})月(?P<day>\d{1,2})日(?:\([^)]*\))?\s*(?P<time>\d{1,2}:\d{2}|维护后|维护前)?")
_RANGE_RE = re.compile(r"^\s*(?P<a>.+?)\s*[～~]\s*(?P<b>.+?)\s*$")
_NAME_RE = re.compile(r"link=\s*([^\|\]\n]+)|\[\[([^\|\]\n]+)|\{\{\s*([^\|\{\}\n]+?)\s*(?:\|[^\{\}]*)?\}\}")
_CE_LINK_RE = re.compile(r"\[\[\s*(?:File|文件)\s*:\s*礼装[^\]]*\]\]")


def moment(point: re.Match, start: int, end: int, default: tuple[int, int]) -> int | None:
    """``M月D日 H:MM`` of a daily table as a timestamp, in the year that lies inside the banner."""
    if point.group("time") == "维护后":
        return start
    if point.group("time") == "维护前":
        return end
    hour, minute = default if point.group("time") is None else (int(x) for x in point.group("time").split(":"))
    first = datetime.fromtimestamp(start, CN_TIME)
    best = None
    for year in (first.year - 1, first.year, first.year + 1):
        try:
            stamp = int(datetime(year, int(point.group("mo")), int(point.group("day")), hour, minute, tzinfo=CN_TIME).timestamp())
        except ValueError:
            continue
        if start - 3 * DAY <= stamp <= end + 3 * DAY and (best is None or abs(stamp - start) < abs(best - start)):
            best = stamp
    return best


def ranges_of(cell: str) -> list[str]:
    """The time ranges of one table cell, one string each: ``A～B``."""
    pieces = [piece.strip() for piece in re.split(r"<br\s*/?>", re.sub(r"\s*\n\s*", " ", cell))]
    out: list[str] = []
    pending = ""
    for piece in pieces:
        if not piece:
            continue
        if pending:
            piece, pending = pending + " " + piece, ""
        if piece.endswith(("～", "~")) or not re.search(r"[～~]", piece):
            pending = piece  # "A～<br/>B", or a date whose time follows after a line break
            continue
        out.append(piece)
    return out + ([pending] if pending else [])


def rotation_spans(wikitext: str, start: int, end: int) -> tuple[list[tuple[int, int, list[str]]], int]:
    """The daily rotation table of a banner page: ``(start, end, servants)`` spans, oldest first.

    The second value counts the lines left out: ones written another way, and dates that do not
    fall inside the 国服 banner at all, i.e. the schedule of another server.
    """
    text = wikitext or ""
    index = text.find("卡池日替情况")
    if index < 0:
        return [], 0
    body = text[index:]
    heading = re.search(r"\n==+[^=\n]", body)
    body = body[: heading.start()] if heading else body
    out: list[tuple[int, int, list[str]]] = []
    dropped = 0
    for block in re.split(r"(?m)^\|-+[ \t]*$", body)[1:]:
        cells = re.split(r"(?m)^\|", block.replace("||", "\n|"))[1:]
        if len(cells) < 2:
            continue
        names: list[str] = []
        for cell in cells[1:]:
            for link, wiki, template in _NAME_RE.findall(_CE_LINK_RE.sub("", cell)):
                name = (link or wiki or template).split("#")[0].strip()
                if name and name not in NOT_SERVANTS and not name.startswith(("文件", "File", "礼装")) and name not in names:
                    names.append(name)
        for line in ranges_of(cells[0]):
            match = _RANGE_RE.match(line.replace("**", "").strip())
            left = _POINT_RE.search(match.group("a")) if match else None
            tail = _POINT_RE.search(match.group("b")) if match else None
            clock = re.search(r"(\d{1,2}):(\d{2})", match.group("b")) if match else None
            first = moment(left, start, end, (0, 0)) if left else None
            second = None
            if match and first is not None:
                if "维护前" in match.group("b"):
                    second = end
                elif tail and tail.group("mo"):
                    second = moment(tail, start, end, (23, 59))
                else:
                    day = datetime.fromtimestamp(first, CN_TIME)
                    hour, minute = (int(x) for x in clock.groups()) if clock else (23, 59)
                    if hour == 24 and minute == 0:
                        second = int((day.replace(hour=0, minute=0) + timedelta(days=1)).timestamp())
                    else:
                        try:
                            second = int(day.replace(hour=hour, minute=minute).timestamp())
                        except ValueError:
                            second = None
            if first is None or second is None or not first < second <= first + 20 * DAY:
                dropped += 1
                continue
            out.append((first, second, names))
    return sorted(out), dropped


def label_names(game_data: GameData, label: str) -> set[int]:
    """The ★5 servants an internal label names outright (``日替（吉尔伽美什）卡池2``)."""
    names = {
        item.svt_id: normalize_name(item.name)
        for item in game_data.servants
        if item.rarity == 5 and game_data.is_obtainable_servant(item.svt_id) and len(item.name) >= 2
    }
    text = normalize_name(label)
    hits = {svt_id for svt_id, name in names.items() if name in text}
    # 阿周那 is part of 阿周那〔Alter〕: where both are in the label, only the longer one is a name of its own
    return {svt_id for svt_id in hits if not any(other != svt_id and names[svt_id] in names[other] for other in hits)}


_WORD_RE = re.compile(r"[\d\s·・,，.。!！?？\"“”'‘’()（）\[\]【】〔〕《》「」『』～~:：\-—－&/|]")


def shares_word(a: str, b: str) -> bool:
    """Whether two names share two letters or hanzi in a row, digits and common words aside."""
    one, other = (_WORD_RE.sub("", _STRIP_RE.sub("", text)) for text in (a, b))
    return len(one) >= 2 and len(other) >= 2 and any(one[index : index + 2] in other for index in range(len(one) - 1))


def alike(a: str, b: str) -> float:
    """How much of the shorter of two banner names the other contains, punctuation aside."""
    one, other = (_STRIP_RE.sub("", unicodedata.normalize("NFKC", text)) for text in (a, b))
    if len(one) > len(other):
        one, other = other, one
    if len(one) < 4:
        return 0.0
    best = 0
    for start in range(len(one)):
        for stop in range(start + best + 1, len(one) + 1):
            if one[start:stop] in other:
                best = stop - start
            else:
                break
    return best / len(one)


def rotation(row: Row, pages: dict[str, str], resolve: Resolver) -> tuple[list[tuple[int, int, list[int]]], set[str], bool]:
    """The daily rotation of ``row``'s page: ``(start, end, servants)`` spans in Atlas Academy's ids,
    the names in it Atlas Academy does not have, and whether the page has such a table at all."""
    wikitext = pages.get(row.page, "")
    spans, _dropped = rotation_spans(wikitext, row.start, row.end)
    out = []
    unknown: set[str] = set()
    for start, end, names in spans:
        ids = set()
        for name in names:
            item = resolve(name, row.start)
            if item is None:
                unknown.add(name)
            else:
                ids.add(item.svt_id)
        if ids:
            out.append((start, end, sorted(ids)))
    return out, unknown, "卡池日替情况" in wikitext


def on_rate_up(spans: list[tuple[int, int, list[int]]], start: int, end: int) -> list[int]:
    """The servants on rate-up at some point of the window ``start`` ~ ``end``."""
    return sorted({svt_id for begin, stop, ids in spans if min(stop, end) - max(begin, start) > 0 for svt_id in ids})


def only(items: list[Any]) -> Any | None:
    return items[0] if len(items) == 1 else None


def complete(game_data: GameData, rows: list[Row], resolve: Resolver, pages: dict[str, str]) -> tuple[list[dict[str, Any]], list[str]]:
    """What the supplement adds to banners Atlas Academy has but gave no pickup list.

    Mooncell decides wherever it has the banner. The row with the banner's window, told from other
    rows of the same minutes by the banner's own name, gives the pickup list; for a banner that is
    one daily part of a longer row, the rotation table on the row's page says who was on rate-up
    during that part. Where neither has the servants, the banner only learns that it is a pickup
    banner. A name Atlas Academy made up itself (``新年卡池0224``) gives way to Mooncell's title.
    Where Mooncell has no row at all, the pickup is read off the banner's own name.
    """
    problems: list[str] = []
    row_ids = {row: row_servants(row, resolve) for row in rows}
    turns = {row: rotation(row, pages, resolve) for row in rows}
    fills: list[dict[str, Any]] = []
    unknown: set[str] = set()
    overridden = 0

    for banner in game_data.banners:
        if banner.gacha_type != "stone" or banner.featured_svt_ids or "剧情" in banner.name:
            continue  # a list of its own, a lucky bag, or one of the ids the story pool had over time
        if banner.closed_at <= banner.opened_at or banner.opened_at > time.time() + DAY:
            continue  # a placeholder with no window of its own
        if banner.gacha_id <= _TUTORIAL_GACHA_MAX_ID:
            continue
        named = title_pickups(game_data, banner.name)
        # the rows with this banner's window, and the longer ones it runs inside
        same = [
            row
            for row in rows
            if not row.lucky_bag
            and abs(row.end - banner.closed_at) <= END_TOLERANCE_SECONDS
            and -SAME_WINDOW_SECONDS <= row.start - banner.opened_at <= START_SLACK_SECONDS
        ]
        inside = [
            row
            for row in rows
            if not row.lucky_bag
            and row not in same
            and row.start - START_SLACK_SECONDS <= banner.opened_at
            and banner.closed_at <= row.end + END_TOLERANCE_SECONDS
        ]
        row = part = None
        # an internal label (``新年卡池0224``) names neither the event nor a servant
        labelled = "推荐召唤" not in banner.name and not named
        if named:
            # the banner's name says who is on rate-up: the row listing them is its row
            row = only([r for r in same if set(named) <= set(row_ids[r])]) or only([r for r in inside if set(named) <= set(row_ids[r])])
        if row is None and not labelled:
            # a real title: the row most like it
            row = only([r for r in same if alike(banner.name, r.title) >= ALIKE])
            part = only([r for r in inside if alike(banner.name, r.title) >= ALIKE])
        elif row is None:
            # an internal label: the one row with this window, else the one event it can be a daily
            # part of. Several events often run side by side and the label rarely says which one
            # it belongs to, so anything less than one certain row is left alone: the one row
            # found around it, or the only one that lists a servant the label names
            row = only(same)
            mentioned = label_names(game_data, banner.name)
            part = (
                only([r for r in inside if mentioned & set(row_ids[r])])
                or only([r for r in inside if shares_word(banner.name, r.title)])
                or only(inside)
            )
        chosen = row if row is not None else part
        # who was on rate-up while this banner ran, according to the row's page
        rate_up: list[int] = []
        if chosen is not None:
            spans, missing, table = turns[chosen]
            unknown |= missing | {name for name in chosen.servants if resolve(name, chosen.start) is None}
            rate_up = on_rate_up(spans, banner.opened_at, banner.closed_at)
            if row is not None:
                rate_up = rate_up or row_ids[row]  # the banner as a whole: the row's one list
            elif not table and sum(resolve(name, chosen.start) is not None and resolve(name, chosen.start).rarity == 5 for name in chosen.servants) == 1:
                # a daily part of a banner that has but one ★5 to rate up: every day is the same
                rate_up = row_ids[chosen]
            elif not rate_up and named:
                # the page says nothing of this day; the game's own name for the banner does
                rate_up = named
        title = chosen.title if labelled and chosen is not None else ""
        if named and rate_up and not set(named) <= set(rate_up):
            overridden += 1  # the banner's own name and Mooncell's rotation disagree: Mooncell wins
        if rate_up:
            fills.append({"id": banner.gacha_id, "feat": rate_up, "title": title, "src": "mooncell" if chosen is not None else "title"})
        elif chosen is not None:
            fills.append({"id": banner.gacha_id, "pickup": True, "title": title, "src": "mooncell"})
        elif same or inside:
            # several banners opened at the same minute and the label does not say which this is
            fills.append({"id": banner.gacha_id, "pickup": True, "title": "", "src": "mooncell"})
        elif named:
            fills.append({"id": banner.gacha_id, "feat": named, "src": "title"})
        else:
            problems.append(f"{banner.gacha_id} {banner.name!r}: 对不上 Mooncell 的行")
    if unknown:
        problems.append(f"Mooncell 名单里解析不了的从者名（已跳过）: {sorted(unknown)}")
    if overridden:
        problems.append(f"{overridden} 个卡池的名字与 Mooncell 的日替表不一致，按 Mooncell")
    return sorted(fills, key=lambda fill: fill["id"]), problems


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--from-dir", default="", help="read mstGachaCNExtra.json, mooncell_summon.json and mooncell_pages.json from DIR")
    args = parser.parse_args()

    if args.from_dir:
        source_dir = Path(args.from_dir)
        print(f"读取 {source_dir / 'mstGachaCNExtra.json'}")
        records = json.loads((source_dir / "mstGachaCNExtra.json").read_text(encoding="utf-8"))
        print(f"读取 {source_dir / 'mooncell_summon.json'}")
        mooncell: Any = json.loads((source_dir / "mooncell_summon.json").read_text(encoding="utf-8"))
        pages: dict[str, str] = {}
        if (source_dir / "mooncell_pages.json").exists():
            print(f"读取 {source_dir / 'mooncell_pages.json'}")
            pages = json.loads((source_dir / "mooncell_pages.json").read_text(encoding="utf-8"))
    else:
        print(f"下载 {CHALDEA_URL}")
        records = fetch(CHALDEA_URL)
        years = mooncell_years(records, time.time())
        print(f"下载 Mooncell {years.start}–{years.stop - 1} 年的卡池")
        mooncell = [fetch(mooncell_url(year)) for year in years]
    rows = mooncell_rows(mooncell)
    if not args.from_dir:
        print("下载 Mooncell 的卡池页面")
        pages = fetch_pages(rows)
    game_data = GameData(json.loads((ROOT / "resources" / "gamedata" / "gamedata_CN.json").read_text(encoding="utf-8")))

    entries, problems = build(records, rows, Resolver(game_data), pages)
    kept: list[Entry] = []
    seen: set[int] = set()
    for entry in sorted(entries, key=lambda e: (e.opened_at, e.gacha_id)):
        if entry.gacha_id in seen:
            problems.append(f"{entry.gacha_id} {entry.name}: 重复的 ID，只保留第一条")
            continue
        if game_data.banner_by_id(entry.gacha_id) is not None:
            problems.append(f"{entry.gacha_id} {entry.name}: Atlas Academy 已有，跳过")
            continue
        seen.add(entry.gacha_id)
        kept.append(entry)
    fills, fill_problems = complete(game_data, rows, Resolver(game_data), pages)
    problems += fill_problems

    payload = {
        "version": EXTRA_VERSION,
        "region": game_data.region,
        "sources": [
            {"name": "Chaldea", "url": CHALDEA_URL, "license": "AGPL-3.0 for the Chaldea app; the data repository declares none"},
            {"name": "Mooncell", "url": MOONCELL_PAGE, "license": "CC BY-NC-SA 4.0"},
        ],
        "gachas": [
            {"id": e.gacha_id, "name": e.name, "type": e.gacha_type, "open": e.opened_at, "close": e.closed_at, "feat": e.featured, "src": e.source}
            for e in kept
        ],
        "filled": fills,
    }
    TARGET.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")

    fmt = lambda stamp: time.strftime("%Y-%m-%d", time.localtime(stamp))
    print(f"Chaldea 记录 {len(records)} 条，Mooncell 行 {len(rows)} 条")
    print(f"收录 {len(kept)} 条（推荐召唤 {sum(1 for e in kept if e.gacha_type == 'stone')}，福袋 {sum(1 for e in kept if e.gacha_type == 'chargeStone')}）")
    if kept:
        print(f"开放时间 {fmt(kept[0].opened_at)} ~ {fmt(max(e.closed_at for e in kept))}，UP 名单经 Mooncell 核对 {sum(1 for e in kept if e.source == 'chaldea+mooncell')} 条")
    listed = [fill for fill in fills if fill.get("feat")]
    print(
        f"补全 Atlas Academy 已有的卡池 {len(fills)} 条："
        f"名单来自名字 {sum(1 for f in listed if f['src'] == 'title')}，"
        f"来自 Mooncell {sum(1 for f in listed if f['src'] == 'mooncell')}，"
        f"只标为推荐召唤 {len(fills) - len(listed)}；换用 Mooncell 标题 {sum(1 for f in fills if f.get('title'))}"
    )
    for problem in problems:
        print(f"  [注意] {problem}")
    print(f"已写入 {TARGET} ({TARGET.stat().st_size} 字节)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
