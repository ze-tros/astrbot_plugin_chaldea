"""Tests for the whole-history numbers the game keeps in the login response.

``userGacha`` records the summon counter of every banner the account ever pulled on and
``userSvtCollection`` (the in-game 图鉴) how many copies of each servant were ever obtained.
Together they are the full account history; the per-pull 召唤履历 only reaches back about
two months.
"""

from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests.framework_stub import ensure_framework_stubs

ensure_framework_stubs()

from core.account import (  # noqa: E402
    GACHA_FRIEND,
    GACHA_LUCKY_BAG,
    GACHA_PICKUP,
    GACHA_STORY,
    GACHA_UNKNOWN,
    SNAPSHOT_VERSION,
    banner_category,
    collection_totals,
    is_friend_gacha,
    parse_toplogin,
    summarize_counts,
    table_sizes,
)
from core.cards import (  # noqa: E402
    build_account_context,
    build_gacha_counts_context,
    gacha_counts_text,
)
from core.gacha import KIND_EQUIP, KIND_SERVANT  # noqa: E402
from core.gacha_cards import (  # noqa: E402
    analysis_text,
    build_analysis_context,
    build_five_context,
    build_pity_context,
    build_record_context,
    build_trend_context,
    five_text,
    history_lead,
    pity_text,
    record_text,
    summon_statistics,
    trend_text,
)
from core.analysis import analyze, luck_grade  # noqa: E402
from core.gamedata import Banner, GameData, merge_extra_banners, parse_extra_banners  # noqa: E402
from tests.fixtures import CASTORIA_BANNER, CASTORIA_RERUN, FILLER_CE, GSSR_BANNER, HAKUNO_BANNER, WEEKLY_BANNER, make_snapshot  # noqa: E402
from tests.test_account import SERVER_TIME, USER_ID, toplogin_payload  # noqa: E402
from tests.test_gacha_extra import OLD_BAG, OLD_BANNER  # noqa: E402

FRIEND_GACHA = 1
UNKNOWN_BANNER = 999
ACCOUNT = {"name": "国服主号", "server": "android"}


def history_payload(*, totals: bool = True) -> dict:
    """The toplogin fixture plus the 图鉴 table and every kind of banner counter."""
    data = toplogin_payload()
    replaced = data["cache"]["replaced"]
    replaced["userSvtCollection"] = [
        {"userId": USER_ID, "svtId": 504500, "status": 2, "getNum": 2, "totalGetNum": 3 if totals else 0, "treasureDeviceLv1": 2, "createdAt": 1_100_000, "updatedAt": 1_800_000},
        {"userId": USER_ID, "svtId": 102200, "status": 2, "getNum": 1, "totalGetNum": 1 if totals else 0, "createdAt": 1_050_000, "updatedAt": 0},
        # obtained twice, never summoned: exchanged or gifted, and no longer in the box
        {"userId": USER_ID, "svtId": 100100, "status": 2, "getNum": 0, "totalGetNum": 2 if totals else 0, "createdAt": 900_000, "updatedAt": 1_200_000},
        # met as an enemy or support only: not contracted
        {"userId": USER_ID, "svtId": 302400, "status": 1, "totalGetNum": 0},
        # an enemy-only 图鉴 entry and a servant the game data does not know
        {"userId": USER_ID, "svtId": 9935400, "status": 2, "totalGetNum": 9},
        {"userId": USER_ID, "svtId": 9999999, "status": 2, "totalGetNum": 4},
        "junk",
    ]
    replaced["userGacha"] += [
        {"userId": USER_ID, "gachaId": FRIEND_GACHA, "num": 4000, "createdAt": 1_560_000},
        {"userId": USER_ID, "gachaId": GSSR_BANNER, "num": 11, "createdAt": 1_600_000},
        {"userId": USER_ID, "gachaId": UNKNOWN_BANNER, "num": 5, "createdAt": 1_570_000},
    ]
    return data


def servant_card(index: int, svt_id: int, np: int, created_at: int) -> dict:
    """A ``userSvt`` row as the game sends it; ``createdAt`` is when the card's first copy arrived."""
    return {
        "id": index, "svtId": svt_id, "limitCount": 0, "lv": 1, "exp": 0,
        "skillLv1": 1, "skillLv2": 1, "skillLv3": 1, "treasureDeviceLv1": np,
        "exceedCount": 0, "hp": 1, "atk": 1, "isLock": 0, "createdAt": created_at,
    }


CASTER_FIRST_COPY = 1_510_000
OFF_BANNER_FIVE = 302000
UNPLACED_FIVE = 704700


def restored_payload() -> dict:
    """``history_payload`` dated the way the game dates summons older than the history.

    The Caster banner's 300 summons before the records gave one pickup ★5 (504500, dated by its
    first card) and one off-banner ★5 (302000); the banner's pickup counter agrees. The 福袋 gave
    500300. 704700 was summoned before every counter the account still has, and 100100 was
    exchanged: obtained, never summoned.
    """
    data = history_payload()
    replaced = data["cache"]["replaced"]
    replaced["userSvt"] = [
        servant_card(1, 504500, 3, CASTER_FIRST_COPY),
        servant_card(2, OFF_BANNER_FIVE, 1, 1_515_000),
        servant_card(3, 100200, 2, 1_512_000),
        servant_card(4, UNPLACED_FIVE, 2, 900_000),
        {"id": 5, "svtId": 9400340, "limitCount": 0, "lv": 20, "exp": 0, "isLock": 0, "createdAt": 1_513_000},
        servant_card(6, 500300, 1, 1_600_030),
    ]
    replaced["userSvtCollection"] = [
        {"userId": USER_ID, "svtId": 504500, "status": 2, "getNum": 3, "totalGetNum": 3, "treasureDeviceLv1": 3, "createdAt": 1_100_000, "updatedAt": 1_800_000},
        {"userId": USER_ID, "svtId": OFF_BANNER_FIVE, "status": 2, "getNum": 1, "totalGetNum": 1, "treasureDeviceLv1": 1, "createdAt": 1_515_000, "updatedAt": 1_515_000},
        {"userId": USER_ID, "svtId": 500300, "status": 2, "getNum": 1, "totalGetNum": 1, "treasureDeviceLv1": 1, "createdAt": 1_600_030, "updatedAt": 1_600_030},
        {"userId": USER_ID, "svtId": UNPLACED_FIVE, "status": 2, "getNum": 2, "totalGetNum": 2, "treasureDeviceLv1": 2, "createdAt": 900_000, "updatedAt": 900_000},
        # exchanged twice, never summoned
        {"userId": USER_ID, "svtId": 100100, "status": 2, "getNum": 0, "totalGetNum": 2, "createdAt": 900_000, "updatedAt": 1_200_000},
        {"userId": USER_ID, "svtId": 100200, "status": 2, "getNum": 2, "totalGetNum": 2, "treasureDeviceLv1": 2, "createdAt": 1_512_000, "updatedAt": 1_512_000},
        {"userId": USER_ID, "svtId": 302400, "status": 1, "totalGetNum": 0},
    ]
    replaced["userGachaPickupCollateral"] = [
        # the Caster banner gave 3 pickup ★5, 7 summons before its last one
        {"userId": USER_ID, "gachaPickupCollateralGroupId": 1, "type": 1, "rarity": 5, "stackLoseNum": 7, "getNum": 3, "createdAt": 1_500_000, "updatedAt": 1_520_000},
    ]
    replaced["userGachaExtraCount"] = [
        {"userId": USER_ID, "extraGroupId": 1, "count": 3, "createdAt": 1_502_000, "updatedAt": 1_519_000},
    ]
    return data


def local_svg_of(ctx: dict) -> str:
    return ctx["chartSvg"]


def day(stamp: int) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(stamp))


class HistoryCase(unittest.TestCase):
    def setUp(self) -> None:
        self.data = GameData(make_snapshot())
        self.snapshot = parse_toplogin(history_payload(), self.data, now=SERVER_TIME)


class CollectionParsingTests(HistoryCase):
    def test_obtained_servants_with_their_totals(self) -> None:
        self.assertEqual(SNAPSHOT_VERSION, 3)
        self.assertEqual(self.snapshot["version"], SNAPSHOT_VERSION)
        rows = {row["svt_id"]: row for row in self.snapshot["collection"]}
        self.assertEqual(sorted(rows), [100100, 102200, 504500], "met-only, enemy-only and unknown entries stay out")
        self.assertEqual(
            rows[504500],
            {"svt_id": 504500, "total_get": 3, "get_num": 2, "np_max": 2, "first_at": 1_100_000, "last_at": 1_800_000},
        )
        self.assertEqual((rows[100100]["total_get"], rows[100100]["get_num"], rows[100100]["first_at"]), (2, 0, 900_000))
        # the enemy-only entry and the unknown servant: counted, so a card can say so
        self.assertEqual(self.snapshot["collection_skipped"], 2)
        self.assertTrue(self.snapshot["has_summon_counts"], "the 图鉴 tells summoned copies from exchanged ones")

    def test_missing_table_leaves_the_collection_empty(self) -> None:
        snapshot = parse_toplogin(toplogin_payload(), self.data, now=SERVER_TIME)
        self.assertEqual((snapshot["collection"], snapshot["collection_skipped"]), ([], 0))
        self.assertEqual(summon_statistics(snapshot, self.data), None)
        self.assertEqual(summon_statistics(None, self.data), None)

    def test_banner_categories(self) -> None:
        got = [(row["gacha_id"], row["category"]) for row in self.snapshot["gacha_counts"]]
        self.assertEqual(
            got,
            [
                (GSSR_BANNER, GACHA_LUCKY_BAG),
                (UNKNOWN_BANNER, GACHA_UNKNOWN),
                (FRIEND_GACHA, GACHA_FRIEND),
                (HAKUNO_BANNER, GACHA_PICKUP),
                (CASTORIA_BANNER, GACHA_PICKUP),
            ],
        )
        story = Banner(5001234, "剧情召唤", "stone", 0, 1, ())
        pickup = Banner(5001234, "", "stone", 0, 1, (1,))
        named = Banner(5001234, "新年2021推荐召唤(每日替换)", "stone", 0, 1, ())
        flagged = Banner(5001234, "新年卡池0224", "stone", 0, 1, (), pickup_banner=True)
        paid = Banner(5001234, "", "chargeStone", 0, 1, (1,))
        friend = Banner(5001234, "", "friendPoint", 0, 1, ())
        self.assertEqual(banner_category(story, 5001234), GACHA_STORY)
        self.assertEqual(banner_category(pickup, 5001234), GACHA_PICKUP)
        # without a pickup list, the game's own wording and the supplement still tell a pickup banner
        self.assertEqual(banner_category(named, 5001234), GACHA_PICKUP)
        self.assertEqual(banner_category(flagged, 5001234), GACHA_PICKUP)
        self.assertEqual(banner_category(paid, 5001234), GACHA_LUCKY_BAG)
        self.assertEqual(banner_category(friend, 5001234), GACHA_FRIEND)
        self.assertEqual(banner_category(None, 5001234), GACHA_UNKNOWN)
        # ids below 100 are the friend-point and newbie summons whatever the game data says
        self.assertEqual(banner_category(pickup, 99), GACHA_FRIEND)
        self.assertEqual(banner_category(None, 99), GACHA_FRIEND)
        self.assertEqual(banner_category(pickup, 100), GACHA_PICKUP)

    def test_totals_leave_out_friend_point_summons(self) -> None:
        counts = summarize_counts(self.snapshot)
        self.assertEqual((counts["gacha_pulls"], counts["gacha_banners"]), (356, 4))
        self.assertEqual((counts["friend_point_pulls"], counts["lucky_bags"]), (4000, 1))
        self.assertEqual((counts["collection_kinds"], counts["collection_total"]), (3, 6))

    def test_snapshots_saved_before_categories_existed(self) -> None:
        legacy = {"gacha_counts": [{"gacha_id": 1, "num": 100}, {"gacha_id": 5001, "num": 330}, {"gacha_id": 0, "num": 7}]}
        counts = summarize_counts(legacy)
        self.assertEqual((counts["gacha_pulls"], counts["gacha_banners"]), (330, 1))
        self.assertEqual(counts["friend_point_pulls"], 107, "a row without a banner id is never counted as a normal summon")
        self.assertEqual((counts["lucky_bags"], counts["collection_kinds"]), (0, 0))
        self.assertTrue(is_friend_gacha({"gacha_id": 5001, "category": GACHA_FRIEND}), "the category wins over the id")
        self.assertFalse(is_friend_gacha({"gacha_id": 1, "category": GACHA_PICKUP}))

    def test_collection_totals(self) -> None:
        # ★5: two Castoria copies are still in the box, the two Saber copies are gone; 3 + 2 were ever obtained
        self.assertEqual(collection_totals(self.snapshot, self.data, 5), (2, 1, 5))
        self.assertEqual(collection_totals(self.snapshot, self.data, 4), (0, 0, None), "no ★4 was ever obtained")
        self.assertEqual(collection_totals(parse_toplogin(toplogin_payload(), self.data), self.data, 5), (0, 0, None))

    def test_no_total_is_reported_when_the_game_sends_none(self) -> None:
        without = parse_toplogin(history_payload(totals=False), self.data, now=SERVER_TIME)
        self.assertEqual(collection_totals(without, self.data, 5), (2, 1, None))

    def test_table_sizes_are_names_and_counts_only(self) -> None:
        sizes = table_sizes(history_payload())
        self.assertEqual((sizes["userGame"], sizes["userSvt"], sizes["userSvtCollection"], sizes["userGacha"]), (1, 4, 7, 5))
        self.assertNotIn("userGachaDrawHistory", sizes)
        self.assertNotIn("迦勒底", str(sizes), "row contents never reach the diagnostics")
        self.assertEqual(table_sizes({"cache": {"replaced": {"a": [1, 2]}, "updated": {"b": [1], "c": "x", "a": [1]}}}), {"a": 2, "a+": 1, "b+": 1})
        for empty in ({}, {"cache": None}, {"cache": {"replaced": []}}, None):
            with self.subTest(data=empty):
                self.assertEqual(table_sizes(empty), {})


class FiveStarCardTests(HistoryCase):
    def test_numbers_come_from_the_game_not_from_local_records(self) -> None:
        stats = summon_statistics(self.snapshot, self.data)
        self.assertEqual((stats["total_pulls"], stats["banners"], stats["friend_pulls"], stats["lucky_bags"]), (356, 4, 4000, 1))
        self.assertEqual((stats["has_total"], stats["skipped_servants"]), (True, 2))
        self.assertEqual(stats["by_rarity"][5], {"kinds": 1, "copies": 2, "total": 5, "summoned": 2})
        self.assertEqual(stats["by_rarity"][4], {"kinds": 0, "copies": 0, "total": 0, "summoned": 0})

        ctx = build_five_context({"records": []}, ACCOUNT, self.data, snapshot=self.snapshot)
        self.assertEqual((ctx["title"], ctx["subtitle"]), ("五星从者", "按游戏图鉴统计 · 共 2 位"))
        self.assertEqual(
            [(row["name"], row["rarity"], row["np"], row["copies"], row["totalGet"], row["summoned"], row["gone"], row["firstAt"]) for row in ctx["rows"]],
            [
                # dated by the servant's first card, the only copy the game dates
                ("阿尔托莉雅·卡斯特〔Caster〕", 5, 3, 2, 3, 2, False, day(1_100_000)),
                # obtained twice, never summoned, no card left: nothing to date
                ("阿尔托莉雅·潘德拉贡〔Saber〕", 5, 0, 0, 2, 0, True, ""),
            ],
        )
        self.assertEqual(
            [(tile["label"], tile["value"], tile["sub"]) for tile in ctx["tiles"]],
            [
                ("历年召唤", "356", "4 个卡池 · 不含友情点"),
                ("五星从者", "2", "持有 1 位 · 累计获得 5 张"),
                ("四星从者", "0", "持有 0 位 · 累计获得 0 张"),
                ("福袋 / 有偿", "1 次", "按卡池计"),
            ],
        )
        self.assertEqual(ctx["accountName"], "国服主号")
        text = five_text(ctx)
        self.assertIn("五星从者：按游戏图鉴统计 · 共 2 位（第 1/1 页）", text)
        self.assertIn("历年召唤 356（4 个卡池 · 不含友情点）", text)
        self.assertIn(f"★★★★★ 阿尔托莉雅·卡斯特〔Caster〕 宝具3（持有 2 张） 累计获得 3 张（召唤获得 2 张） {day(1_100_000)}", text)
        self.assertIn("★★★★★ 阿尔托莉雅·潘德拉贡〔Saber〕 宝具0（持有 0 张） 累计获得 2 张（召唤获得 0 张） 已不在从者箱", text)
        self.assertIn("来自游戏的从者图鉴", ctx["hint"])

    def test_a_date_of_the_dex_is_never_shown(self) -> None:
        # the 图鉴 row was created when the servant was only met; its earliest card dates the real obtain
        payload = history_payload()
        payload["cache"]["replaced"]["userSvtCollection"][0]["createdAt"] = 900_000
        payload["cache"]["replaced"]["userSvt"][0]["createdAt"] = 1_400_000  # the other card says 1_200_000
        snapshot = parse_toplogin(payload, self.data, now=SERVER_TIME)
        ctx = build_five_context({"records": []}, ACCOUNT, self.data, snapshot=snapshot)
        self.assertEqual(ctx["rows"][0]["firstAt"], day(1_200_000))
        # every card gone: the records date the first copy
        gone = dict(snapshot, servants=[])
        ctx = build_five_context({"records": [{"kind": "servant", "rarity": 5, "svt_id": 504500, "name": "x", "ts": 1_100_000}, {"kind": "servant", "rarity": 5, "svt_id": 504500, "name": "x", "ts": 1_050_000}]}, ACCOUNT, self.data, snapshot=gone)
        self.assertEqual(ctx["rows"][0]["firstAt"], day(1_050_000))

    def test_paging_and_the_four_star_filter(self) -> None:
        first = build_five_context({"records": []}, ACCOUNT, self.data, snapshot=self.snapshot, page_size=1)
        self.assertEqual((first["page"], first["pages"], [row["name"] for row in first["rows"]], first["nextTip"]), (1, 2, ["阿尔托莉雅·卡斯特〔Caster〕"], "fgo五星 2"))
        second = build_five_context({"records": []}, ACCOUNT, self.data, snapshot=self.snapshot, page_size=1, page=2)
        self.assertEqual((second["page"], second["nextTip"]), (2, ""))
        four = build_five_context({"records": []}, ACCOUNT, self.data, snapshot=self.snapshot, min_rarity=4, page_size=1)
        self.assertEqual((four["title"], four["nextTip"]), ("四星以上从者", "fgo五星 2 4星"))

    def test_without_a_total_only_what_is_held_is_shown(self) -> None:
        without = parse_toplogin(history_payload(totals=False), self.data, now=SERVER_TIME)
        ctx = build_five_context({"records": []}, ACCOUNT, self.data, snapshot=without)
        self.assertEqual([(tile["label"], tile["sub"]) for tile in ctx["tiles"]][:3], [("历年召唤", "4 个卡池 · 不含友情点"), ("五星从者", "持有 1 位"), ("四星从者", "持有 0 位")])
        self.assertEqual([row["totalGet"] for row in ctx["rows"]], [None])
        self.assertEqual([row["name"] for row in ctx["rows"]], ["阿尔托莉雅·卡斯特〔Caster〕"], "only what is held is left to list")
        self.assertNotIn("累计获得", five_text(ctx))

    def test_local_records_do_not_mix_into_the_collection_numbers(self) -> None:
        # 100100 shows the game's two copies ever obtained; records of other servants add nothing
        ctx = build_five_context({"records": [{"kind": "servant", "rarity": 5, "svt_id": 500300, "name": "玉藻前〔Caster〕", "ts": 1}]}, ACCOUNT, self.data, snapshot=self.snapshot)
        self.assertEqual([row["name"] for row in ctx["rows"]], ["阿尔托莉雅·卡斯特〔Caster〕", "阿尔托莉雅·潘德拉贡〔Saber〕"])


class GachaCountsCardTests(HistoryCase):
    def test_whole_banner_history_newest_first(self) -> None:
        ctx = build_gacha_counts_context(self.snapshot, self.data)
        self.assertEqual((ctx["totalPulls"], ctx["bannerCount"], ctx["sortedByMost"]), (356, 4, False))
        self.assertEqual([row["gachaId"] for row in ctx["rows"]], [GSSR_BANNER, UNKNOWN_BANNER, FRIEND_GACHA, HAKUNO_BANNER, CASTORIA_BANNER])
        self.assertEqual([row["category"] for row in ctx["rows"]], [GACHA_LUCKY_BAG, GACHA_UNKNOWN, GACHA_FRIEND, GACHA_PICKUP, GACHA_PICKUP])
        self.assertEqual([row["name"] for row in ctx["rows"]][1:3], ["卡池 999", "卡池 1"], "unknown banners keep their id")
        self.assertEqual([row["friend"] for row in ctx["rows"]], [False, False, True, False, False])
        self.assertEqual([row["recordedAt"] for row in ctx["rows"]][3:], [day(1_550_000), day(1_500_000)])
        self.assertEqual(
            [(item["label"], item["value"]) for item in ctx["summary"]],
            [("推荐召唤", "340 抽"), ("福袋 / 有偿", "1 次 · 11 抽"), ("未知卡池", "1 个 · 5 抽"), ("友情点", "4,000 抽 · 不计入合计")],
        )
        self.assertIn("toplogin 的 userGacha 表", ctx["subtitle"])
        text = gacha_counts_text(ctx)
        self.assertIn("共 356 抽，涉及 4 个卡池", text)
        self.assertIn("推荐召唤 340 抽 · 福袋 / 有偿 1 次 · 11 抽 · 未知卡池 1 个 · 5 抽 · 友情点 4,000 抽 · 不计入合计", text)
        self.assertIn("[未知卡池] 卡池 999", text)
        self.assertIn("[友情点] 卡池 1", text)
        self.assertIn("新人御主冲刺福袋召唤", text)

    def test_most_pulls_first_and_paging(self) -> None:
        # by pulls, with the friend-point counter (4,000) kept at the end
        ctx = build_gacha_counts_context(self.snapshot, self.data, most=True, page_size=2)
        self.assertEqual([row["gachaId"] for row in ctx["rows"]], [CASTORIA_BANNER, GSSR_BANNER])
        self.assertTrue(ctx["sortedByMost"])
        self.assertEqual(ctx["nextTip"], "fgo卡池统计 2 最多")
        second = build_gacha_counts_context(self.snapshot, self.data, most=True, page_size=2, page=2)
        self.assertEqual([row["gachaId"] for row in second["rows"]], [HAKUNO_BANNER, UNKNOWN_BANNER])
        self.assertEqual(second["nextTip"], "fgo卡池统计 3 最多")
        last = build_gacha_counts_context(self.snapshot, self.data, most=True, page_size=2, page=3)
        self.assertEqual(([row["gachaId"] for row in last["rows"]], last["nextTip"]), ([FRIEND_GACHA], ""))
        by_time = build_gacha_counts_context(self.snapshot, self.data, page_size=2)
        self.assertEqual(by_time["nextTip"], "fgo卡池统计 2")

    def test_story_and_missing_banners_in_the_summary(self) -> None:
        snapshot = dict(self.snapshot)
        snapshot["gacha_counts"] = [
            {"gacha_id": 5001234, "num": 20, "category": GACHA_STORY},
            {"gacha_id": 1, "num": 30},
        ]
        ctx = build_gacha_counts_context(snapshot, self.data)
        self.assertEqual((ctx["totalPulls"], ctx["bannerCount"]), (20, 1))
        self.assertEqual([(row["name"], row["categoryLabel"], row["friend"]) for row in ctx["rows"]], [("卡池 5001234", "剧情 / 常驻", False), ("卡池 1", "友情点", True)])
        self.assertEqual([(item["label"], item["value"]) for item in ctx["summary"]], [("推荐召唤", "0 抽"), ("剧情 / 常驻", "20 抽"), ("友情点", "30 抽 · 不计入合计")])
        empty = build_gacha_counts_context({"gacha_counts": []}, self.data)
        self.assertEqual((empty["totalPulls"], empty["bannerCount"], empty["rows"], empty["nextTip"]), (0, 0, [], ""))

    def test_a_banner_the_data_learned_later_is_classified_by_itself(self) -> None:
        # an older sync stored "unknown" for these ids; the supplement knows them now, no new sync needed
        data = GameData(merge_extra_banners(make_snapshot(), parse_extra_banners([OLD_BANNER, OLD_BAG])))
        snapshot = dict(self.snapshot)
        snapshot["gacha_counts"] = [
            {"gacha_id": OLD_BANNER["id"], "num": 20, "created_at": 1_580_000, "category": GACHA_UNKNOWN},
            {"gacha_id": OLD_BAG["id"], "num": 11, "created_at": 1_590_000, "category": GACHA_UNKNOWN},
        ]
        ctx = build_gacha_counts_context(snapshot, data)
        self.assertEqual(
            [(row["name"], row["categoryLabel"]) for row in ctx["rows"]],
            [("空境联动-两仪式", "推荐召唤"), ("2017新年福袋", "福袋 / 有偿")],
        )
        self.assertEqual(
            [(item["label"], item["value"]) for item in ctx["summary"]],
            [("推荐召唤", "20 抽"), ("福袋 / 有偿", "1 次 · 11 抽"), ("友情点", "0 抽 · 不计入合计")],
        )
        self.assertIn("空境联动-两仪式", gacha_counts_text(ctx))
        self.assertNotIn("未知卡池", gacha_counts_text(ctx))

    def test_account_card_uses_the_same_total(self) -> None:
        ctx = build_account_context(ACCOUNT, self.snapshot, now=SERVER_TIME)
        tiles = {stat["label"]: (stat["value"], stat["sub"]) for stat in ctx["counts"]}
        self.assertEqual(tiles["历年召唤"], ("356", "4 个卡池 · 不含友情点"))
        self.assertNotIn("游戏内召唤", tiles)


def summons(total: int, *fives_at: int, banner_id: int = CASTORIA_BANNER, start: int = 1_800_000) -> list[dict]:
    """``total`` recorded pulls a second apart on one banner; the given positions are ★5 servants."""
    records = [
        {"ts": start + index, "svt_id": FILLER_CE, "name": "测试礼装", "rarity": 3, "kind": KIND_EQUIP, "banner_id": banner_id, "n": 0, "time_exact": True}
        for index in range(total)
    ]
    for at in fives_at:
        records[at - 1] = {"ts": start + at - 1, "svt_id": 504500, "name": "x", "rarity": 5, "kind": KIND_SERVANT, "banner_id": banner_id, "n": 0, "time_exact": True}
    return records


class TrendHistoryTests(HistoryCase):
    """The rate curve over the whole account: one point per earlier banner, then the recorded pulls."""

    def setUp(self) -> None:
        super().setUp()
        # 30 recorded pulls on the Caster banner, two of them ★5 servants (at pulls 6 and 20)
        self.result = analyze(summons(30, 6, 20), self.data)

    def test_what_is_left_of_each_banner_counter(self) -> None:
        history = history_lead(self.result, self.snapshot, self.data)
        self.assertTrue(history["usable"])
        # oldest first (by the date the game created each record); what the records cover
        # is taken off that banner's counter
        self.assertEqual(
            [(row["gacha_id"], row["pulls"], row["name"]) for row in history["banners"]],
            [
                (CASTORIA_BANNER, 300, "「冠位戴冠战：Caster」 阿尔托莉雅·卡斯特推荐召唤"),
                (HAKUNO_BANNER, 10, "限时 岸波白野推荐召唤"),
                (UNKNOWN_BANNER, 5, "卡池 999"),
                (GSSR_BANNER, 11, "新人御主冲刺福袋召唤"),
            ],
        )
        # both copies the 图鉴 counts as summoned are on record: none came out of the earlier pulls
        self.assertEqual((history["pulls"], history["five"], history["unplaced"]), (326, 0, []))
        self.assertEqual((history["account_pulls"], history["account_five"]), (356, 2), "summoned copies, not every copy ever obtained")
        self.assertEqual(history_lead(self.result, None, self.data), None)
        self.assertEqual(history_lead(self.result, parse_toplogin(toplogin_payload(), self.data), self.data), None)

    def test_curve_covers_the_whole_account(self) -> None:
        # dated account data: the earlier banners gave 3 ★5 servants, 2 copies belong to no banner
        snapshot = parse_toplogin(restored_payload(), self.data, now=SERVER_TIME)
        ctx = build_trend_context(self.result, ACCOUNT, self.data, snapshot=snapshot, now=SERVER_TIME)
        self.assertEqual(ctx["subtitle"], "累计出率，含更早的卡池")
        lead = ctx["lead"]
        self.assertEqual((lead["banners"], lead["pulls"], lead["five"], lead["unattributed"]), (4, 326, 5, 2))
        self.assertAlmostEqual(lead["rate"], 5 / 326 * 100)
        self.assertEqual(
            [(row["name"], row["pulls"], row["five"], row["isBag"]) for row in lead["biggest"]],
            [
                ("「冠位戴冠战：Caster」 阿尔托莉雅·卡斯特推荐召唤", 300, 2, False),
                ("新人御主冲刺福袋召唤", 11, 1, True),
                ("限时 岸波白野推荐召唤", 10, 0, False),
                ("卡池 999", 5, 0, False),
            ],
        )
        stats = {stat["label"]: (stat["value"], stat["sub"]) for stat in ctx["stats"]}
        self.assertEqual(stats["累计五星从者出率"], ("1.966%", "期望 1% · 高出 0.966 个百分点"))  # 7 of 356
        self.assertEqual(stats["累计抽数"], ("356抽", "平均 50.9 抽出 1 个五星从者"))
        # ★5 essences of the earlier pulls are counted from the cards still held: a lower bound
        self.assertEqual(stats["累计五星从者"], ("7骑", "礼装 ≥1 · 期望 3.6 个"))

        # a hollow dot at the end of every earlier banner, at the rate that banner reached; the
        # copies that belong to no banner ride on the first of them, so the solid line starts
        # where the dashed one ends and nothing joins along the way
        from core.analysis import cumulative_rate

        curve_points = cumulative_rate(self.result["records"])["points"]
        svg = ctx["chartSvg"]
        self.assertEqual(svg.count('class="lead-mark"'), 4)
        lead_points = svg.split('<polyline class="lead" points="')[1].split('"/>')[0].split()
        solid_points = svg.split('<polyline class="line" points="')[1].split('"/>')[0].split()
        self.assertEqual(len(lead_points), 4)
        self.assertEqual(len(solid_points), 1 + len(curve_points), "the join plus every point of the recorded curve")
        # 300 pulls with 2 ★5 and the 2 that belong to no banner, then 15 without: the line
        # steps down instead of staying flat
        self.assertNotEqual(lead_points[0].split(",")[1], lead_points[2].split(",")[1])
        self.assertNotIn("rise", svg)

        # the recorded ★5 sit at pull 326 + 20 and 326 + 6 of the whole account, newest first;
        # the restored ones follow, dated by their card instead of placed at a pull
        recent = ctx["recentFives"]
        self.assertEqual([(row["pull"], row["name"]) for row in recent[:2]], [(346, "x"), (332, "x")])
        self.assertEqual(
            [(row["name"], row["tag"], row["banner"]) for row in recent[2:]],
            [
                ("玉藻前〔Caster〕", "UP", "新人御主冲刺福袋召唤"),
                ("阿尔托莉雅·潘德拉贡〔Lancer〕", "歪", "「冠位戴冠战：Caster」 阿尔托莉雅·卡斯特推荐召唤"),
                ("阿尔托莉雅·卡斯特〔Caster〕", "UP", "「冠位戴冠战：Caster」 阿尔托莉雅·卡斯特推荐召唤"),
                ("阿尔托莉雅·卡斯特〔Berserker〕", "-", "卡池未记录"),
                ("阿尔托莉雅·卡斯特〔Berserker〕", "-", "卡池未记录"),
            ],
        )
        self.assertEqual(recent[-1]["date"], "时间未记录", "a copy the pickup counter placed has no date")
        self.assertEqual((ctx["localPulls"], ctx["localFive"]), (30, 2))
        self.assertIn('<line class="split" x1="', svg, "a divider where the recorded pulls begin")
        self.assertNotIn('class="split"', local_svg_of(build_trend_context(self.result, ACCOUNT, self.data, now=SERVER_TIME)))
        # the luck badge is graded on the whole account, not on the last two months
        self.assertEqual(ctx["luck"], luck_grade(356 / 7, 356))
        self.assertIn("召唤履历保留期之前的 4 个卡池", ctx["historyNote"])
        self.assertIn("五星从者 3 个来自各卡池的 UP 计数", ctx["historyNote"])
        self.assertIn("另有 2 张五星从者归不到具体卡池，计入总数，算作最早获得的：折线从它们起步", ctx["historyNote"])
        self.assertNotIn("估算", ctx["historyNote"])
        self.assertEqual(ctx["checkpoints"][-1], "第 356 抽 1.966%")
        # the first point carries the 2 copies besides its own 2: 4 of 300
        self.assertEqual(ctx["checkpoints"][0], "第 300 抽 1.333%")
        self.assertEqual(lead_points[-1], solid_points[0])

        text = trend_text(ctx)
        self.assertIn("累计五星从者出率 1.966%（期望 1% · 高出 0.966 个百分点）", text)
        self.assertIn("更早的卡池：4 个，共 326 抽，五星从者 5 个，出率 1.534%（每个卡池一个点，按游戏计数）；之后是本地记录的 30 抽", text)
        self.assertIn("    300 抽 「冠位戴冠战：Caster」 阿尔托莉雅·卡斯特推荐召唤（五星从者 2 个）", text)
        self.assertIn("    11 抽 新人御主冲刺福袋召唤（五星从者 1 个）（福袋 / 有偿）", text)
        self.assertIn("    10 抽 限时 岸波白野推荐召唤（五星从者 0 个）", text)
        self.assertIn("    5 抽 卡池 999（五星从者 0 个）", text)
        self.assertIn("第 332 抽", text, "the recorded ★5 are numbered within the whole account")
        self.assertIn("阿尔托莉雅·卡斯特〔Caster〕（UP）「冠位戴冠战：Caster」 阿尔托莉雅·卡斯特推荐召唤", text)
        self.assertIn("时间未记录 阿尔托莉雅·卡斯特〔Berserker〕（-）卡池未记录", text)

    def test_many_copies_on_the_first_point_raise_the_axis(self) -> None:
        # an old account: 40 copies belong to no banner, and the first banner on record is small.
        # Laid on its point they start the curve far above the axis the rest of the curve needs;
        # the axis follows them, or the start they are there to show would be out of the picture
        payload = restored_payload()
        for row in payload["cache"]["replaced"]["userSvtCollection"]:
            if row["svtId"] == UNPLACED_FIVE:
                row["getNum"] = row["totalGetNum"] = 40
        ctx = build_trend_context(self.result, ACCOUNT, self.data, snapshot=parse_toplogin(payload, self.data, now=SERVER_TIME), now=SERVER_TIME)
        self.assertEqual(ctx["lead"]["unattributed"], 40)
        self.assertEqual({stat["label"]: stat["value"] for stat in ctx["stats"]}["累计五星从者出率"], "12.640%")  # 45 of 356
        self.assertGreaterEqual(float(ctx["yMax"].rstrip("%")), (2 + 40) / 300 * 100)
        self.assertEqual((ctx["clippedPulls"], ctx["checkpoints"][0]), (0, "第 300 抽 14.000%"))

    def test_without_records_the_restored_banners_are_the_curve(self) -> None:
        # an account synced before any history was fetched still has its whole curve
        empty = analyze([], self.data)
        snapshot = parse_toplogin(restored_payload(), self.data, now=SERVER_TIME)
        ctx = build_trend_context(empty, ACCOUNT, self.data, snapshot=snapshot, now=SERVER_TIME)
        # with nothing on record every summon is an earlier one: all 3 pickup ★5 of the Caster
        # banner count, and so do the 2 copies that belong to no banner
        self.assertEqual((ctx["lead"]["pulls"], ctx["lead"]["five"], ctx["lead"]["unattributed"], ctx["localPulls"]), (356, 7, 2, 0))
        self.assertEqual(
            {stat["label"]: stat["value"] for stat in ctx["stats"]},
            {"累计五星从者出率": "1.966%", "累计抽数": "356抽", "累计五星从者": "7骑"},
        )
        self.assertEqual(ctx["chartSvg"].count('class="lead-mark"'), 4, "the four banners")
        self.assertNotIn('class="split"', ctx["chartSvg"], "nothing is on record, so there is nothing to divide")
        self.assertIn('class="end"', ctx["chartSvg"], "the final rate is still marked")

    def test_local_only_and_without_account_data(self) -> None:
        local = build_trend_context(self.result, ACCOUNT, self.data, now=SERVER_TIME)
        self.assertEqual((local["lead"], local["historyNote"], local["subtitle"]), (None, "", "累计出率按本地记录"))
        self.assertNotIn('class="lead"', local["chartSvg"])
        self.assertEqual({stat["label"]: stat["value"] for stat in local["stats"]}["累计抽数"], "30抽")

        only_local = build_trend_context(self.result, ACCOUNT, self.data, now=SERVER_TIME, snapshot=self.snapshot, include_history=False)
        self.assertEqual((only_local["lead"], only_local["historyNote"], only_local["subtitle"]), (None, "", "累计出率（仅本地记录）"))
        self.assertNotIn('class="lead"', only_local["chartSvg"])
        self.assertEqual([row["pull"] for row in only_local["recentFives"]], [20, 6])
        self.assertEqual({stat["label"]: stat["value"] for stat in only_local["stats"]}["累计五星从者出率"], "6.667%")

    def test_when_the_stretch_cannot_be_drawn(self) -> None:
        # the 图鉴 tells neither summoned nor obtained copies: the pulls are known, their rate is not
        payload = restored_payload()
        for row in payload["cache"]["replaced"]["userSvtCollection"]:
            row.pop("getNum", None)
            row["totalGetNum"] = 0
        without = parse_toplogin(payload, self.data, now=SERVER_TIME)
        history = history_lead(self.result, without, self.data)
        self.assertEqual((history["pulls"], history["five"], history["usable"]), (326, None, False))
        ctx = build_trend_context(self.result, ACCOUNT, self.data, now=SERVER_TIME, snapshot=without)
        self.assertEqual(ctx["lead"], None)
        self.assertIn("图鉴没有召唤获得的张数", ctx["historyNote"])
        self.assertNotIn('class="lead"', ctx["chartSvg"])
        self.assertEqual({stat["label"]: stat["value"] for stat in ctx["stats"]}["累计抽数"], "30抽")

        # the records already cover every pull the game counted
        covered = dict(self.snapshot, gacha_counts=[{"gacha_id": CASTORIA_BANNER, "num": 30, "created_at": 1, "category": "pickup"}])
        history = history_lead(self.result, covered, self.data)
        self.assertEqual((history["banners"], history["pulls"], history["five"], history["usable"]), ([], 0, 0, False))
        ctx = build_trend_context(self.result, ACCOUNT, self.data, now=SERVER_TIME, snapshot=covered)
        self.assertIn("没有更早的卡池可以补", ctx["historyNote"])
        self.assertEqual(ctx["lead"], None)

    def test_account_data_older_than_the_counters_says_so(self) -> None:
        # account data from before v3: no pickup counters and no craft essence dates
        snapshot = dict(self.snapshot, version=2)
        snapshot["equips"] = [{key: value for key, value in entry.items() if key != "created_at"} for entry in self.snapshot["equips"]]
        history = history_lead(self.result, snapshot, self.data)
        self.assertEqual((history["pulls"], history["stale"]), (326, True))
        ctx = build_trend_context(self.result, ACCOUNT, self.data, now=SERVER_TIME, snapshot=snapshot)
        self.assertEqual(ctx["stats"][2]["sub"], "礼装 0（本地记录） · 期望 3.6 个")
        self.assertIn("发送 fgo同步 可补全", ctx["historyNote"])

    def test_friend_point_counters_never_join_the_curve(self) -> None:
        snapshot = dict(self.snapshot)
        snapshot["gacha_counts"] = snapshot["gacha_counts"] + [
            {"gacha_id": 7, "num": 5000, "created_at": 1, "category": "friend"}
        ]
        self.assertEqual(history_lead(self.result, snapshot, self.data)["pulls"], 326)

    def test_records_of_banners_the_counters_do_not_list(self) -> None:
        # pulls recorded for a banner the account's counters do not list still count, after the earlier banners
        result = analyze(summons(30, 6, 20) + summons(5, banner_id=WEEKLY_BANNER, start=1_900_000), self.data)
        history = history_lead(result, self.snapshot, self.data)
        self.assertEqual(history["pulls"], 326)
        self.assertEqual(history["five"], 0)
        ctx = build_trend_context(result, ACCOUNT, self.data, now=SERVER_TIME, snapshot=self.snapshot)
        self.assertEqual((ctx["localPulls"], ctx["stats"][1]["value"]), (35, "361抽"))
        self.assertEqual(ctx["stats"][0]["value"], "0.554%")  # 2 of 361


class RestoredRecordTests(HistoryCase):
    """`fgo记录` with the summons older than the history merged in at their dates."""

    def setUp(self) -> None:
        super().setUp()
        self.snapshot = parse_toplogin(restored_payload(), self.data, now=SERVER_TIME)
        self.result = analyze(summons(30, 6, 20), self.data)

    def test_older_servants_join_the_list_by_date(self) -> None:
        first = build_record_context(self.result, ACCOUNT, self.data, snapshot=self.snapshot)
        pages = [first] + [
            build_record_context(self.result, ACCOUNT, self.data, page=page, snapshot=self.snapshot)
            for page in range(2, first["pages"] + 1)
        ]
        rows = [row for ctx in pages for row in ctx["rows"]]
        # 30 recorded pulls, then 3 earlier ★5, 1 earlier ★4 and the 2 copies that belong to no banner
        self.assertEqual((first["total"], first["restored"], len(rows)), (36, 6, 36))
        self.assertTrue(all(row["source"] == "" for row in rows[:30]), "the recorded pulls come first, newest first")
        caster = "「冠位戴冠战：Caster」 阿尔托莉雅·卡斯特推荐召唤"
        self.assertEqual(
            [(row["name"], row["tag"], row["source"], row["bannerName"]) for row in rows[30:]],
            [
                ("玉藻前〔Caster〕", "UP", "卡片时间", "新人御主冲刺福袋召唤"),
                ("阿尔托莉雅·潘德拉贡〔Lancer〕", "歪", "卡片时间", caster),
                ("阿尔托莉雅·潘德拉贡〔Alter〕", "歪", "卡片时间", caster),
                ("阿尔托莉雅·卡斯特〔Caster〕", "UP", "卡片时间", caster),
                ("阿尔托莉雅·卡斯特〔Berserker〕", "", "卡片时间", "卡池未记录"),
                ("阿尔托莉雅·卡斯特〔Berserker〕", "", "图鉴计数", "卡池未记录"),
            ],
        )
        last = rows[-1]
        self.assertEqual((last["time"], last["rarity"], last["showBanner"]), ("时间未记录", 5, True))
        text = "\n".join(record_text(ctx) for ctx in pages)
        self.assertIn("共 36 条", text)
        self.assertIn("[UP] 新人御主冲刺福袋召唤（卡片时间）", text)
        self.assertIn("时间未记录 ★★★★★ 阿尔托莉雅·卡斯特〔Berserker〕 [] 卡池未记录（图鉴计数）", text)

    def test_the_star_filter_applies_to_both_kinds(self) -> None:
        ctx = build_record_context(self.result, ACCOUNT, self.data, rarity=5, snapshot=self.snapshot)
        self.assertEqual((ctx["total"], ctx["restored"]), (7, 5), "2 on record, 3 restored with a date, 2 the 图鉴 alone counts")
        self.assertTrue(all(row["rarity"] == 5 for row in ctx["rows"]))
        four = build_record_context(self.result, ACCOUNT, self.data, rarity=4, snapshot=self.snapshot)
        self.assertEqual((four["total"], [row["name"] for row in four["rows"]]), (1, ["阿尔托莉雅·潘德拉贡〔Alter〕"]))

    def test_without_account_data_only_the_records_are_listed(self) -> None:
        ctx = build_record_context(self.result, ACCOUNT, self.data)
        self.assertEqual((ctx["total"], ctx["restored"]), (30, 0))


class WholeAccountAnalysisTests(HistoryCase):
    """`fgo抽卡` and `fgo保底` with the summons older than the history counted in."""

    RERUN_COUNTS = {"gacha_id": CASTORIA_RERUN, "num": 330, "created_at": 1_700_000, "category": "pickup", "last_pull_at": 0, "pickup_get": 2, "pickup_lose": 5}

    def setUp(self) -> None:
        super().setUp()
        # account data fetched after the recorded pulls
        self.snapshot = parse_toplogin(restored_payload(), self.data, now=1_900_000)
        self.result = analyze(summons(30, 6, 20), self.data)

    def test_totals_cover_the_whole_account(self) -> None:
        ctx = build_analysis_context(self.result, ACCOUNT, self.data, now=SERVER_TIME, snapshot=self.snapshot)
        stats = {stat["label"]: (stat["value"], stat["sub"]) for stat in ctx["stats"]}
        self.assertEqual(stats["总抽数"], ("356", "本地记录 30 · 更早 326"))
        self.assertEqual(stats["五星从者"], ("7", "礼装 0 · 更早 ≥1"))  # 5 restored, 2 of them belonging to no banner
        self.assertEqual(stats["平均出五星"], ("50.9抽", "期望 100 抽"))
        # the game's own count for the banner pulled last: 7 summons since its last pickup ★5
        self.assertEqual(stats["本池已垫"], ("7抽", "最近抽取的卡池 · 游戏内计数"))
        # the 2 that belong to no banner are counted all the same, and are nobody's pickup nor off-banner
        self.assertEqual(stats["UP / 歪"], ("4 / 1", "未知 2"))
        self.assertEqual((ctx["luck"], ctx["subtitle"]), (luck_grade(50.9, 356), f"统计 1 个卡池 · {luck_grade(50.9, 356)}"))
        self.assertIn("更早的 4 个卡池共 326 抽、五星从者 3 个", ctx["historyNote"])
        self.assertIn("另有 2 张五星从者归不到具体卡池，计入总数，算作最早获得的", ctx["historyNote"])

        # the recorded part of the banner and what the game counted for all of it
        caster = ctx["bannerRows"][0]
        self.assertEqual(
            (caster["total"], caster["gamePulls"], caster["five"], caster["earlierFive"]),
            (30, 330, 2, 2),
        )
        self.assertEqual((caster["pityFromGame"], caster["pity"], caster["toPity"], caster["lastUpPull"]), (True, 7, 323, 323))
        target = ctx["target"]
        self.assertEqual((target["fromGame"], target["counter"], target["toPity"], target["pulled"], target["complete"]), (True, 7, 323, 330, True))
        self.assertEqual((target["lastUpPull"], target["gamePulls"]), (323, 330))
        # two pickup ★5 on this banner: the counter cannot say which copies are whose, the records can
        self.assertEqual([(row["name"], row["copies"]) for row in target["targets"]], [("阿尔托莉雅·卡斯特〔Caster〕", 2), ("玉藻前〔Lancer〕", 0)])
        text = analysis_text(ctx)
        self.assertIn("总抽数 356（本地记录 30 · 更早 326）", text)
        self.assertIn("30 抽（游戏计数 330） · 五星 2（更早 2）（UP 2 / 歪 0）· 已垫 7（游戏内计数）", text)
        self.assertIn("游戏内统计 330 抽 · 已召唤与已垫为游戏内计数", text)
        self.assertNotIn("本地记录不全", text)

    def test_records_newer_than_the_account_data_keep_their_own_count(self) -> None:
        older = parse_toplogin(restored_payload(), self.data, now=SERVER_TIME)  # 29 s before the last recorded pull
        ctx = build_analysis_context(self.result, ACCOUNT, self.data, now=SERVER_TIME, snapshot=older)
        # counted from the records alone: the 10 summons since the ★5 at pull 20
        self.assertEqual((ctx["target"]["fromGame"], ctx["target"]["counter"], ctx["target"]["lastUpPull"]), (False, 10, None))
        self.assertEqual((ctx["bannerRows"][0]["pityFromGame"], ctx["bannerRows"][0]["pity"]), (False, 10))
        self.assertEqual(ctx["stats"][3]["sub"], "最近抽取的卡池")

    def test_pity_card_reads_the_game_counter(self) -> None:
        snapshot = dict(self.snapshot, gacha_counts=self.snapshot["gacha_counts"] + [self.RERUN_COUNTS])
        result = analyze(summons(30, 6, 20, banner_id=CASTORIA_RERUN), self.data)
        ctx = build_pity_context(result, ACCOUNT, now=SERVER_TIME, snapshot=snapshot, game_data=self.data)
        # 325 summons since the banner's last pickup ★5: the game is five summons from 确定召唤
        self.assertEqual((ctx["fromGame"], ctx["counter"], ctx["toPity"], ctx["pulled"], ctx["lastUpPull"]), (True, 5, 325, 330, 325))
        self.assertEqual([(row["name"], row["obtained"], row["copies"]) for row in ctx["targets"]], [("阿尔托莉雅·卡斯特〔Caster〕", True, 2)])
        self.assertEqual((ctx["complete"], ctx["gamePulls"]), (True, 330))
        text = pity_text(ctx)
        self.assertIn("本轮已召唤 5 / 330 次，距确定召唤还差 325 抽", text)
        self.assertIn("阿尔托莉雅·卡斯特〔Caster〕（已获得 ×2）", text)
        self.assertIn("游戏内统计 330 抽 · 已召唤与已垫为游戏内计数", text)
        self.assertIn("最后一次获得 UP：第 325 抽（游戏内计数）", text)
        self.assertNotIn("本地记录不全", text)
        # without account data the records alone are counted, as before
        local = build_pity_context(result, ACCOUNT, now=SERVER_TIME)
        self.assertEqual((local["fromGame"], local["counter"], local["lastUpPull"], local["gamePulls"]), (False, 10, None, None))

    def test_banner_counts_card_lists_what_each_banner_gave(self) -> None:
        snapshot = parse_toplogin(restored_payload(), self.data, now=1_900_000)
        ctx = build_gacha_counts_context(snapshot, self.data, most=True, records=self.result["records"])
        rows = {row["gachaId"]: row for row in ctx["rows"]}
        # the Caster banner: 2 ★5 before the records and 2 on record, 3 of the 4 being its pickup
        caster = rows[CASTORIA_BANNER]
        self.assertEqual((caster["num"], caster["recorded"], caster["five"], caster["upFive"], caster["offFive"]), (330, 30, 4, 3, 1))
        self.assertEqual((caster["lastUpPull"], caster["streak"], caster["ceFive"], caster["ceExact"]), (323, 7, 1, False))
        bag = rows[GSSR_BANNER]
        self.assertEqual((bag["five"], bag["upFive"], bag["offFive"], bag["lastUpPull"], bag["streak"]), (1, 1, 0, None, None))
        self.assertIsNone(rows[FRIEND_GACHA]["five"], "friend-point summons give no ★5 servant")
        self.assertEqual(ctx["fiveSummary"], {"label": "五星从者", "value": "7 张 · UP 4 / 歪 1 · 未归属 2"})
        self.assertNotIn("没有计入", ctx["note"])
        text = gacha_counts_text(ctx)
        self.assertIn("五星从者 7 张 · UP 4 / 歪 1 · 未归属 2", text)
        self.assertIn(
            "330 抽 · 「冠位戴冠战：Caster」 阿尔托莉雅·卡斯特推荐召唤（阿尔托莉雅·卡斯特〔Caster〕 / 玉藻前〔Lancer〕）"
            " · 五星从者 4（UP 3 / 歪 1） · 五星礼装 ≥1 · 最后一次 UP 第 323 抽 · 已垫 7 抽",
            text,
        )

        # without the local summons every copy is an earlier one: 3 pickup ★5 of the Caster banner and 1 off-banner
        whole = build_gacha_counts_context(snapshot, self.data, most=True)
        self.assertEqual([row["five"] for row in whole["rows"] if row["gachaId"] == CASTORIA_BANNER], [4])
        self.assertEqual(whole["fiveSummary"]["value"], "7 张 · UP 4 / 歪 1 · 未归属 2")
        # account data without card dates or counters: the copies are known, not where they came from
        bare = build_gacha_counts_context(parse_toplogin(history_payload(), self.data, now=SERVER_TIME), self.data, most=True)
        self.assertEqual((bare["fiveSummary"]["value"], [row["five"] for row in bare["rows"]]), ("2 张 · UP 0 / 歪 0 · 未归属 2", [0, 0, 0, 0, None]))
        self.assertIsNone(build_gacha_counts_context(parse_toplogin(toplogin_payload(), self.data, now=SERVER_TIME), self.data)["fiveSummary"])


if __name__ == "__main__":
    unittest.main()
