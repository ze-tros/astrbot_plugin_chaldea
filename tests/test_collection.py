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
from types import SimpleNamespace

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
    build_five_context,
    build_trend_context,
    five_text,
    history_lead,
    summon_statistics,
    trend_text,
)
from core.analysis import analyze, luck_grade  # noqa: E402
from core.gamedata import GameData  # noqa: E402
from tests.fixtures import CASTORIA_BANNER, FILLER_CE, GSSR_BANNER, HAKUNO_BANNER, WEEKLY_BANNER, make_snapshot  # noqa: E402
from tests.test_account import SERVER_TIME, USER_ID, toplogin_payload  # noqa: E402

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
        # obtained twice, none left in the box: sold or used as material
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
        self.assertEqual(SNAPSHOT_VERSION, 2)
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
        story = SimpleNamespace(gacha_type="stone", featured_svt_ids=[])
        pickup = SimpleNamespace(gacha_type="stone", featured_svt_ids=[1])
        paid = SimpleNamespace(gacha_type="chargeStone", featured_svt_ids=[1])
        friend = SimpleNamespace(gacha_type="friendPoint", featured_svt_ids=[])
        self.assertEqual(banner_category(story, 5001234), GACHA_STORY)
        self.assertEqual(banner_category(pickup, 5001234), GACHA_PICKUP)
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
        self.assertEqual(stats["by_rarity"][5], {"kinds": 1, "copies": 2, "total": 5})
        self.assertEqual(stats["by_rarity"][4], {"kinds": 0, "copies": 0, "total": 0})

        ctx = build_five_context({"records": []}, ACCOUNT, self.data, snapshot=self.snapshot)
        self.assertEqual((ctx["title"], ctx["subtitle"]), ("五星从者", "按游戏图鉴统计 · 共 2 位"))
        self.assertEqual(
            [(row["name"], row["rarity"], row["np"], row["copies"], row["totalGet"], row["gone"], row["firstAt"]) for row in ctx["rows"]],
            [
                # no date: the 图鉴 row's timestamps are not known to be obtain dates
                ("阿尔托莉雅·卡斯特〔Caster〕", 5, 3, 2, 3, False, ""),
                ("阿尔托莉雅·潘德拉贡〔Saber〕", 5, 0, 0, 2, True, ""),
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
        self.assertIn("★★★★★ 阿尔托莉雅·卡斯特〔Caster〕 宝具3（持有 2 张） 累计获得 3 张", text)
        self.assertIn("★★★★★ 阿尔托莉雅·潘德拉贡〔Saber〕 宝具0（持有 0 张） 累计获得 2 张 已不在从者箱", text)
        self.assertNotIn(day(1_100_000), text, "no obtain date is claimed")
        self.assertIn("来自游戏的从者图鉴", ctx["hint"])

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
        self.assertEqual((history["pulls"], history["five"]), (326, 3), "5 ever obtained per the 图鉴 minus the 2 on record")
        self.assertEqual((history["account_pulls"], history["account_five"]), (356, 5))
        self.assertEqual(history_lead(self.result, None, self.data), None)
        self.assertEqual(history_lead(self.result, parse_toplogin(toplogin_payload(), self.data), self.data), None)

    def test_curve_covers_the_whole_account(self) -> None:
        rate = 3 / 326 * 100
        ctx = build_trend_context(self.result, ACCOUNT, self.data, snapshot=self.snapshot, now=SERVER_TIME)
        self.assertEqual(ctx["subtitle"], "累计出率，含更早的卡池")
        lead = ctx["lead"]
        self.assertEqual((lead["banners"], lead["pulls"], lead["five"]), (4, 326, 3))
        self.assertAlmostEqual(lead["rate"], rate)
        self.assertEqual(
            [(row["name"], row["pulls"], row["isBag"]) for row in lead["biggest"]],
            [
                ("「冠位戴冠战：Caster」 阿尔托莉雅·卡斯特推荐召唤", 300, False),
                ("新人御主冲刺福袋召唤", 11, True),
                ("限时 岸波白野推荐召唤", 10, False),
                ("卡池 999", 5, False),
            ],
        )
        stats = {stat["label"]: (stat["value"], stat["sub"]) for stat in ctx["stats"]}
        self.assertEqual(stats["累计五星从者出率"], ("1.404%", "期望 1% · 高出 0.404 个百分点"))  # 5 of 356
        self.assertEqual(stats["累计抽数"], ("356抽", "平均 71.2 抽出 1 个五星从者"))
        self.assertEqual(stats["累计五星从者"], ("5骑", "礼装 0 · 期望 3.6 个"))

        # one hollow dot per earlier banner, then the solid line starting where they end
        from core.analysis import cumulative_rate

        curve_points = cumulative_rate(self.result["records"])["points"]
        svg = ctx["chartSvg"]
        self.assertEqual(svg.count('class="lead-mark"'), 4)
        self.assertIn('<polyline class="lead" points="', svg)
        lead_points = svg.split('<polyline class="lead" points="')[1].split('"/>')[0].split()
        solid_points = svg.split('<polyline class="line" points="')[1].split('"/>')[0].split()
        self.assertEqual(len(lead_points), 4)
        self.assertEqual(len(solid_points), 1 + len(curve_points), "the join plus every point of the recorded curve")
        # the ★5 dots sit at pull 326 + 6 and 326 + 20 of the whole account
        self.assertEqual(
            [row["pull"] for row in ctx["recentFives"]],
            [346, 332],
        )
        self.assertEqual((ctx["localPulls"], ctx["localFive"]), (30, 2))
        self.assertIn('<line class="split" x1="', svg, "a divider where the recorded pulls begin")
        self.assertNotIn('class="split"', local_svg_of(build_trend_context(self.result, ACCOUNT, self.data, now=SERVER_TIME)))
        # the luck badge is graded on the whole account, not on the last two months
        self.assertEqual(ctx["luck"], luck_grade(356 / 5, 356))
        self.assertIn("更早的 4 个卡池", ctx["historyNote"])
        self.assertIn("只有总数 3 个", ctx["historyNote"])
        self.assertIn("是估算", ctx["historyNote"])
        self.assertEqual(ctx["checkpoints"][-1], "第 356 抽 1.404%")
        self.assertEqual(ctx["checkpoints"][0], f"第 300 抽 {rate:.3f}%")
        self.assertEqual(lead_points[-1], solid_points[0])

        text = trend_text(ctx)
        self.assertIn("累计五星从者出率 1.404%（期望 1% · 高出 0.404 个百分点）", text)
        self.assertIn(f"更早的卡池：4 个，共 326 抽，五星从者 3 个，出率按总平均估算为 {rate:.3f}%（每个卡池一个点）；之后是本地记录的 30 抽", text)
        self.assertIn("    300 抽 「冠位戴冠战：Caster」 阿尔托莉雅·卡斯特推荐召唤", text)
        self.assertIn("    11 抽 新人御主冲刺福袋召唤（福袋 / 有偿）", text)
        self.assertIn("    10 抽 限时 岸波白野推荐召唤", text)
        self.assertIn("    5 抽 卡池 999", text)
        self.assertIn("第 332 抽", text, "the recorded ★5 are numbered within the whole account")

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
        # the 图鉴 carries no total: the pulls of the earlier banners are known, their rate is not
        without = parse_toplogin(history_payload(totals=False), self.data, now=SERVER_TIME)
        history = history_lead(self.result, without, self.data)
        self.assertEqual((history["pulls"], history["five"], history["usable"]), (326, None, False))
        ctx = build_trend_context(self.result, ACCOUNT, self.data, now=SERVER_TIME, snapshot=without)
        self.assertEqual(ctx["lead"], None)
        self.assertIn("图鉴没有累计获得数", ctx["historyNote"])
        self.assertNotIn('class="lead"', ctx["chartSvg"])
        self.assertEqual({stat["label"]: stat["value"] for stat in ctx["stats"]}["累计抽数"], "30抽")

        # the records already cover every pull the game counted
        covered = dict(self.snapshot, gacha_counts=[{"gacha_id": CASTORIA_BANNER, "num": 30, "created_at": 1, "category": "pickup"}])
        history = history_lead(self.result, covered, self.data)
        self.assertEqual((history["banners"], history["pulls"], history["five"], history["usable"]), ([], 0, 3, False))
        ctx = build_trend_context(self.result, ACCOUNT, self.data, now=SERVER_TIME, snapshot=covered)
        self.assertIn("没有更早的卡池可以补", ctx["historyNote"])
        self.assertEqual(ctx["lead"], None)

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
        self.assertEqual(history["five"], 3)
        ctx = build_trend_context(result, ACCOUNT, self.data, now=SERVER_TIME, snapshot=self.snapshot)
        self.assertEqual((ctx["localPulls"], ctx["stats"][1]["value"]), (35, "361抽"))
        self.assertEqual(ctx["stats"][0]["value"], "1.385%")  # 5 of 361


if __name__ == "__main__":
    unittest.main()
