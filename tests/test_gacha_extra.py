"""Tests for the CN banner supplement that closes the gaps in Atlas Academy's banner table.

Atlas Academy's CN gacha export starts on 2018-02-06 and carries pickup lists only from
2025-07-27 on. ``resources/gamedata/gacha_extra_CN.json`` closes both gaps; ``scripts/build_gacha_extra.py``
builds it from Chaldea's id table and Mooncell's 国服 banner rows, and the game data store
merges it into every snapshot.
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests.framework_stub import ensure_framework_stubs

ensure_framework_stubs()

from core.account import GACHA_PICKUP, banner_category  # noqa: E402
from core.gacha import match_banner  # noqa: E402
from core.gamedata import (  # noqa: E402
    BANNER_SOURCE_ATLAS,
    EXTRA_VERSION,
    Banner,
    GameData,
    merge_extra_banners,
    parse_banner_fills,
    parse_extra_banners,
)
from tests.fixtures import CASTORIA_BANNER, HAKUNO_BANNER, make_snapshot  # noqa: E402

DATA_DIR = ROOT / "resources" / "gamedata"
OLD_BANNER = {"id": 50000211, "name": "空境联动-两仪式", "type": "stone", "open": 1_489_395_600, "close": 1_490_680_799, "feat": [602300], "src": "chaldea+mooncell"}
OLD_BAG = {"id": 50000171, "name": "2017新年福袋", "type": "chargeStone", "open": 1_485_532_800, "close": 1_486_137_599, "feat": [], "src": "chaldea"}
FILL = {"id": HAKUNO_BANNER, "feat": [504500], "title": "「冠位戴冠战：Caster」推荐召唤", "src": "mooncell"}


def snapshot_without_list() -> dict:
    """The fixture snapshot with one Atlas Academy banner stripped of its pickup list."""
    snapshot = make_snapshot()
    next(banner for banner in snapshot["gachas"] if banner["id"] == HAKUNO_BANNER)["feat"] = []
    return snapshot


class ParseTests(unittest.TestCase):
    def test_well_formed_entries_pass_through(self) -> None:
        self.assertEqual(parse_extra_banners([OLD_BANNER, OLD_BAG]), [OLD_BANNER, OLD_BAG])
        self.assertEqual(parse_extra_banners(None), [])
        self.assertEqual(parse_extra_banners({"gachas": "not a list"}), [])

    def test_what_cannot_be_trusted_is_dropped(self) -> None:
        bad = [
            "junk",
            None,
            {**OLD_BANNER, "id": 0},
            {"name": "没有 id"},
            {**OLD_BANNER, "type": "friendPoint"},
            {**OLD_BANNER, "type": "gem"},
            {**OLD_BANNER, "close": OLD_BANNER["open"]},
            {**OLD_BANNER, "open": -1},
        ]
        self.assertEqual(parse_extra_banners(bad), [])

    def test_first_of_duplicate_ids_wins_and_feats_need_ids(self) -> None:
        later = {**OLD_BANNER, "name": "后来的名字"}
        parsed = parse_extra_banners([OLD_BANNER, later])
        self.assertEqual((len(parsed), parsed[0]["name"]), (1, "空境联动-两仪式"))
        self.assertEqual(parse_extra_banners([{**OLD_BANNER, "feat": [1, 0, "x", None, 2]}])[0]["feat"], [1, 2])
        self.assertEqual(parse_extra_banners([{**OLD_BANNER, "src": " "}])[0]["src"], "extra")

    def test_fills_carry_a_list_a_title_or_the_kind_of_banner(self) -> None:
        fills = parse_banner_fills(
            [
                FILL,
                "junk",
                None,
                {"id": 0, "feat": [1]},
                {"id": 5003},
                {**FILL, "title": "后来的标题"},
                {"id": 5004, "pickup": True},
                {"id": 5005, "feat": [0, "7", None], "title": " ", "pickup": False},
            ]
        )
        self.assertEqual(fills, [{key: value for key, value in FILL.items() if key != "src"}, {"id": 5004, "pickup": True}, {"id": 5005, "feat": [7]}])
        self.assertEqual(parse_banner_fills(None), [])


class MergeTests(unittest.TestCase):
    def test_banners_atlas_academy_lacks_are_added_and_its_own_win(self) -> None:
        snapshot = make_snapshot()
        before = len(snapshot["gachas"])
        clash = {**OLD_BANNER, "id": 5001, "name": "不该出现"}
        merged = merge_extra_banners(snapshot, [OLD_BANNER, OLD_BAG, clash])
        self.assertEqual(len(merged["gachas"]), before + 2)
        self.assertEqual(len(snapshot["gachas"]), before, "the snapshot itself is left alone")
        data = GameData(merged)
        added = data.banner_by_id(OLD_BANNER["id"])
        self.assertEqual((added.name, added.featured_svt_ids, added.source), ("空境联动-两仪式", (602300,), "chaldea+mooncell"))
        self.assertEqual(data.banner_by_id(5001).source, BANNER_SOURCE_ATLAS, "the Atlas Academy entry stays")
        self.assertNotEqual(data.banner_by_id(5001).name, "不该出现")

    def test_nothing_to_add_gives_the_snapshot_back(self) -> None:
        snapshot = make_snapshot()
        self.assertIs(merge_extra_banners(snapshot, []), snapshot)
        self.assertIs(merge_extra_banners(None, [OLD_BANNER]), None)
        self.assertEqual(merge_extra_banners([], [OLD_BANNER]), [])
        self.assertEqual(GameData(snapshot).banner_by_id(5001).source, BANNER_SOURCE_ATLAS)

    def test_a_fill_completes_only_a_banner_without_a_list(self) -> None:
        snapshot = snapshot_without_list()
        own_name = GameData(make_snapshot()).banner_by_id(HAKUNO_BANNER).name
        data = GameData(merge_extra_banners(snapshot, [], [FILL]))
        hakuno = data.banner_by_id(HAKUNO_BANNER)
        self.assertEqual(
            (hakuno.name, hakuno.featured_svt_ids, hakuno.display_name, hakuno.source),
            (own_name, (504500,), "「冠位戴冠战：Caster」推荐召唤", BANNER_SOURCE_ATLAS),
        )
        caster = data.banner_by_id(CASTORIA_BANNER)
        self.assertEqual((caster.featured_svt_ids, caster.title), ((504500, 302400), ""), "a banner with a list of its own is left alone")
        blank = next(banner for banner in snapshot["gachas"] if banner["id"] == HAKUNO_BANNER)
        self.assertEqual((blank["feat"], "title" in blank), ([], False), "the snapshot itself is left alone")
        listed = GameData(merge_extra_banners(snapshot, [], [{"id": HAKUNO_BANNER, "feat": [504500]}]))
        self.assertEqual((listed.banner_by_id(HAKUNO_BANNER).display_name, listed.banner_by_id(HAKUNO_BANNER).is_pickup), (own_name, True), "a list without a title")

    def test_a_fill_may_only_say_that_a_banner_is_a_pickup_banner(self) -> None:
        data = GameData(merge_extra_banners(snapshot_without_list(), [], [{"id": HAKUNO_BANNER, "pickup": True, "title": "新年2021推荐召唤"}]))
        hakuno = data.banner_by_id(HAKUNO_BANNER)
        self.assertEqual((hakuno.featured_svt_ids, hakuno.display_name, hakuno.is_pickup), ((), "新年2021推荐召唤", True))
        self.assertEqual(banner_category(hakuno, HAKUNO_BANNER), GACHA_PICKUP)
        untouched = snapshot_without_list()
        self.assertIs(merge_extra_banners(untouched, [], []), untouched, "nothing to apply: the snapshot as it is")

    def test_a_banner_answers_to_its_title_too(self) -> None:
        data = GameData(merge_extra_banners(snapshot_without_list(), [], [FILL]))
        self.assertEqual(match_banner(data, "「冠位戴冠战：Caster」推荐召唤"), HAKUNO_BANNER)
        self.assertEqual(match_banner(data, "岸波白野"), HAKUNO_BANNER, "the name Atlas Academy carries still works")


class PickupTests(unittest.TestCase):
    def test_is_pickup_reads_the_list_the_supplement_or_the_game_own_wording(self) -> None:
        self.assertTrue(Banner(1, "剧情召唤", "stone", 0, 1, (5,)).is_pickup)
        self.assertTrue(Banner(1, "新年2021推荐召唤(每日替换)", "stone", 0, 1, ()).is_pickup)
        self.assertTrue(Banner(1, "新年卡池0224", "stone", 0, 1, (), pickup_banner=True).is_pickup)
        self.assertFalse(Banner(1, "剧情召唤", "stone", 0, 1, ()).is_pickup)
        self.assertFalse(Banner(1, "新年卡池0224", "stone", 0, 1, ()).is_pickup)
        self.assertEqual(Banner(1, "新年卡池0224", "stone", 0, 1, (), title="新年推荐召唤").display_name, "新年推荐召唤")
        self.assertEqual(Banner(1, "剧情召唤", "stone", 0, 1, ()).display_name, "剧情召唤")


class BundledSupplementTests(unittest.TestCase):
    def setUp(self) -> None:
        self.raw = json.loads((DATA_DIR / "gacha_extra_CN.json").read_text(encoding="utf-8"))
        self.atlas = json.loads((DATA_DIR / "gamedata_CN.json").read_text(encoding="utf-8"))
        self.data = GameData(self.atlas)
        self.entries = parse_extra_banners(self.raw["gachas"])
        self.fills = parse_banner_fills(self.raw["filled"])

    def test_every_added_entry_is_kept_and_well_formed(self) -> None:
        self.assertEqual((self.raw["version"], self.raw["region"]), (EXTRA_VERSION, "CN"))
        self.assertEqual({source["name"] for source in self.raw["sources"]}, {"Chaldea", "Mooncell"})
        self.assertTrue(all(source["url"].startswith("https://") and source["license"] for source in self.raw["sources"]))
        self.assertGreaterEqual(len(self.entries), 100)
        self.assertEqual(len(self.entries), len(self.raw["gachas"]), "nothing in the file is malformed")
        ids = [entry["id"] for entry in self.entries]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertTrue(all(entry["open"] < entry["close"] < 1_577_808_000 for entry in self.entries), "banners of the gap, each closed before 2020")
        self.assertTrue(all(entry["name"] and entry["src"] in ("chaldea", "chaldea+mooncell") for entry in self.entries))

    def test_every_pickup_banner_has_a_pickup_list_and_lucky_bags_none(self) -> None:
        # an empty pickup list reads as the story pool, so a pickup banner needs one; its
        # rate-up servants may all be ★4, as in the 空之境界 collaboration
        for entry in self.entries:
            rated = [self.data.get_servant(svt_id) for svt_id in entry["feat"]]
            self.assertTrue(all(item is not None and item.rarity >= 3 for item in rated), entry)
            if entry["type"] == "stone":
                self.assertTrue(rated, entry)
            else:
                self.assertEqual(entry["feat"], [], entry)

    def test_atlas_academy_lacks_every_added_id(self) -> None:
        overlap = [entry["id"] for entry in self.entries if self.data.banner_by_id(entry["id"]) is not None]
        self.assertEqual(overlap, [], "an id Atlas Academy has by now is dropped from the supplement")
        merged = GameData(merge_extra_banners(self.atlas, self.entries))
        self.assertEqual(len(merged.banners), len(self.data.banners) + len(self.entries))
        knk = merged.banner_by_id(OLD_BANNER["id"])
        self.assertEqual((knk.name, knk.source, knk.gacha_type), ("空境联动-两仪式", "chaldea+mooncell", "stone"))
        self.assertEqual(merged.banner_by_id(OLD_BAG["id"]).type_label, "付费圣晶石限定")
        merlin = merged.banner_by_id(5000500)
        self.assertEqual((merlin.name, merlin.featured_svt_ids), ("终章所罗门-梅林", (500800,)))
        self.assertEqual(merged.banner_by_id(self.atlas["gachas"][0]["id"]).source, BANNER_SOURCE_ATLAS)

    def test_fills_only_touch_banners_without_a_list(self) -> None:
        self.assertEqual(len(self.fills), len(self.raw["filled"]), "nothing in the file is malformed")
        self.assertGreaterEqual(len(self.fills), 2000)
        atlas = {entry["id"]: entry for entry in self.atlas["gachas"]}
        added = {entry["id"] for entry in self.entries}
        for fill in self.fills:
            entry = atlas.get(fill["id"])
            self.assertIsNotNone(entry, fill)
            self.assertFalse(entry["feat"], fill)
            self.assertEqual(entry["type"], "stone", fill)
            self.assertNotIn(fill["id"], added, fill)
            for svt_id in fill.get("feat", []):
                self.assertIsNotNone(self.data.get_servant(svt_id), fill)
        merged = GameData(merge_extra_banners(self.atlas, self.entries, self.fills))
        with_list = next(fill for fill in self.fills if fill.get("feat") and fill.get("title"))
        banner = merged.banner_by_id(with_list["id"])
        self.assertEqual(
            (banner.featured_svt_ids, banner.display_name, banner.is_pickup, banner.source),
            (tuple(with_list["feat"]), with_list["title"], True, BANNER_SOURCE_ATLAS),
        )
        flag_only = next(fill for fill in self.fills if fill.get("pickup") and not fill.get("feat"))
        banner = merged.banner_by_id(flag_only["id"])
        self.assertEqual((banner.featured_svt_ids, banner.is_pickup), ((), True), "a daily part of an event: no list, but a pickup banner")
        self.assertTrue(any(fill["src"] == "mooncell" for fill in self.raw["filled"] if fill.get("feat")))
        # every list-less Atlas Academy banner before the lists began is accounted for, the
        # newbie summon aside
        early = [
            entry
            for entry in self.atlas["gachas"]
            if entry["type"] == "stone" and not entry["feat"] and entry["id"] > 101 and entry["open"] < 1_753_600_000 and "剧情" not in entry["name"]
        ]
        touched = {fill["id"] for fill in self.fills} | {entry["id"] for entry in early if "推荐召唤" in entry["name"]}
        self.assertTrue(all(entry["id"] in touched for entry in early), [entry["name"] for entry in early if entry["id"] not in touched][:5])


if __name__ == "__main__":
    unittest.main()
