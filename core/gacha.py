"""Gacha record model plus import/export parsers for FGO summons.

Every imported record is normalized to one shape so that hand-written text, pasted
JSON and this plugin's own exports all merge into the same de-duplicated history.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from io import StringIO
from typing import Any

from .gamedata import (
    CLASS_LABELS,
    GameData,
    GameItem,
    normalize_class,
    normalize_name,
    split_class_suffix,
)

EXPORT_FORMAT = "astrbot_plugin_chaldea.gacha"
EXPORT_VERSION = 1

KIND_SERVANT = "servant"
KIND_EQUIP = "equip"
KIND_OTHER = "other"

DEFAULT_TZ_OFFSET = 8
"""Beijing time, assumed for hand-written timestamps that carry no zone."""

MAX_IMPORT_RECORDS = 20000
MAX_IMPORT_ERRORS = 8

DRAW_LOG_TABLES: tuple[str, ...] = ("userGachaDrawLog", "userGachaDrawLogs")
"""The game's summon log (one row per summon: ``gachaId``, ``idx``, ``drawAt``), without results."""

DRAW_HISTORY_TABLES: tuple[str, ...] = ("userGachaDrawHistory",)
"""The in-game 召唤履历, returned by the ``gacha/drawHistory`` request.

One row per item obtained in a summon: ``gachaId``, ``giftType``, ``objectId``, ``num`` (copies),
``createdAt``.
"""

MAX_COPIES_PER_ROW = 200

RECORD_FIELDS: tuple[str, ...] = (
    "ts",
    "name",
    "rarity",
    "kind",
    "svt_id",
    "class_name",
    "banner_id",
    "is_new",
    "time_exact",
    "source",
    "n",
)


@dataclass
class ImportResult:
    """Normalized records plus human-readable problems from one import."""

    records: list[dict[str, Any]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    unresolved: int = 0
    untimed: int = 0
    skipped: int = 0
    friend_point: int = 0


# ── field aliases for foreign JSON exports ─────────────────────────────────

_TS_KEYS = (
    "ts", "time", "timestamp", "datetime", "createdat", "created", "date",
    "summonedat", "pulledat", "pulltime", "drawtime", "drawat", "gachatime",
)
_NAME_KEYS = (
    "name", "svtname", "itemname", "charname", "servantname", "cename", "title",
    "cnname", "namecn", "nametc",
)
_RARITY_KEYS = ("rarity", "star", "stars", "rare", "rank")
_KIND_KEYS = ("kind", "type", "category", "itemtype", "svttype")
_ID_KEYS = ("svtid", "objectid", "objid", "itemid", "charid", "cardid", "id")
_CLASS_KEYS = ("classname", "cls", "class", "classtype")
_BANNER_KEYS = (
    "gachaid", "bannerid", "gachano", "poolid", "banner", "gacha", "pool",
    "gachaname", "bannername", "poolname",
)
_NEW_KEYS = ("isnew", "new", "isfirst", "firsttime", "first")
_LIST_KEYS = (
    "records", "list", "data", "gacha", "history", "items", "results",
    "summons", "pulls", "log", "cards", "res", "gachas", "gachalist",
)
_NESTED_LIST_KEYS = ("items", "list", "records", "results", "pulls", "cards", "res", "detail")

_KIND_WORDS: dict[str, str] = {
    "servant": KIND_SERVANT,
    "svt": KIND_SERVANT,
    "char": KIND_SERVANT,
    "hero": KIND_SERVANT,
    "从者": KIND_SERVANT,
    "英灵": KIND_SERVANT,
    "equip": KIND_EQUIP,
    "ce": KIND_EQUIP,
    "craft": KIND_EQUIP,
    "craftessence": KIND_EQUIP,
    "item": KIND_EQUIP,
    "礼装": KIND_EQUIP,
    "概念礼装": KIND_EQUIP,
    "other": KIND_OTHER,
}

_STAR_GLYPHS = "★☆⋆✦✧✶✷✸✹"
_COUNT_TOKEN_RE = re.compile(r"^(?:[xX×*＊](\d{1,3})|(\d{1,3})(?:个|個|张|張|次))$")


def _norm_keys(raw: dict[str, Any]) -> dict[str, Any]:
    """Map raw keys to ``[a-z0-9]`` (CJK kept) so ``svt_id`` / ``svtId`` both match."""
    return {
        re.sub(r"[^a-z0-9\u4e00-\u9fff]", "", str(key).casefold()): value
        for key, value in raw.items()
    }


def _pick(mapping: dict[str, Any], aliases: tuple[str, ...]) -> Any:
    for alias in aliases:
        value = mapping.get(alias)
        if value is not None and value != "":
            return value
    return None


def _is_blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


# ── scalar parsing ─────────────────────────────────────────────────────────

_TS_FULL_RE = re.compile(
    r"^(?P<y>\d{4})[-/.年](?P<mo>\d{1,2})[-/.月](?P<d>\d{1,2})日?"
    r"(?:[ T]*(?P<h>\d{1,2})[:：点](?P<mi>\d{2})(?:[:：](?P<s>\d{2}))?分?)?$"
)
_TS_SHORT_RE = re.compile(
    r"^(?P<mo>\d{1,2})[-/.月](?P<d>\d{1,2})日?"
    r"(?:[ T]*(?P<h>\d{1,2})[:：](?P<mi>\d{2})(?:[:：](?P<s>\d{2}))?)?$"
)
_COMPACT_DATE_RE = re.compile(r"^(\d{4})(\d{2})(\d{2})(?!\d)")


def parse_timestamp(
    value: Any,
    *,
    now: int | None = None,
    tz_offset: int = DEFAULT_TZ_OFFSET,
    default: int | None = None,
) -> tuple[int, bool]:
    """Return ``(unix_seconds, exact)``; ``exact`` is False for day-only or defaulted times."""
    fallback = int(time.time()) if now is None else int(now)
    resolved_default = fallback if default is None else int(default)
    if _is_blank(value) or isinstance(value, bool):
        return resolved_default, False
    if isinstance(value, (int, float)):
        return _epoch_number(float(value), fallback=resolved_default)
    text = str(value).strip()
    if re.fullmatch(r"\d{9,16}", text):
        return _epoch_number(float(text), fallback=resolved_default)

    tzinfo = timezone(timedelta(hours=tz_offset))
    text = _COMPACT_DATE_RE.sub(r"\1-\2-\3", text)
    match = _TS_FULL_RE.match(text) or _TS_SHORT_RE.match(text)
    if match is not None:
        groups = match.groupdict()
        try:
            year = int(groups.get("y") or 0)
            if not year:
                year = datetime.fromtimestamp(fallback, tzinfo).year
            has_time = groups.get("h") is not None
            moment = datetime(
                year,
                int(groups["mo"]),
                int(groups["d"]),
                int(groups.get("h") or 12),
                int(groups.get("mi") or 0),
                int(groups.get("s") or 0),
            )
            stamp = int(moment.replace(tzinfo=tzinfo).timestamp())
            if not groups.get("y") and stamp > fallback + 86400:
                earlier = moment.replace(year=year - 1)
                stamp = int(earlier.replace(tzinfo=tzinfo).timestamp())
        except ValueError:
            return resolved_default, False
        return stamp, has_time

    try:
        stamp = int(datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp())
    except ValueError:
        return resolved_default, False
    return stamp, True


def _epoch_number(value: float, *, fallback: int) -> tuple[int, bool]:
    """Intercept epoch values given in seconds, milliseconds, microseconds or nanoseconds."""
    if not math.isfinite(value) or value <= 0:
        return fallback, False
    if value >= 1e17:
        value /= 1e9
    elif value >= 1e14:
        value /= 1e6
    elif value >= 1e11:
        value /= 1e3
    return (int(value), True) if value < 253402300800 else (fallback, False)


def parse_rarity(value: Any) -> int | None:
    """Read a rarity from ``5``, ``"★5"``, ``"5星"``, ``"SSR"`` and similar spellings."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value) if float(value).is_integer() and 0 <= value <= 5 else None
    text = str(value or "").strip()
    if not text:
        return None
    match = re.search(
        rf"(?:(\d)\s*[{_STAR_GLYPHS}]|[{_STAR_GLYPHS}]\s*(\d)|(?<!\d)(\d)\s*(?:星|star|s\b))",
        text.casefold(),
    )
    if match:
        return int(match.group(1) or match.group(2) or match.group(3))
    stars = re.findall(f"[{_STAR_GLYPHS}]", text)
    if stars:
        return min(5, len(stars))
    lowered = text.casefold()
    match = re.fullmatch(r"(五星|四星|三星|二星|一星)", lowered)
    if match:
        return "一二三四五".index(match.group(1)[0]) + 1
    match = re.fullmatch(r"(ssr|sr|r|uc|c)(?![a-z])", lowered)
    if match:
        return {"ssr": 5, "sr": 4, "r": 3, "uc": 2, "c": 1}[match.group(1)]
    return int(lowered) if lowered.isdecimal() and len(lowered) == 1 else None


def parse_kind(value: Any) -> str:
    """Map ``servant`` / ``ce`` / ``礼装`` style words to a record kind."""
    text = re.sub(r"[\s_\-]", "", str(value or "")).casefold()
    return _KIND_WORDS.get(text, "")


# ── item resolution ────────────────────────────────────────────────────────


@dataclass(frozen=True)
class ResolvedItem:
    """Outcome of matching a record's name/id against the game data."""

    kind: str
    name: str
    rarity: int
    svt_id: int = 0
    class_name: str = ""
    face: str = ""
    matched: bool = False

    @property
    def is_servant(self) -> bool:
        return self.kind == KIND_SERVANT


def resolve_item(
    game_data: GameData,
    *,
    name: Any = "",
    rarity: int | None = None,
    class_name: Any = "",
    svt_id: int = 0,
    kind: str = "",
    ts: int = 0,
    banner_id: int = 0,
) -> ResolvedItem:
    """Resolve one pulled item, using class and banners to tell same-name servants apart."""
    wanted_kind = kind if kind in (KIND_SERVANT, KIND_EQUIP) else ""
    text_name = str(name or "").strip()
    base, suffix_class = split_class_suffix(text_name)
    wanted_class = normalize_class(class_name) or suffix_class

    item = _item_by_id(game_data, svt_id, wanted_kind)
    if item is None and text_name:
        # the full name is passed on purpose: real names may end with a class word
        item = _item_by_name(game_data, text_name, rarity, wanted_class, wanted_kind, ts, banner_id)

    if item is not None:
        return ResolvedItem(
            kind=item.kind,
            name=item.display_name or item.name,
            rarity=item.rarity,
            svt_id=item.svt_id,
            class_name=item.class_name,
            face=item.face,
            matched=True,
        )
    fallback_kind = wanted_kind or _guess_kind(game_data, base)
    return ResolvedItem(
        kind=fallback_kind,
        name=str(name or "").strip() or base,
        rarity=rarity if rarity is not None else 0,
        svt_id=svt_id if fallback_kind else 0,
        class_name=wanted_class,
        matched=False,
    )


def _item_by_id(game_data: GameData, svt_id: int, wanted_kind: str) -> GameItem | None:
    if not svt_id:
        return None
    servant = game_data.get_servant(svt_id)
    if (
        servant is not None
        and wanted_kind != KIND_EQUIP
        and game_data.is_obtainable_servant(svt_id)
    ):
        return servant
    if wanted_kind != KIND_SERVANT:
        return game_data.get_equip(svt_id)
    return None


def _item_by_name(
    game_data: GameData,
    base: str,
    rarity: int | None,
    wanted_class: str,
    wanted_kind: str,
    ts: int,
    banner_id: int = 0,
) -> GameItem | None:
    if wanted_class:
        found = game_data.find_item_by_name(
            base, rarity=rarity, class_name=wanted_class, kind=wanted_kind
        )
        if found is None and rarity is not None:
            found = game_data.find_item_by_name(base, class_name=wanted_class, kind=wanted_kind)
        return found
    candidates = game_data.candidates_for_name(base, rarity=rarity)
    if not candidates and rarity is not None:
        candidates = game_data.candidates_for_name(base)
    if wanted_kind:
        candidates = [entry for entry in candidates if entry.kind == wanted_kind]
    if len(candidates) == 1:
        return candidates[0]
    if len(candidates) > 1:
        if banner_id:
            banners = [b for b in (game_data.banner_by_id(banner_id),) if b is not None]
        elif ts:
            banners = game_data.banners_open_at(ts)
        else:
            banners = []
        featured = {svt_id for banner in banners for svt_id in banner.featured_svt_ids}
        hits = [entry for entry in candidates if entry.svt_id in featured]
        if len(hits) == 1:
            return hits[0]
    return None


def _guess_kind(game_data: GameData, name: str) -> str:
    if not name:
        return KIND_OTHER
    if game_data.search_servants(name, limit=1):
        return KIND_SERVANT
    if game_data.search_equips(name, limit=1):
        return KIND_EQUIP
    return KIND_OTHER


# ── normalization ──────────────────────────────────────────────────────────


def normalize_record(
    raw: dict[str, Any],
    game_data: GameData,
    *,
    now: int,
    source: str = "",
    default_ts: int | None = None,
    banner_id: int = 0,
    tz_offset: int = DEFAULT_TZ_OFFSET,
) -> dict[str, Any] | None:
    """Turn one raw record (any supported field naming) into the canonical record shape."""
    data = _norm_keys(raw)
    name = _pick(data, _NAME_KEYS)
    raw_id = _pick(data, _ID_KEYS)
    try:
        svt_id = 0 if isinstance(raw_id, bool) else int(raw_id)
    except (TypeError, ValueError):
        svt_id = 0
    if _is_blank(name) and not svt_id:
        # Unknown export layout: fall back to any other integer field naming a known item.
        svt_id = _guess_svt_id(data, game_data)
    if _is_blank(name) and not svt_id:
        return None

    ts, exact = parse_timestamp(
        _pick(data, _TS_KEYS), now=now, tz_offset=tz_offset, default=default_ts
    )
    rarity = parse_rarity(_pick(data, _RARITY_KEYS))
    class_name = _pick(data, _CLASS_KEYS)
    class_text = "" if isinstance(class_name, (int, float)) or class_name is None else str(class_name)
    if class_text.isdigit():
        class_text = ""
    resolved = resolve_item(
        game_data,
        name=name or "",
        rarity=rarity,
        class_name=class_text,
        svt_id=svt_id,
        kind=parse_kind(_pick(data, _KIND_KEYS)),
        ts=ts,
        banner_id=int(banner_id or 0),
    )
    if resolved.matched:
        rarity = resolved.rarity
    elif rarity is None:
        rarity = resolved.rarity

    raw_new = _pick(data, _NEW_KEYS)
    if isinstance(raw_new, bool):
        is_new: bool | None = raw_new
    elif _is_blank(raw_new):
        is_new = None
    else:
        is_new = str(raw_new).strip().casefold() in ("1", "true", "yes", "y", "新")

    return {
        "ts": int(ts),
        "name": resolved.name,
        "rarity": int(rarity or 0),
        "kind": resolved.kind,
        "svt_id": int(resolved.svt_id),
        "class_name": resolved.class_name,
        "banner_id": int(banner_id or 0),
        "is_new": is_new,
        "time_exact": bool(exact) and data.get("timeexact") is not False,
        "source": source,
    }


_NON_ITEM_KEYS: frozenset[str] = frozenset(
    {
        "gachaid", "idx", "drawat", "userid", "createdat", "updatedat", "num", "isnew",
        "rarity", "star", "stars", "limitcount", "exceedcount", "flag", "status", "type", "kind",
    }
)
"""Row fields that are never the summoned item, skipped by :func:`_guess_svt_id`."""


def _guess_svt_id(data: dict[str, Any], game_data: GameData) -> int:
    """Last resort when no known id field is present: another integer field that names a known servant or CE.

    Only ``gachaId`` / ``idx`` / ``drawAt`` are confirmed for the game's draw-log table;
    this lets records import even if the item field is named differently.
    """
    for key, value in data.items():
        if key in _NON_ITEM_KEYS or isinstance(value, bool) or not isinstance(value, int):
            continue
        if game_data.get_servant(value) is not None or game_data.get_equip(value) is not None:
            return value
    return 0


def record_identity(record: dict[str, Any]) -> str:
    """Everything that makes two pulls distinguishable except their order in a batch."""
    svt_id = int(record.get("svt_id") or 0)
    item = str(svt_id) if svt_id else str(record.get("name") or "").casefold()
    return "|".join(
        (
            str(int(record.get("ts") or 0)),
            str(record.get("kind") or ""),
            str(int(record.get("rarity") or 0)),
            item,
        )
    )


def record_dedup_key(record: dict[str, Any]) -> str:
    """Stable key for one pull: what was pulled, when, and where in its summon session."""
    return f"{record_digest(record)}:{batch_key(record)[1]}:{int(record.get('n') or 0)}"


def record_digest(record: dict[str, Any]) -> str:
    """Hash of :func:`record_identity`, i.e. of everything but the position in the session."""
    return hashlib.sha1(record_identity(record).encode("utf-8")).hexdigest()[:16]


def batch_key(record: dict[str, Any]) -> tuple[int, int]:
    """The summon session a pull belongs to: one second on one banner."""
    try:
        ts = int(record.get("ts") or 0)
    except (TypeError, ValueError):
        ts = 0
    try:
        banner_id = int(record.get("banner_id") or 0)
    except (TypeError, ValueError):
        banner_id = 0
    return (ts, banner_id)


def loose_identity(record: dict[str, Any]) -> tuple[Any, ...]:
    """Second, kind, rarity and base name, ignoring whether the item was resolved to an id.

    Lets a record imported before game data resolved it merge with the same pull
    imported later with an ``svt_id``.
    """
    base, _ = split_class_suffix(record.get("name"))
    return (
        int(record.get("ts") or 0),
        str(record.get("kind") or ""),
        int(record.get("rarity") or 0),
        normalize_name(base),
    )


def assign_occurrences(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Fill ``n`` with each pull's position inside its summon session, in input order.

    Input order is the order the cards were drawn in: line order for typed records, the
    game's ``idx`` for 召唤履历 rows. All cards of a multi share one timestamp, so this
    position is the only thing that tells the analysis in which order they came out.
    """
    seen: dict[tuple[int, int], int] = {}
    for record in records:
        key = batch_key(record)
        record["n"] = seen.get(key, 0)
        seen[key] = record["n"] + 1
    return records


def carries_positions(records: list[dict[str, Any]]) -> set[int]:
    """``id()`` of the records whose session order is real (not the all-zero legacy layout).

    Real positions are the numbers 0..k-1, each once. In the layout written before positions
    were kept, ``n`` only told repeated copies of one item apart (0, 0, …, 1), which is not
    such a sequence except for a pair; such a batch must not overwrite stored positions.
    """
    batches: dict[tuple[int, int], list[dict[str, Any]]] = {}
    for record in records:
        batches.setdefault(batch_key(record), []).append(record)
    trusted: set[int] = set()
    for batch in batches.values():
        if len(batch) < 2:
            continue
        try:
            positions = sorted(int(record.get("n") or 0) for record in batch)
        except (TypeError, ValueError):
            continue
        if positions == list(range(len(batch))):
            trusted.update(id(record) for record in batch)
    return trusted


# ── text import ────────────────────────────────────────────────────────────

_LINE_BANNER_RE = re.compile(r"(?:卡池|pool|gacha)\s*[=:#：]\s*(\d{3,})|[@＠#＃](\d{3,})", re.I)
_LINE_TIME_RE = re.compile(
    r"^(?P<d>\d{4}[-/.]\d{1,2}[-/.]\d{1,2}|\d{1,2}[-/.]\d{1,2})"
    r"(?:[ \t]+(?P<t>\d{1,2}:\d{2}(?::\d{2})?))?(?:[ \t]+|$)"
)
_LINE_NAME_LEADING_STARS_RE = re.compile(rf"^[{_STAR_GLYPHS}]+")
_LINE_QUOTES = "\"'“”‘’「」『』《》"
_LINE_BRACKETS = "[]()（）〔〕【】"


def _clean_lines(text: str) -> Iterator[tuple[int, str]]:
    """Drop code-fence markers, blank and comment lines, keeping original line numbers."""
    for lineno, raw in enumerate(StringIO(text, newline=None), 1):
        line = raw.replace("\u200b", "").replace("\ufeff", "").strip()
        if line.startswith("```"):
            continue
        if not line or line.startswith(("#", "//")):
            continue
        yield lineno, line


def _line_rarity(token: str) -> int | None:
    if re.fullmatch(rf"[{_STAR_GLYPHS}]{{1,5}}|\d\s*[{_STAR_GLYPHS}]|[{_STAR_GLYPHS}]\s*\d|\d\s*星", token, re.I):
        return parse_rarity(token)
    lowered = token.casefold()
    if lowered in ("五星", "四星", "三星", "二星", "一星", "ssr", "sr", "r", "uc", "c"):
        return parse_rarity(lowered)
    return None


def _line_class(token: str) -> str:
    """Return a class key when the token is ``[Caster]`` / ``（魔术师）`` / ``Lancer``."""
    inner = token.strip(_LINE_BRACKETS)
    class_name = normalize_class(inner)
    return class_name if class_name in CLASS_LABELS else ""


def parse_record_lines(
    text: str,
    game_data: GameData,
    *,
    now: int,
    source: str = "text",
    tz_offset: int = DEFAULT_TZ_OFFSET,
) -> ImportResult:
    """Parse hand-written lines such as ``2026-11-24 21:30 ★5 阿尔托莉雅·卡斯特``.

    A time or ``@卡池ID`` written on one line stays in effect for the lines after it,
    so a whole ten-pull only needs its timestamp once. A trailing ``x3`` repeats an item.
    """
    result = ImportResult()
    sticky_ts: int | None = None
    sticky_exact = False
    sticky_banner = 0
    lineno = 0
    for lineno, line in _clean_lines(text):
        if len(result.records) >= MAX_IMPORT_RECORDS:
            _truncated(result)
            break
        if len(line) > 4096:
            result.skipped += 1
            _append_error(result, f"第 {lineno} 行过长，已跳过。")
            continue
        body = line
        banner_match = _LINE_BANNER_RE.search(body)
        if banner_match:
            sticky_banner = int(banner_match.group(1) or banner_match.group(2))
            body = (body[: banner_match.start()] + " " + body[banner_match.end():]).strip()

        ts, exact = sticky_ts, sticky_exact
        time_match = _LINE_TIME_RE.match(body)
        if time_match:
            ts, exact = parse_timestamp(
                " ".join(part for part in time_match.groups() if part),
                now=now,
                tz_offset=tz_offset,
            )
            sticky_ts, sticky_exact = ts, exact
            body = body[time_match.end():].strip()

        tokens = body.split()
        markers: dict[str, Any] = {"rarity": None, "kind": "", "className": "", "isNew": None}
        count = 1
        while len(tokens) > 1:
            last = tokens[-1]
            count_match = _COUNT_TOKEN_RE.match(last)
            if count_match:
                count = int(count_match.group(1) or count_match.group(2))
            elif last.casefold() in ("new",) or last in ("新",):
                markers["isNew"] = True
            else:
                break
            tokens.pop()
        while tokens:
            token = tokens[0]
            rarity = _line_rarity(token)
            kind = parse_kind(token)
            class_name = _line_class(token)
            if rarity is not None:
                markers["rarity"] = rarity
            elif kind:
                markers["kind"] = kind
            elif class_name:
                markers["className"] = class_name
            elif token.casefold() in ("new",) or token in ("新",):
                markers["isNew"] = True
            else:
                break
            tokens.pop(0)

        name = " ".join(tokens).strip()
        leading = _LINE_NAME_LEADING_STARS_RE.match(name)
        if leading:
            markers["rarity"] = len(leading.group(0))
            name = name[leading.end():]
        name = name.strip().strip(_LINE_QUOTES).strip()
        if not name:
            continue

        record = normalize_record(
            markers | {"name": name, "ts": ts},
            game_data,
            now=now,
            source=source,
            default_ts=now,
            banner_id=sticky_banner,
            tz_offset=tz_offset,
        )
        if record is None:
            result.skipped += 1
            _append_error(result, f"第 {lineno} 行无法识别：{line[:40]}")
            continue
        if not exact or ts is None:
            record["time_exact"] = False
        copies = max(1, min(count, 100))
        room = MAX_IMPORT_RECORDS - len(result.records)
        result.records.extend(dict(record) for _ in range(min(copies, room)))
        if copies > room:
            _truncated(result)
            break

    if not lineno:
        result.errors.append("没有可解析的记录行。")
    result.untimed = sum(not r["time_exact"] for r in result.records)
    assign_occurrences(result.records)
    result.unresolved = sum(1 for record in result.records if not record["svt_id"])
    return result


# ── JSON import / export ───────────────────────────────────────────────────


def parse_import_payload(
    data: Any,
    game_data: GameData,
    *,
    now: int,
    source: str = "json",
    tz_offset: int = DEFAULT_TZ_OFFSET,
) -> ImportResult:
    """Normalize a JSON payload: a list, a wrapper object, nested groups or a game summon history."""
    result = ImportResult()
    history = extract_draw_history_rows(data)
    if history is not None:
        return _import_draw_history(history, game_data, now=now, source=source, tz_offset=tz_offset)
    draw_log = extract_draw_log_rows(data)
    items = draw_log if draw_log is not None else _extract_items(data)
    if not items:
        result.errors.append("没有找到抽卡记录。")
        return result
    for index, item in enumerate(_flatten_groups(items, game_data), 1):
        room = MAX_IMPORT_RECORDS - len(result.records)
        if room <= 0 or index > MAX_IMPORT_RECORDS:
            _truncated(result)
            break
        if isinstance(item, str):
            line = " ".join(item.split())
            if not line:
                continue
            line_result = parse_record_lines(
                line, game_data, now=now, source=source, tz_offset=tz_offset
            )
            if line_result.records:
                kept = line_result.records[:room]
                result.records.extend(kept)
                result.untimed += sum(not r["time_exact"] for r in kept)
                if len(line_result.records) > room or line_result.errors:
                    _truncated(result)
                    break
            else:
                result.skipped += 1
                _append_error(result, f"第 {index} 条无法识别：{line[:30]}")
            continue
        if not isinstance(item, dict):
            result.skipped += 1
            _append_error(result, f"第 {index} 条不是记录对象：{str(item)[:30]}")
            continue
        banner_id = _banner_from_item(item, game_data)
        banner = game_data.banner_by_id(banner_id)
        if banner is not None and banner.gacha_type == "friendPoint":
            result.friend_point += 1
            continue
        record = normalize_record(
            item,
            game_data,
            now=now,
            source=source if draw_log is None else f"{source}:drawlog",
            default_ts=now,
            banner_id=banner_id,
            tz_offset=tz_offset,
        )
        if record is None:
            result.skipped += 1
            if draw_log is None:
                _append_error(result, f"第 {index} 条缺少名称或 ID")
            continue
        if not record["time_exact"]:
            result.untimed += 1
        result.records.append(record)

    if draw_log is not None and not result.records:
        result.errors.insert(
            0,
            "抓包文件里的 userGachaDrawLog 只记录了召唤的时间和卡池，没有抽到的内容。"
            "请改为导出游戏内「召唤履历」的响应（gacha/drawHistory，包含 userGachaDrawHistory 表）。",
        )
    assign_occurrences(result.records)
    result.unresolved = sum(1 for record in result.records if not record["svt_id"])
    return result


def _table_rows(data: Any, tables: tuple[str, ...]) -> list[dict[str, Any]] | None:
    """Rows of the first ``tables`` entry found in a login / gacha-history response; ``None`` if absent."""
    if not isinstance(data, dict):
        return None
    for base in (("cache", "replaced"), ("cache", "updated"), ("replaced",), ("updated",), ()):
        node: Any = data
        for key in base:
            node = node.get(key) if isinstance(node, dict) else None
        if not isinstance(node, dict):
            continue
        for table in tables:
            rows = node.get(table)
            if isinstance(rows, list) and any(isinstance(row, dict) for row in rows):
                return [row for row in rows if isinstance(row, dict)]
    return None


def extract_draw_log_rows(data: Any) -> list[dict[str, Any]] | None:
    """Rows of the game's summon log (``userGachaDrawLog``), sorted by time and position.

    The table records that and when a summon happened; it carries no results unless a
    future layout adds them, so rows without an item cannot become records.
    """
    rows = _table_rows(data, DRAW_LOG_TABLES)
    if rows is None:
        return None
    rows.sort(key=lambda row: (_int_of(row.get("drawAt")), _int_of(row.get("idx"))))
    return rows


def _history_order(row: dict[str, Any]) -> tuple[int, int]:
    """Oldest session first, then the game's own order inside it (``idx``)."""
    return (_int_of(row.get("createdAt")), _int_of(row.get("idx")))


def extract_draw_history_rows(data: Any) -> list[dict[str, Any]] | None:
    """Rows of the in-game 召唤履历 (``userGachaDrawHistory``) in the order the game shows them.

    The game lists a banner's history sorted by ``idx``; the rows of one summon share a
    ``createdAt``, so sorting by time first and ``idx`` second keeps sessions in
    chronological order and the cards of a multi in draw order. Rows without ``idx`` keep
    the order the server sent.
    """
    rows = _table_rows(data, DRAW_HISTORY_TABLES)
    if rows is None:
        return None
    rows.sort(key=_history_order)
    return rows


def _import_draw_history(
    rows: list[dict[str, Any]],
    game_data: GameData,
    *,
    now: int,
    source: str,
    tz_offset: int,
) -> ImportResult:
    """Turn 召唤履历 rows into records, expanding ``num`` copies of the same item."""
    result = ImportResult()
    for row in rows:
        banner_id = _banner_from_item(row, game_data)
        banner = game_data.banner_by_id(banner_id)
        if banner is not None and banner.gacha_type == "friendPoint":
            result.friend_point += 1
            continue
        object_id = _int_of(row.get("objectId"))
        if not object_id or game_data.get_item(object_id) is not None:
            # bonus rows that are ordinary items (materials, pieces, ...) are not summoned cards
            result.skipped += 1
            continue
        record = normalize_record(
            {"svtId": object_id, "ts": row.get("createdAt")},
            game_data,
            now=now,
            source=f"{source}:history",
            default_ts=now,
            banner_id=banner_id,
            tz_offset=tz_offset,
        )
        if record is None:
            result.skipped += 1
            continue
        row_info = _history_row_info(row)
        if row_info:
            record["row"] = row_info
        copies = max(1, min(MAX_COPIES_PER_ROW, _int_of(row.get("num"), 1)))
        resolved = game_data.get_servant(record["svt_id"]) is not None or game_data.get_equip(record["svt_id"]) is not None
        room = MAX_IMPORT_RECORDS - len(result.records)
        kept = min(copies, room)
        result.records.extend(dict(record) for _ in range(kept))
        if not resolved:
            result.unresolved += kept
        if copies > room:
            _truncated(result)
            break
    assign_occurrences(result.records)
    return result


_ROW_FIELDS: tuple[tuple[str, str], ...] = (
    ("idx", "idx"),
    ("userGachaHistoryId", "session"),
    ("gachaExtraGiftBonusType", "bonus"),
    ("gachaExtraGiftResultType", "bonusResult"),
)


def _history_row_info(row: dict[str, Any]) -> dict[str, Any]:
    """The game's own fields of a 召唤履历 row, kept as they came (``record["row"]``).

    Not used for display. The card order inside a summon depends on what the server puts
    in ``idx``, so keeping the raw values makes that checkable from stored records and
    lets them be re-sorted without another login.
    """
    info: dict[str, Any] = {}
    for source, target in _ROW_FIELDS:
        value = row.get(source)
        if isinstance(value, bool) or not isinstance(value, (int, str)):
            continue
        text = str(value)
        if 0 < len(text) <= 40:
            info[target] = value if isinstance(value, int) else text
    return info


def _int_of(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _truncated(result: ImportResult) -> None:
    result.errors.insert(0, f"单次最多导入 {MAX_IMPORT_RECORDS} 条，已截断。")
    del result.errors[MAX_IMPORT_ERRORS:]


def _append_error(result: ImportResult, message: str) -> None:
    if len(result.errors) < MAX_IMPORT_ERRORS:
        result.errors.append(message)


def _banner_from_item(item: dict[str, Any], game_data: GameData) -> int:
    return match_banner(game_data, _pick(_norm_keys(item), _BANNER_KEYS))


def _extract_items(data: Any) -> list[Any]:
    if isinstance(data, list):
        return data
    if not isinstance(data, dict):
        return []
    data = _norm_keys(data)
    for key in _LIST_KEYS:
        value = data.get(key)
        if isinstance(value, list):
            return value
    if _pick(data, _NAME_KEYS) is not None or _pick(data, _ID_KEYS) is not None:
        return [data]
    return []


def _flatten_groups(items: list[Any], game_data: GameData) -> Iterator[Any]:
    """Expand ``{"gachaId": .., "items": [...]}`` groups, inheriting banner and time."""
    for group in items:
        if not isinstance(group, dict):
            yield group
            continue
        data = _norm_keys(group)
        own_item = _pick(data, _NAME_KEYS) is not None or _pick(data, _ID_KEYS) is not None
        inner_key = "" if own_item else next(
            (key for key in _NESTED_LIST_KEYS if isinstance(data.get(key), list)), ""
        )
        if not inner_key:
            yield group
            continue
        banner_id = _banner_from_item(group, game_data)
        group_ts = _pick(data, _TS_KEYS)
        for entry in data[inner_key]:
            if isinstance(entry, dict):
                merged = dict(entry)
                if banner_id and not _banner_from_item(entry, game_data):
                    merged["bannerId"] = banner_id
                if group_ts is not None and _pick(_norm_keys(entry), _TS_KEYS) is None:
                    merged["ts"] = group_ts
                yield merged
            else:
                yield entry


def match_banner(game_data: GameData, value: Any) -> int:
    """Resolve a banner id or banner name from an import to a gacha id (``0`` if unknown).

    A banner answers to the name Atlas Academy carries and to the title the supplement gives it.
    """
    text = str(value or "").strip()
    if not text:
        return 0
    if text.isdecimal():
        return int(text) if len(text) <= 18 else 0
    wanted = re.sub(r"\s+", "", text).casefold()

    def answers(banner: Any) -> list[str]:
        return [folded for name in (banner.name, banner.title) if (folded := re.sub(r"\s+", "", name).casefold())]

    exact = [banner for banner in game_data.banners if wanted in answers(banner)]
    if exact:
        return exact[0].gacha_id
    partial = [banner for banner in game_data.banners if wanted and any(wanted in name for name in answers(banner))]
    if len(partial) == 1:
        return partial[0].gacha_id
    return 0


def export_payload(
    account: dict[str, Any] | None,
    records: list[dict[str, Any]],
    *,
    exported_at: int | None = None,
) -> dict[str, Any]:
    """Build this plugin's JSON export; importing it again reproduces the same records."""
    account = account or {}
    return {
        "format": EXPORT_FORMAT,
        "version": EXPORT_VERSION,
        "exported_at": int(exported_at if exported_at is not None else time.time()),
        "account": {
            "name": str(account.get("name") or ""),
            "region": "cn",
            "uid": str(account.get("uid") or ""),
        },
        "records": [{key: record.get(key) for key in RECORD_FIELDS} for record in records],
    }


def export_json(
    account: dict[str, Any] | None,
    records: list[dict[str, Any]],
    *,
    exported_at: int | None = None,
) -> str:
    """Serialized :func:`export_payload` for file export."""
    return json.dumps(
        export_payload(account, records, exported_at=exported_at),
        ensure_ascii=False,
        separators=(",", ":"),
    )


def summarize_import(result: ImportResult, *, added: int, total: int) -> str:
    """Human-readable import summary shown after a merge."""
    if result.records and added == 0:
        parts = [f"没有新增记录（这些记录此前已导入，当前共 {total} 条）。"]
    else:
        parts = [f"导入完成：新增 {added} 条（当前共 {total} 条）。"]
    if result.unresolved:
        parts.append(f"{result.unresolved} 条未能匹配到游戏数据，已按原名保存。")
    if result.untimed:
        parts.append(f"{result.untimed} 条缺少精确时间，已按导入时间或当天 12:00 记录。")
    if result.skipped:
        parts.append(f"{result.skipped} 条无法解析，已跳过：")
    parts.extend(f"· {error}" for error in result.errors[:MAX_IMPORT_ERRORS])
    if result.friend_point:
        parts.append(f"另有 {result.friend_point} 条友情点召唤记录未计入。")
    parts.append("发送 `fgo抽卡` 查看分析，`fgo记录` 查看明细。")
    return "\n".join(parts)
