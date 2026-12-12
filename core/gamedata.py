"""Pure FGO game data indexes: servants, craft essences, command codes and gacha banners.

The compact snapshot schema is shared by the bundled file, the on-disk cache and the
network refresh, so this module has no I/O or AstrBot dependencies.
"""

from __future__ import annotations

import re
import time
import unicodedata
from collections import Counter
from dataclasses import dataclass
from typing import Any

SNAPSHOT_VERSION = 1
DEFAULT_REGION = "CN"

DATASET_KEYS: tuple[str, ...] = ("servants", "equips", "command_codes", "items", "gachas")
"""Snapshot keys, in the same order as the Atlas Academy source payloads."""

ITEM_USE_LABELS: dict[str, str] = {
    "ascension": "灵基再临",
    "skill": "技能强化",
    "appendSkill": "附加技能",
    "costume": "灵衣开放",
    "tdLvUp": "宝具强化",
}

CLASS_LABELS: dict[str, str] = {
    "saber": "Saber",
    "archer": "Archer",
    "lancer": "Lancer",
    "rider": "Rider",
    "caster": "Caster",
    "assassin": "Assassin",
    "berserker": "Berserker",
    "shielder": "Shielder",
    "ruler": "Ruler",
    "avenger": "Avenger",
    "alterego": "AlterEgo",
    "mooncancer": "MoonCancer",
    "foreigner": "Foreigner",
    "pretender": "Pretender",
    "beast": "Beast",
}

# Official CN class names (as used in banner titles) plus common community shorthand.
CLASS_ALIASES: dict[str, str] = {
    "剑士": "saber",
    "剑阶": "saber",
    "枪兵": "lancer",
    "枪阶": "lancer",
    "弓兵": "archer",
    "弓阶": "archer",
    "骑兵": "rider",
    "骑阶": "rider",
    "魔术师": "caster",
    "术阶": "caster",
    "暗匿者": "assassin",
    "杀阶": "assassin",
    "狂战士": "berserker",
    "狂阶": "berserker",
    "盾兵": "shielder",
    "盾阶": "shielder",
    "裁定者": "ruler",
    "裁定": "ruler",
    "复仇者": "avenger",
    "复仇": "avenger",
    "他人格": "alterego",
    "化身": "alterego",
    "月之癌": "mooncancer",
    "月癌": "mooncancer",
    "降临者": "foreigner",
    "降临": "foreigner",
    "伪装者": "pretender",
    # Japanese class names, as used by the JP server
    "セイバー": "saber",
    "アーチャー": "archer",
    "ランサー": "lancer",
    "ライダー": "rider",
    "キャスター": "caster",
    "アサシン": "assassin",
    "バーサーカー": "berserker",
    "シールダー": "shielder",
    "ルーラー": "ruler",
    "アヴェンジャー": "avenger",
    "アルターエゴ": "alterego",
    "ムーンキャンサー": "mooncancer",
    "フォーリナー": "foreigner",
    "プリテンダー": "pretender",
}

GACHA_TYPE_LABELS: dict[str, str] = {
    "stone": "圣晶石召唤",
    "chargeStone": "付费圣晶石限定",
    "friendPoint": "友情点召唤",
}

BANNER_SOURCE_ATLAS = "atlas"
"""``Banner.source`` of the banners that came from the Atlas Academy snapshot."""
EXTRA_GACHA_TYPES = ("stone", "chargeStone")
"""Gacha types a supplement banner may have; the friend-point banners are Atlas Academy's alone."""
FILL_KEYS = ("feat", "title", "pickup")
"""What a supplement entry may change on a banner Atlas Academy has."""
EXTRA_VERSION = 2
"""Layout version of the banner supplement ``gacha_extra_<REGION>.json``."""

_OBTAINABLE_SERVANT_TYPES = ("normal", "heroine")


@dataclass(frozen=True)
class GameItem:
    """A servant, craft essence or command code entry."""

    kind: str
    svt_id: int
    collection_no: int
    name: str
    rarity: int
    class_name: str = ""
    face: str = ""
    atk_max: int = 0
    hp_max: int = 0
    display_name: str = ""

    @property
    def class_label(self) -> str:
        return CLASS_LABELS.get(self.class_name, self.class_name)

    @property
    def is_servant(self) -> bool:
        return self.kind == "servant"


@dataclass(frozen=True)
class Banner:
    """A gacha banner entry from ``nice_gacha``, or from the supplement beside the snapshot."""

    gacha_id: int
    name: str
    gacha_type: str
    opened_at: int
    closed_at: int
    featured_svt_ids: tuple[int, ...] = ()
    source: str = BANNER_SOURCE_ATLAS
    title: str = ""
    """Mooncell's title, for a banner that Atlas Academy names by an internal label."""
    pickup_banner: bool = False
    """Recorded by the supplement for a pickup banner whose pickup list is not kept anywhere."""

    @property
    def type_label(self) -> str:
        return GACHA_TYPE_LABELS.get(self.gacha_type, self.gacha_type)

    @property
    def display_name(self) -> str:
        return self.title or self.name

    @property
    def is_pickup(self) -> bool:
        """Whether servants were on rate-up here; the story pool has none.

        Known from the pickup list, from what the supplement recorded, or from the game's own
        wording: a banner it calls ``推荐召唤`` is a pickup banner even without a list.
        """
        return bool(self.featured_svt_ids) or self.pickup_banner or "推荐召唤" in self.name

    def is_open_at(self, ts: int) -> bool:
        return self.opened_at <= int(ts) < self.closed_at


_BRACKET_MAP = str.maketrans(
    {
        "〔": "(",
        "〕": ")",
        "［": "(",
        "］": ")",
        "【": "(",
        "】": ")",
        "[": "(",
        "]": ")",
        "・": "·",
        "‧": "·",
        "•": "·",
        "⋅": "·",
        "･": "·",
    }
)
_WS_RE = re.compile(r"\s+")
_CLASS_SUFFIX_RE = re.compile(r"\(([^()]{1,12})\)$")


def normalize_name(text: Any) -> str:
    """Normalize a servant/CE name so minor bracket/dot variants still match."""
    raw = unicodedata.normalize("NFKC", str(text or ""))
    return _WS_RE.sub("", raw.translate(_BRACKET_MAP)).casefold()


def normalize_class(text: Any) -> str:
    """Map an English, official CN or community class name to the Atlas Academy key."""
    raw = _WS_RE.sub("", unicodedata.normalize("NFKC", str(text or ""))).casefold()
    return CLASS_ALIASES.get(raw, raw)


def split_class_suffix(name: Any) -> tuple[str, str]:
    """Split a trailing class tag such as ``玉藻前〔Lancer〕`` into ``(base, "lancer")``."""
    mapped = _WS_RE.sub(
        "", unicodedata.normalize("NFKC", str(name or "")).translate(_BRACKET_MAP)
    )
    match = _CLASS_SUFFIX_RE.search(mapped)
    if not match:
        return str(name or "").strip(), ""
    class_name = normalize_class(match.group(1))
    if class_name not in CLASS_LABELS:
        return str(name or "").strip(), ""
    return mapped[: match.start()].strip(), class_name


def int_of(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _text(value: Any) -> str:
    return str(value or "").strip()


def parse_servants(raw: Any) -> list[dict[str, Any]]:
    """Reduce ``basic_servant`` entries to the compact snapshot schema."""
    out: list[dict[str, Any]] = []
    for item in raw or []:
        if not isinstance(item, dict):
            continue
        collection_no = int_of(item.get("collectionNo"))
        svt_id = int_of(item.get("id"))
        if not collection_no or not svt_id:
            continue
        out.append(
            {
                "id": svt_id,
                "no": collection_no,
                "name": _text(item.get("name")),
                "rarity": int_of(item.get("rarity")),
                "cls": normalize_class(item.get("className")),
                "face": _text(item.get("face")),
                "atk": int_of(item.get("atkMax")),
                "hp": int_of(item.get("hpMax")),
                "type": _text(item.get("type")) or "normal",
            }
        )
    return out


def parse_equips(raw: Any) -> list[dict[str, Any]]:
    """Reduce ``basic_equip`` entries to the compact snapshot schema."""
    out: list[dict[str, Any]] = []
    for item in raw or []:
        if not isinstance(item, dict):
            continue
        collection_no = int_of(item.get("collectionNo"))
        svt_id = int_of(item.get("id"))
        if not collection_no or not svt_id:
            continue
        out.append(
            {
                "id": svt_id,
                "no": collection_no,
                "name": _text(item.get("name")),
                "rarity": int_of(item.get("rarity")),
                "face": _text(item.get("face")),
                "atk": int_of(item.get("atkMax")),
                "hp": int_of(item.get("hpMax")),
            }
        )
    return out


def parse_command_codes(raw: Any) -> list[dict[str, Any]]:
    """Reduce ``basic_command_code`` entries to the compact snapshot schema."""
    out: list[dict[str, Any]] = []
    for item in raw or []:
        if not isinstance(item, dict):
            continue
        collection_no = int_of(item.get("collectionNo"))
        svt_id = int_of(item.get("id"))
        if not collection_no or not svt_id:
            continue
        out.append(
            {
                "id": svt_id,
                "no": collection_no,
                "name": _text(item.get("name")),
                "rarity": int_of(item.get("rarity")),
                "face": _text(item.get("face")),
            }
        )
    return out


def parse_items(raw: Any) -> list[dict[str, Any]]:
    """Reduce ``nice_item`` entries to the compact snapshot schema."""
    out: list[dict[str, Any]] = []
    for item in raw or []:
        if not isinstance(item, dict):
            continue
        item_id = int_of(item.get("id"))
        name = _text(item.get("name"))
        if not item_id or not name:
            continue
        out.append(
            {
                "id": item_id,
                "name": name,
                "type": _text(item.get("type")),
                "uses": [str(use) for use in (item.get("uses") or []) if use in ITEM_USE_LABELS],
                "bg": _text(item.get("background")),
                "face": _text(item.get("icon")),
            }
        )
    return out


def parse_banners(raw: Any) -> list[dict[str, Any]]:
    """Reduce ``nice_gacha`` entries to the compact snapshot schema."""
    out: list[dict[str, Any]] = []
    for item in raw or []:
        if not isinstance(item, dict):
            continue
        gacha_id = int_of(item.get("id"))
        if not gacha_id:
            continue
        featured = [int_of(x) for x in (item.get("featuredSvtIds") or []) if int_of(x)]
        out.append(
            {
                "id": gacha_id,
                "name": _text(item.get("name")),
                "type": _text(item.get("type")),
                "open": int_of(item.get("openedAt")),
                "close": int_of(item.get("closedAt")),
                "feat": featured,
            }
        )
    return out


def build_snapshot(
    servants_raw: Any,
    equips_raw: Any,
    command_codes_raw: Any,
    gachas_raw: Any,
    *,
    items_raw: Any = None,
    region: str = DEFAULT_REGION,
    updated_at: int | None = None,
) -> dict[str, Any]:
    """Assemble the compact snapshot dict from raw Atlas Academy payloads."""
    return {
        "version": SNAPSHOT_VERSION,
        "region": _text(region).upper() or DEFAULT_REGION,
        "updated_at": int(updated_at if updated_at is not None else time.time()),
        "servants": parse_servants(servants_raw),
        "equips": parse_equips(equips_raw),
        "command_codes": parse_command_codes(command_codes_raw),
        "items": parse_items(items_raw),
        "gachas": parse_banners(gachas_raw),
    }


def is_valid_snapshot(data: Any) -> bool:
    """Return True when ``data`` looks like a usable snapshot for lookups."""
    if not isinstance(data, dict):
        return False
    return all(isinstance(data.get(key), list) for key in DATASET_KEYS)


def parse_extra_banners(raw: Any) -> list[dict[str, Any]]:
    """Well-formed banners of a supplement file, in the snapshot's banner schema.

    Each entry carries an id Atlas Academy lacks, so a malformed one is dropped rather than
    guessed at; of duplicates the first one wins.
    """
    out: list[dict[str, Any]] = []
    seen: set[int] = set()
    for item in raw or []:
        if not isinstance(item, dict):
            continue
        gacha_id = int_of(item.get("id"))
        opened, closed = int_of(item.get("open")), int_of(item.get("close"))
        gacha_type = _text(item.get("type"))
        if not gacha_id or gacha_id in seen or opened <= 0 or closed <= opened:
            continue
        if gacha_type not in EXTRA_GACHA_TYPES:
            continue
        seen.add(gacha_id)
        out.append(
            {
                "id": gacha_id,
                "name": _text(item.get("name")),
                "type": gacha_type,
                "open": opened,
                "close": closed,
                "feat": [int_of(x) for x in (item.get("feat") or []) if int_of(x)],
                "src": _text(item.get("src")) or "extra",
            }
        )
    return out


def parse_banner_fills(raw: Any) -> list[dict[str, Any]]:
    """Well-formed entries of a supplement's ``filled`` list: what to add to a banner Atlas Academy has.

    Each names its banner by ``id`` and carries a pickup list, a title, or the fact that it is a
    pickup banner; of duplicates the first one wins.
    """
    out: list[dict[str, Any]] = []
    seen: set[int] = set()
    for item in raw or []:
        if not isinstance(item, dict):
            continue
        gacha_id = int_of(item.get("id"))
        featured = [int_of(x) for x in (item.get("feat") or []) if int_of(x)]
        title = _text(item.get("title"))
        pickup = bool(item.get("pickup"))
        if not gacha_id or gacha_id in seen or not (featured or title or pickup):
            continue
        seen.add(gacha_id)
        fill: dict[str, Any] = {"id": gacha_id}
        if featured:
            fill["feat"] = featured
        if title:
            fill["title"] = title
        if pickup:
            fill["pickup"] = True
        out.append(fill)
    return out


def merge_extra_banners(
    snapshot: dict[str, Any] | None,
    extra: list[dict[str, Any]],
    fills: list[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """A copy of ``snapshot`` with the banner supplement applied.

    ``extra`` adds the banners Atlas Academy lacks. ``fills`` complete the ones it has, but
    only those without a pickup list of their own: on a conflict Atlas Academy's data wins.
    """
    fills = fills or []
    if not (extra or fills) or not isinstance(snapshot, dict):
        return snapshot
    by_id = {fill["id"]: fill for fill in fills}
    gachas: list[Any] = []
    for entry in snapshot.get("gachas") or []:
        fill = by_id.get(int_of(entry.get("id"))) if isinstance(entry, dict) else None
        # only what a fill may change: the banner stays Atlas Academy's, source included
        if fill is not None and not entry.get("feat"):
            gachas.append({**entry, **{key: fill[key] for key in FILL_KEYS if key in fill}})
        else:
            gachas.append(entry)
    known = {int_of(entry.get("id")) for entry in gachas if isinstance(entry, dict)}
    merged = dict(snapshot)
    merged["gachas"] = gachas + [entry for entry in extra if entry["id"] not in known]
    return merged


def _item_from_servant(entry: dict[str, Any], display_name: str) -> GameItem:
    return GameItem(
        kind="servant",
        svt_id=int_of(entry.get("id")),
        collection_no=int_of(entry.get("no")),
        name=_text(entry.get("name")),
        rarity=int_of(entry.get("rarity")),
        class_name=_text(entry.get("cls")),
        face=_text(entry.get("face")),
        atk_max=int_of(entry.get("atk")),
        hp_max=int_of(entry.get("hp")),
        display_name=display_name,
    )


def _item_from_equip(entry: dict[str, Any]) -> GameItem:
    name = _text(entry.get("name"))
    return GameItem(
        kind="equip",
        svt_id=int_of(entry.get("id")),
        collection_no=int_of(entry.get("no")),
        name=name,
        rarity=int_of(entry.get("rarity")),
        face=_text(entry.get("face")),
        atk_max=int_of(entry.get("atk")),
        hp_max=int_of(entry.get("hp")),
        display_name=name,
    )


def _item_from_code(entry: dict[str, Any]) -> GameItem:
    name = _text(entry.get("name"))
    return GameItem(
        kind="command_code",
        svt_id=int_of(entry.get("id")),
        collection_no=int_of(entry.get("no")),
        name=name,
        rarity=int_of(entry.get("rarity")),
        face=_text(entry.get("face")),
        display_name=name,
    )


def _item_from_item(entry: dict[str, Any]) -> GameItem:
    name = _text(entry.get("name"))
    return GameItem(
        kind="item",
        svt_id=int_of(entry.get("id")),
        collection_no=int_of(entry.get("id")),
        name=name,
        rarity=0,
        class_name=_text(entry.get("type")),
        face=_text(entry.get("face")),
        display_name=name,
    )


def _banner_from_entry(entry: dict[str, Any]) -> Banner:
    return Banner(
        gacha_id=int_of(entry.get("id")),
        name=_text(entry.get("name")),
        gacha_type=_text(entry.get("type")),
        opened_at=int_of(entry.get("open")),
        closed_at=int_of(entry.get("close")),
        featured_svt_ids=tuple(int_of(x) for x in (entry.get("feat") or []) if int_of(x)),
        source=_text(entry.get("src")) or BANNER_SOURCE_ATLAS,
        title=_text(entry.get("title")),
        pickup_banner=bool(entry.get("pickup")),
    )


def _group_by_normalized_name(items: list[GameItem]) -> dict[str, list[GameItem]]:
    grouped: dict[str, list[GameItem]] = {}
    for item in items:
        key = normalize_name(item.name)
        if key:
            grouped.setdefault(key, []).append(item)
    return grouped


def _search_items(
    query: str,
    items: list[GameItem],
    by_name: dict[str, list[GameItem]],
    *,
    limit: int,
) -> list[GameItem]:
    text = str(query or "").strip()
    if not text:
        return []
    normalized = normalize_name(text)
    exact = list(by_name.get(normalized, []))
    if exact:
        return exact[:limit]
    if text.isdecimal() and len(text) <= 10:
        wanted = int(text)
        by_no = [item for item in items if item.collection_no == wanted]
        if by_no:
            return by_no[:limit]
    starts, contains = [], []
    for name, matches in by_name.items():
        if normalized in name:
            (starts if name.startswith(normalized) else contains).extend(matches)
    return (starts or contains)[:limit]


class GameData:
    """In-memory indexes over one snapshot for name/number lookups and banner queries."""

    def __init__(self, snapshot: dict[str, Any] | None) -> None:
        raw = snapshot if is_valid_snapshot(snapshot) else build_snapshot([], [], [], [])
        self.snapshot_version = int_of(raw.get("version"))
        self.region = _text(raw.get("region")).upper() or DEFAULT_REGION
        self.updated_at = int_of(raw.get("updated_at"))

        servant_entries = [e for e in raw.get("servants") or [] if isinstance(e, dict)]
        self._servant_types = {int_of(e.get("id")): _text(e.get("type")) for e in servant_entries}
        name_counts = Counter(
            key for key in (normalize_name(e.get("name")) for e in servant_entries) if key
        )
        shared_names = {key for key, count in name_counts.items() if count > 1}
        self.servants = [
            _item_from_servant(e, self._servant_display_name(e, shared_names))
            for e in servant_entries
        ]
        self.equips = [_item_from_equip(e) for e in raw.get("equips") or [] if isinstance(e, dict)]
        self.command_codes = [
            _item_from_code(e) for e in raw.get("command_codes") or [] if isinstance(e, dict)
        ]
        self._item_types: dict[int, str] = {}
        self._item_uses: dict[int, list[str]] = {}
        self._item_backgrounds: dict[int, str] = {}
        for entry in raw.get("items") or []:
            if isinstance(entry, dict):
                item_id = int_of(entry.get("id"))
                self._item_types[item_id] = _text(entry.get("type"))
                self._item_uses[item_id] = [str(use) for use in (entry.get("uses") or [])]
                self._item_backgrounds[item_id] = _text(entry.get("bg"))
        self.items = [_item_from_item(e) for e in raw.get("items") or [] if isinstance(e, dict)]
        self.banners = sorted(
            (_banner_from_entry(e) for e in raw.get("gachas") or [] if isinstance(e, dict)),
            key=lambda b: (b.opened_at, b.gacha_id),
        )

        self._servant_by_id = {item.svt_id: item for item in self.servants}
        self._equip_by_id = {item.svt_id: item for item in self.equips}
        self._item_by_id = {item.svt_id: item for item in self.items}
        self._banner_by_id = {banner.gacha_id: banner for banner in reversed(self.banners)}
        self._servant_by_name = _group_by_normalized_name(self.servants)
        self._equip_by_name = _group_by_normalized_name(self.equips)

    def item_uses(self, item_id: int) -> list[str]:
        """Growth usages of an item (``skill`` / ``ascension`` / ...); empty for others."""
        return list(self._item_uses.get(int_of(item_id), []))

    def item_type(self, item_id: int) -> str:
        return self._item_types.get(int_of(item_id), "")

    @staticmethod
    def _servant_display_name(entry: dict[str, Any], shared_names: set[str]) -> str:
        name = _text(entry.get("name"))
        label = CLASS_LABELS.get(_text(entry.get("cls")), "")
        if name and label and normalize_name(name) in shared_names:
            return f"{name}〔{label}〕"
        return name

    def is_empty(self) -> bool:
        return not self.servants and not self.equips and not self.banners

    def is_obtainable_servant(self, svt_id: int) -> bool:
        """False for enemy-collection entries that can never appear in a summon."""
        return self._servant_types.get(int_of(svt_id), "normal") in _OBTAINABLE_SERVANT_TYPES

    # ── lookups ───────────────────────────────────────────────────────────

    def get_servant(self, svt_id: int) -> GameItem | None:
        return self._servant_by_id.get(int_of(svt_id))

    def get_equip(self, svt_id: int) -> GameItem | None:
        return self._equip_by_id.get(int_of(svt_id))

    def get_item(self, item_id: int) -> GameItem | None:
        return self._item_by_id.get(int_of(item_id))

    def search_servants(self, query: str, limit: int = 10) -> list[GameItem]:
        """Search servants by exact name, collection number, then substring."""
        return _search_items(query, self.servants, self._servant_by_name, limit=limit)

    def search_equips(self, query: str, limit: int = 10) -> list[GameItem]:
        """Search craft essences by exact name, collection number, then substring."""
        return _search_items(query, self.equips, self._equip_by_name, limit=limit)

    def find_item_by_name(
        self,
        name: str,
        *,
        rarity: int | None = None,
        class_name: str = "",
        kind: str = "",
    ) -> GameItem | None:
        """Resolve an exact servant/CE name; a class hint or suffix disambiguates shared names.

        The full name is tried first because some real names end with a class word
        (``卫宫〔Assassin〕``); only then is a trailing class tag treated as a hint.
        """
        base, suffix_class = split_class_suffix(name)
        wanted_class = normalize_class(class_name) or suffix_class
        full = normalize_name(name)
        if not full:
            return None

        def pick(pool: list[GameItem]) -> GameItem | None:
            if wanted_class:
                pool = [item for item in pool if item.class_name == wanted_class]
            if rarity is not None:
                pool = [item for item in pool if item.rarity == rarity]
            return pool[0] if pool else None

        keys = [full]
        if suffix_class:
            base_key = normalize_name(base)
            if base_key and base_key != full:
                keys.append(base_key)
        for key in keys:
            if kind in ("", "servant"):
                found = pick(list(self._servant_by_name.get(key, [])))
                if found is not None:
                    return found
            if kind in ("", "equip", "ce"):
                found = pick(list(self._equip_by_name.get(key, [])))
                if found is not None:
                    return found
        return None

    def candidates_for_name(
        self, name: str, *, rarity: int | None = None
    ) -> list[GameItem]:
        """Return every servant/CE sharing ``name`` (a trailing class tag is ignored)."""
        base, _ = split_class_suffix(name)
        full = normalize_name(name)
        normalized = full
        if not (self._servant_by_name.get(full) or self._equip_by_name.get(full)):
            normalized = normalize_name(base)
        pool = list(self._servant_by_name.get(normalized, [])) + list(
            self._equip_by_name.get(normalized, [])
        )
        if rarity is not None:
            pool = [item for item in pool if item.rarity == rarity]
        return pool

    # ── banners ───────────────────────────────────────────────────────────

    def banner_by_id(self, gacha_id: int) -> Banner | None:
        return self._banner_by_id.get(int_of(gacha_id))

    def banners_open_at(self, ts: int) -> list[Banner]:
        """Return stone banners whose window contains ``ts``."""
        stamp = int_of(ts)
        return [b for b in self.banners if b.gacha_type != "friendPoint" and b.is_open_at(stamp)]

    def banners_between(self, start: int, end: int) -> list[Banner]:
        """Return stone banners overlapping the ``[start, end)`` window."""
        lo, hi = int_of(start), int_of(end)
        return [
            b
            for b in self.banners
            if b.gacha_type != "friendPoint" and b.opened_at < hi and b.closed_at > lo
        ]
