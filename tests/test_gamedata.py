"""Unit tests for the pure FGO game data indexes."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests.framework_stub import ensure_framework_stubs

ensure_framework_stubs()

from core.gamedata import (  # noqa: E402
    CLASS_LABELS,
    GameData,
    build_snapshot,
    is_valid_snapshot,
    normalize_class,
    normalize_name,
    parse_banners,
    parse_command_codes,
    parse_equips,
    parse_servants,
    split_class_suffix,
)
from tests.fixtures import (  # noqa: E402
    CASTORIA_BANNER,
    FRIEND_BANNER,
    GSSR_BANNER,
    LONG_END,
    OPEN_EARLY,
    OPEN_LATE,
    make_snapshot,
    raw_banners,
    raw_command_codes,
    raw_equips,
    raw_servants,
)


def make_data() -> GameData:
    return GameData(make_snapshot())


class NameNormalizationTests(unittest.TestCase):
    def test_normalize_name_unifies_brackets_dots_and_spaces(self) -> None:
        self.assertEqual(normalize_name("玉藻前〔Lancer〕"), normalize_name("玉藻前(lancer)"))
        self.assertEqual(normalize_name("库·丘林"), normalize_name("库・丘林"))
        self.assertEqual(normalize_name("阿尔托莉雅 潘德拉贡"), normalize_name("阿尔托莉雅·潘德拉贡".replace("·", "")))
        self.assertEqual(normalize_name(None), "")

    def test_normalize_class_accepts_official_cn_and_community_names(self) -> None:
        self.assertEqual(normalize_class("剑士"), "saber")
        self.assertEqual(normalize_class("魔术师"), "caster")
        self.assertEqual(normalize_class("他人格"), "alterego")
        self.assertEqual(normalize_class("月之癌"), "mooncancer")
        self.assertEqual(normalize_class("Saber"), "saber")
        self.assertEqual(normalize_class("alterEgo"), "alterego")
        self.assertEqual(normalize_class("unknown"), "unknown")
        self.assertEqual(normalize_class("キャスター"), "caster")
        self.assertEqual(normalize_class("プリテンダー"), "pretender")
        self.assertEqual(normalize_class("アルターエゴ"), "alterego")

    def test_split_class_suffix_only_strips_real_classes(self) -> None:
        self.assertEqual(split_class_suffix("玉藻前〔Lancer〕"), ("玉藻前", "lancer"))
        self.assertEqual(split_class_suffix("玉藻前（魔术师）"), ("玉藻前", "caster"))
        self.assertEqual(split_class_suffix("库·丘林[Caster]"), ("库·丘林", "caster"))
        self.assertEqual(
            split_class_suffix("阿尔托莉雅·潘德拉贡〔Alter〕〔Lancer〕"),
            ("阿尔托莉雅·潘德拉贡(Alter)", "lancer"),
        )
        self.assertEqual(split_class_suffix("冲田总司〔Alter〕"), ("冲田总司〔Alter〕", ""))
        self.assertEqual(split_class_suffix("アルトリア・ペンドラゴン〔ランサー〕"), ("アルトリア·ペンドラゴン", "lancer"))
        self.assertEqual(split_class_suffix("エミヤ〔アサシン〕"), ("エミヤ", "assassin"))
        self.assertEqual(split_class_suffix("谜之女主角X〔新娘〕"), ("谜之女主角X〔新娘〕", ""))


class ParseTests(unittest.TestCase):
    def test_parse_servants_skips_entries_without_collection_number(self) -> None:
        parsed = parse_servants(
            raw_servants()
            + [{"id": 1, "collectionNo": 0, "name": "无编号"}, "junk", None]
        )
        self.assertEqual(len(parsed), 12)
        first = next(entry for entry in parsed if entry["id"] == 504500)
        self.assertEqual(first["no"], 284)
        self.assertEqual(first["cls"], "caster")
        self.assertEqual(first["type"], "normal")
        self.assertEqual(next(e for e in parsed if e["id"] == 2300700)["cls"], "mooncancer")

    def test_parse_equips_and_codes(self) -> None:
        self.assertEqual(len(parse_equips(raw_equips())), 5)
        self.assertEqual(len(parse_command_codes(raw_command_codes())), 1)
        self.assertEqual(parse_equips(None), [])
        self.assertEqual(parse_command_codes("bad"), [])

    def test_parse_banners(self) -> None:
        parsed = parse_banners(raw_banners())
        self.assertEqual([entry["id"] for entry in parsed], [9001, 5900, 5001, 5002, 5003, 5004, 5005])
        self.assertEqual(parsed[2]["feat"], [504500, 302400])
        self.assertEqual(parse_banners([{"name": "无 id"}]), [])


class GameDataLookupTests(unittest.TestCase):
    def setUp(self) -> None:
        self.data = make_data()

    def test_invalid_snapshot_falls_back_to_empty(self) -> None:
        self.assertFalse(is_valid_snapshot(None))
        self.assertFalse(is_valid_snapshot({"servants": []}))
        self.assertTrue(GameData(None).is_empty())
        self.assertFalse(self.data.is_empty())

    def test_lookup_by_id(self) -> None:
        self.assertEqual(self.data.get_servant(504500).name, "阿尔托莉雅·卡斯特")
        self.assertEqual(self.data.get_equip(9400340).name, "万华镜")
        self.assertIsNone(self.data.get_servant(9400340))
        self.assertTrue(self.data.is_obtainable_servant(100100))
        self.assertFalse(self.data.is_obtainable_servant(9935400))

    def test_shared_names_get_class_suffix_in_display_name(self) -> None:
        self.assertEqual(self.data.get_servant(302000).display_name, "阿尔托莉雅·潘德拉贡〔Lancer〕")
        self.assertEqual(self.data.get_servant(500300).display_name, "玉藻前〔Caster〕")
        self.assertEqual(self.data.get_servant(102200).display_name, "吉尔·德·雷")
        self.assertEqual(self.data.get_servant(100200).display_name, "阿尔托莉雅·潘德拉贡〔Alter〕")

    def test_find_item_by_name_uses_class_suffix_or_hint(self) -> None:
        self.assertEqual(self.data.find_item_by_name("玉藻前〔Lancer〕").svt_id, 302400)
        self.assertEqual(self.data.find_item_by_name("玉藻前（魔术师）").svt_id, 500300)
        self.assertEqual(self.data.find_item_by_name("玉藻前", class_name="剑士"), None)
        self.assertEqual(self.data.find_item_by_name("万华镜").svt_id, 9400340)
        # a real name that itself ends with a class word must not be split apart
        self.assertEqual(self.data.find_item_by_name("卫宫〔Assassin〕").svt_id, 609900)
        self.assertEqual(self.data.find_item_by_name("卫宫[Assassin]", class_name="assassin").svt_id, 609900)
        self.assertIsNone(self.data.find_item_by_name("卫宫〔Assassin〕", class_name="saber"))
        self.assertIsNone(self.data.find_item_by_name("卫宫"))
        self.assertEqual([item.svt_id for item in self.data.candidates_for_name("卫宫〔Assassin〕")], [609900])
        self.assertEqual(self.data.find_item_by_name("万华镜", kind="servant"), None)
        self.assertEqual(self.data.find_item_by_name(""), None)

    def test_candidates_for_name(self) -> None:
        self.assertEqual(
            sorted(item.svt_id for item in self.data.candidates_for_name("阿尔托莉雅·卡斯特")),
            [504500, 704700],
        )
        self.assertEqual(
            [item.svt_id for item in self.data.candidates_for_name("阿尔托莉雅·卡斯特", rarity=4)],
            [],
        )
        self.assertEqual(
            [item.svt_id for item in self.data.candidates_for_name("玉藻前〔Lancer〕")],
            [500300, 302400],
        )

    def test_search_prefers_exact_then_number_then_substring(self) -> None:
        self.assertEqual([item.svt_id for item in self.data.search_servants("岸波白野")], [2300700])
        self.assertEqual([item.svt_id for item in self.data.search_servants("9")], [102200])
        names = [item.name for item in self.data.search_servants("阿尔托莉雅", limit=10)]
        self.assertIn("阿尔托莉雅·卡斯特", names)
        self.assertEqual(self.data.search_servants("不存在的从者"), [])
        self.assertEqual(self.data.search_servants(""), [])
        self.assertEqual(len(self.data.search_equips("女神的闪耀")), 2)

    def test_banner_queries(self) -> None:
        self.assertEqual(self.data.banner_by_id(CASTORIA_BANNER).name, "「冠位戴冠战：Caster」 阿尔托莉雅·卡斯特推荐召唤")
        self.assertIsNone(self.data.banner_by_id(42))
        self.assertEqual(
            [b.gacha_id for b in self.data.banners_open_at(OPEN_EARLY)],
            [GSSR_BANNER, CASTORIA_BANNER],
        )
        self.assertEqual(
            [b.gacha_id for b in self.data.banners_open_at(OPEN_LATE)],
            [GSSR_BANNER, CASTORIA_BANNER, 5002],
        )
        self.assertEqual(
            [b.gacha_id for b in self.data.banners_between(OPEN_LATE, LONG_END)],
            [GSSR_BANNER, CASTORIA_BANNER, 5002],
        )
        self.assertEqual([b.gacha_id for b in self.data.banners_between(0, 10)], [5900])
        self.assertEqual(self.data.banner_by_id(FRIEND_BANNER).type_label, "友情点召唤")
        self.assertIn("pretender", CLASS_LABELS)


class BundledSnapshotTests(unittest.TestCase):
    def test_bundled_cn_snapshot_loads_and_resolves(self) -> None:
        import json

        path = ROOT / "resources" / "gamedata" / "gamedata_CN.json"
        data = GameData(json.loads(path.read_text(encoding="utf-8")))
        self.assertEqual(data.region, "CN")
        self.assertGreater(len(data.servants), 400)
        self.assertGreater(len(data.equips), 2000)
        self.assertGreater(len(data.banners), 3000)
        self.assertTrue(all(entry.svt_id for entry in data.servants))
        self.assertEqual(data.find_item_by_name("玉藻前〔Lancer〕").svt_id, 302400)
        self.assertEqual(data.find_item_by_name("阿尔托莉雅·卡斯特").svt_id, 504500)


if __name__ == "__main__":
    unittest.main()
