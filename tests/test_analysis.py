"""Unit tests for gacha analysis: banner attribution, UP judgement, pity and ownership."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests.framework_stub import ensure_framework_stubs

ensure_framework_stubs()

from core.analysis import (  # noqa: E402
    CURVE_POINTS,
    FIVE_SERVANT_RATE,
    PITY_THRESHOLD,
    analyze,
    assign_banners,
    cumulative_rate,
    luck_grade,
    owned_servants,
    paginate,
    pity_progress,
    summarize_for_board,
)
from core.gacha import KIND_EQUIP, KIND_SERVANT  # noqa: E402
from core.gamedata import GameData  # noqa: E402
from tests.fixtures import (  # noqa: E402
    CASTORIA_BANNER,
    CASTORIA_RERUN,
    DAILY_BANNER,
    DAILY_CLOSE,
    DAILY_OPEN,
    FILLER_CE,
    FRIEND_BANNER,
    GSSR_BANNER,
    HAKUNO_BANNER,
    LONG_END,
    OPEN_EARLY,
    OPEN_LATE,
    RERUN_END,
    RERUN_OPEN,
    WEEKLY_BANNER,
    make_snapshot,
)

PITY = PITY_THRESHOLD


def rec(ts: int, svt_id: int = 0, *, name: str = "", rarity: int = 3, kind: str = KIND_EQUIP, banner_id: int = 0, n: int = 0) -> dict:
    return {"ts": ts, "svt_id": svt_id, "name": name, "rarity": rarity, "kind": kind, "banner_id": banner_id, "n": n, "time_exact": True}


def filler(ts: int, n: int = 0) -> dict:
    return rec(ts, FILLER_CE, name="测试礼装", rarity=3, kind=KIND_EQUIP, n=n)


def pull(ts: int, svt_id: int, name: str, rarity: int, n: int = 0, banner_id: int = 0) -> dict:
    return rec(ts, svt_id, name=name, rarity=rarity, kind=KIND_SERVANT, banner_id=banner_id, n=n)


class BannerAttributionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.data = GameData(make_snapshot())

    def test_analyzing_twice_does_not_promote_an_inference_to_an_explicit_banner(self) -> None:
        records = [filler(OPEN_EARLY)]
        original = dict(records[0])
        first = analyze(records, self.data)
        second = analyze(records, self.data)
        self.assertEqual(records, [original])
        self.assertEqual(first, second)
        self.assertTrue(second["target"]["inferred"])

    def test_explicit_banner_is_kept_and_fills_the_rest_of_the_sitting(self) -> None:
        assigned = assign_banners(
            [
                rec(OPEN_LATE + 60, FILLER_CE, name="测试礼装"),
                rec(OPEN_LATE, FILLER_CE, name="测试礼装", banner_id=HAKUNO_BANNER),
            ],
            self.data,
        )
        self.assertEqual([record["banner_id"] for record in assigned], [HAKUNO_BANNER, HAKUNO_BANNER])
        self.assertEqual([record["banner_inferred"] for record in assigned], [False, True])

    def test_unknown_explicit_banner_falls_back_to_inference(self) -> None:
        assigned = assign_banners([rec(OPEN_EARLY, FILLER_CE, name="测试礼装", banner_id=999999)], self.data)
        self.assertEqual(assigned[0]["banner_id"], CASTORIA_BANNER)
        self.assertTrue(assigned[0]["banner_inferred"])

    def test_featured_servant_in_pulls_identifies_the_banner(self) -> None:
        assigned = assign_banners(
            [filler(OPEN_LATE), filler(OPEN_LATE, 1), pull(OPEN_LATE, 2300700, "岸波白野", 4, 2)],
            self.data,
        )
        self.assertEqual({record["banner_id"] for record in assigned}, {HAKUNO_BANNER})

    def test_without_a_hit_the_newest_limited_banner_is_assumed(self) -> None:
        assigned = assign_banners([filler(OPEN_LATE), filler(OPEN_LATE, 1)], self.data)
        self.assertEqual(assigned[0]["banner_id"], HAKUNO_BANNER)
        early = assign_banners([filler(OPEN_EARLY + 10)], self.data)
        self.assertEqual(early[0]["banner_id"], CASTORIA_BANNER)

    def test_pulls_outside_every_banner_are_left_untagged(self) -> None:
        assigned = assign_banners([filler(5_000_000)], self.data)
        self.assertEqual((assigned[0]["banner_id"], assigned[0]["banner_inferred"]), (0, True))

    def test_a_banner_must_cover_the_whole_session_and_be_open_at_the_last_pull(self) -> None:
        assigned = assign_banners(
            [filler(OPEN_EARLY), filler(LONG_END - 1), filler(LONG_END),
             filler(RERUN_OPEN), filler(RERUN_END)], self.data
        )
        self.assertEqual([r["banner_id"] for r in assigned], [CASTORIA_BANNER, 0, 0, CASTORIA_RERUN, 0])

    def test_sittings_are_split_by_time_gap(self) -> None:
        later = RERUN_OPEN + 100
        assigned = assign_banners([filler(later), filler(OPEN_LATE), filler(OPEN_LATE + 60)], self.data)
        self.assertEqual(
            [(record["ts"], record["banner_id"]) for record in assigned],
            [(OPEN_LATE, HAKUNO_BANNER), (OPEN_LATE + 60, HAKUNO_BANNER), (later, CASTORIA_RERUN)],
        )

    def test_empty_input(self) -> None:
        self.assertEqual(assign_banners([], self.data), [])
        self.assertEqual(analyze([], self.data)["total"], 0)
        self.assertIsNone(analyze([], self.data)["target"])


class AnalyzeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.data = GameData(make_snapshot())
        self.records = [
            filler(OPEN_EARLY, index) for index in range(5)
        ] + [
            pull(OPEN_EARLY, 504500, "阿尔托莉雅·卡斯特〔Caster〕", 5, 5),
            rec(OPEN_EARLY, 9400340, name="万华镜", rarity=5, n=6),
            pull(OPEN_EARLY, 102200, "吉尔·德·雷", 3, 7),
            pull(OPEN_EARLY, 100100, "阿尔托莉雅·潘德拉贡〔Saber〕", 5, 8),
        ]

    def test_unmatched_latest_pull_never_breaks_analysis(self) -> None:
        unmatched = filler(5_000_000)
        result = analyze([unmatched], self.data)
        self.assertIsNone(result["target"])
        self.assertEqual(result["total"], 1)
        mixed = analyze([*self.records, unmatched], self.data)
        self.assertEqual(mixed["target"]["banner_id"], CASTORIA_BANNER)
        self.assertEqual(mixed["total"], len(self.records) + 1)

    def test_totals_gaps_and_up_judgement(self) -> None:
        result = analyze(self.records, self.data)
        self.assertEqual(result["total"], 9)
        self.assertEqual(result["five_servants"], 2)
        self.assertEqual(result["five_equips"], 1)
        self.assertEqual(result["three_servants"], 1)
        self.assertEqual(result["avg_five"], 4.5)
        self.assertEqual((result["best_gap"], result["worst_gap"]), (3, 6))
        self.assertNotIn("streak", result, "there is no streak across banners: pity is counted per banner")
        self.assertEqual((result["up_five"], result["off_five"]), (1, 1))
        banner = result["banners"][0]
        self.assertEqual(banner["banner_id"], CASTORIA_BANNER)
        self.assertEqual(
            (banner["total"], banner["five"], banner["up_five"], banner["off_five"], banner["streak"]),
            (9, 2, 1, 1, 0),
        )
        self.assertEqual([row["gap"] for row in banner["five_rows"]], [6, 3])
        self.assertEqual([row["svt_id"] for row in banner["featured"]], [504500, 302400])
        self.assertTrue(banner["inferred"])
        self.assertEqual(result["five_history"][0]["name"], "阿尔托莉雅·潘德拉贡〔Saber〕")
        self.assertIs(result["five_history"][0]["up"], False)
        self.assertEqual([row["pull"] for row in result["five_history"]], [9, 6], "running total of summons, newest ★5 first")

    def test_gap_counts_pulls_inside_the_banner_only(self) -> None:
        def filler(ts: int, banner_id: int, n: int) -> dict:
            return rec(ts, FILLER_CE, name="测试礼装", banner_id=banner_id, n=n)

        # 3 pulls on Castoria's banner, 2 on another banner, then the ★5 as the 2nd card of a new Castoria multi
        records = (
            [filler(OPEN_EARLY, CASTORIA_BANNER, n) for n in range(3)]
            + [filler(OPEN_EARLY + 60, HAKUNO_BANNER, n) for n in range(2)]
            + [filler(OPEN_EARLY + 120, CASTORIA_BANNER, 0), pull(OPEN_EARLY + 120, 504500, "x", 5, 1, CASTORIA_BANNER)]
        )
        row = analyze(records, self.data)["five_history"][0]
        # pulls on other banners do not count: the ★5 is the 5th pull of its own banner
        self.assertEqual((row["gap"], row["banner_id"]), (5, CASTORIA_BANNER))
        self.assertNotIn("banner_gap", row)

        # inside one multi the card's position decides, and the count restarts after a ★5 servant
        multi = [
            filler(OPEN_EARLY, CASTORIA_BANNER, 0),
            pull(OPEN_EARLY, 504500, "x", 5, 1, CASTORIA_BANNER),
            filler(OPEN_EARLY, CASTORIA_BANNER, 2),
            pull(OPEN_EARLY, 302400, "y", 5, 3, CASTORIA_BANNER),
            filler(OPEN_EARLY + 60, CASTORIA_BANNER, 0),
        ]
        result = analyze(multi, self.data)
        self.assertEqual([row["gap"] for row in result["five_history"]], [2, 2])
        self.assertEqual((result["best_gap"], result["worst_gap"]), (2, 2))
        self.assertEqual(result["banners"][0]["streak"], 1, "one pull on this banner after the 2nd ★5")

        # a 2nd ★5 on the same banner counts from the 1st one, ignoring pulls on other banners in between
        again = (
            [pull(OPEN_EARLY, 504500, "x", 5, 0, CASTORIA_BANNER)]
            + [filler(OPEN_EARLY + 60, HAKUNO_BANNER, n) for n in range(4)]
            + [
                filler(OPEN_EARLY + 120, CASTORIA_BANNER, 0),
                filler(OPEN_EARLY + 120, CASTORIA_BANNER, 1),
                pull(OPEN_EARLY + 120, 302400, "y", 5, 2, CASTORIA_BANNER),
            ]
        )
        result = analyze(again, self.data)
        self.assertEqual([row["gap"] for row in result["five_history"]], [3, 1], "newest ★5 first")
        self.assertEqual([banner["streak"] for banner in result["banners"]], [0, 4], "newest banner first: Castoria's count restarted, Hakuno's 4 pulls are still open")

    def test_unresolvable_and_untimed_counts(self) -> None:
        result = analyze(self.records + [{"ts": OPEN_EARLY, "svt_id": 0, "name": "神秘从者", "rarity": 5, "kind": KIND_SERVANT, "banner_id": 0, "n": 9, "time_exact": False}], self.data)
        self.assertEqual((result["unresolved"], result["untimed"], result["unknown_five"]), (1, 1, 1))

    def test_luck_grade_thresholds(self) -> None:
        self.assertEqual(luck_grade(10.0, 50), "样本不足")
        self.assertEqual(luck_grade(None, 500), "样本不足")
        self.assertEqual(luck_grade(55.0, 500), "欧皇")
        self.assertEqual(luck_grade(75.0, 500), "欧气冲天")
        self.assertEqual(luck_grade(100.0, 500), "中规中矩")
        self.assertEqual(luck_grade(130.0, 500), "有点非")
        self.assertEqual(luck_grade(200.0, 500), "非酋")


class CumulativeRateTests(unittest.TestCase):
    def test_only_five_servants_count_in_pull_order(self) -> None:
        records = [
            filler(OPEN_EARLY),
            pull(OPEN_EARLY + 1, 504500, "x", 5),
            filler(OPEN_EARLY + 2),
            rec(OPEN_EARLY + 3, 9400340, name="万华镜", rarity=5),  # a ★5 CE is not a ★5 servant
            pull(OPEN_EARLY + 4, 102200, "y", 3),
        ]
        curve = cumulative_rate(records)
        self.assertEqual((curve["total"], curve["five"], curve["rate"]), (5, 1, 0.2))
        self.assertEqual(curve["points"], [(1, 0.0), (2, 0.5), (3, 1 / 3), (4, 0.25), (5, 0.2)])

    def test_long_histories_are_thinned_but_keep_every_five(self) -> None:
        self.assertEqual(FIVE_SERVANT_RATE, 0.01)
        total = CURVE_POINTS * 3
        records = [filler(OPEN_EARLY + index) for index in range(total)]
        for at in (3, 1001, 2333, total):
            records[at - 1] = pull(OPEN_EARLY + at - 1, 504500, "x", 5)
        curve = cumulative_rate(records)
        pulls = [at for at, _ in curve["points"]]
        self.assertEqual((pulls[0], pulls[-1]), (1, total))
        self.assertTrue({3, 1001, 2333, total} <= set(pulls), "every ★5 servant is a coordinate")
        self.assertLess(len(pulls), total // 2)
        self.assertEqual(dict(curve["points"])[2333], 3 / 2333)
        self.assertEqual((curve["five"], curve["rate"]), (4, 4 / total))

    def test_empty(self) -> None:
        self.assertEqual(cumulative_rate([]), {"total": 0, "five": 0, "rate": None, "points": []})


class PityTests(unittest.TestCase):
    """确定召唤 counting, as written in the official rule text of the pickup notices."""

    def setUp(self) -> None:
        self.data = GameData(make_snapshot())

    def on_banner(self, banner_id: int, stamps) -> list[dict]:
        return [filler(stamp) | {"banner_id": banner_id} for stamp in stamps]

    def test_every_summon_on_the_banner_counts(self) -> None:
        records = self.on_banner(CASTORIA_BANNER, range(OPEN_EARLY, OPEN_EARLY + 150))
        progress = pity_progress(assign_banners(records, self.data), self.data, CASTORIA_BANNER)
        self.assertEqual((progress["pulled"], progress["counter"], progress["to_pity"], progress["percent"]), (150, 150, PITY - 150, 45))
        self.assertEqual([(row["svt_id"], row["obtained"], row["copies"]) for row in progress["targets"]], [(504500, False, 0), (302400, False, 0)])
        self.assertEqual(progress["resets"], [])
        self.assertFalse(progress["daily"])

    def test_any_pickup_five_restarts_the_count(self) -> None:
        records = self.on_banner(CASTORIA_BANNER, range(100))
        records.append(pull(100, 504500, "x", 5, banner_id=CASTORIA_BANNER))
        records += self.on_banner(CASTORIA_BANNER, range(101, 121))
        records.append(pull(121, 302400, "y", 5, banner_id=CASTORIA_BANNER))  # the other pickup ★5 restarts it too
        records += self.on_banner(CASTORIA_BANNER, range(122, 125))
        progress = pity_progress(assign_banners(records, self.data), self.data, CASTORIA_BANNER)
        self.assertEqual((progress["pulled"], progress["counter"], progress["to_pity"]), (125, 3, PITY - 3))
        # ``at`` is the position inside the count that was restarted
        self.assertEqual([(reset["at"], reset["svt_id"]) for reset in progress["resets"]], [(21, 302400), (101, 504500)])
        self.assertEqual([(row["obtained"], row["copies"]) for row in progress["targets"]], [(True, 1), (True, 1)])

    def test_off_banner_five_does_not_restart_the_count(self) -> None:
        records = self.on_banner(CASTORIA_BANNER, range(40))
        records.append(pull(40, 100100, "spook", 5, banner_id=CASTORIA_BANNER))
        records += self.on_banner(CASTORIA_BANNER, range(41, 50))
        records.append(rec(50, 9400340, name="万华镜", rarity=5, n=0, banner_id=CASTORIA_BANNER))
        progress = pity_progress(assign_banners(records, self.data), self.data, CASTORIA_BANNER)
        self.assertEqual((progress["counter"], progress["resets"]), (51, []))

    def test_counts_do_not_carry_over_to_another_banner(self) -> None:
        records = self.on_banner(CASTORIA_BANNER, range(100))
        records += self.on_banner(CASTORIA_RERUN, range(RERUN_OPEN, RERUN_OPEN + 50))
        ordered = assign_banners(records, self.data)
        self.assertEqual(pity_progress(ordered, self.data, CASTORIA_RERUN)["counter"], 50)
        self.assertEqual(pity_progress(ordered, self.data, CASTORIA_BANNER)["counter"], 100)
        self.assertEqual(pity_progress(ordered, self.data, CASTORIA_RERUN)["pulled"], 50)

    def test_only_summons_of_that_banner_count(self) -> None:
        records = self.on_banner(CASTORIA_BANNER, range(10))
        records += self.on_banner(HAKUNO_BANNER, range(OPEN_LATE, OPEN_LATE + 40))
        progress = pity_progress(assign_banners(records, self.data), self.data, CASTORIA_BANNER)
        self.assertEqual((progress["pulled"], progress["counter"]), (10, 10))

    def test_daily_rotation_restarts_at_midnight(self) -> None:
        midnight = ((DAILY_OPEN + 8 * 3600) // 86400 + 1) * 86400 - 8 * 3600  # 0:00 Beijing time
        self.assertTrue(DAILY_OPEN < midnight - 60 and midnight + 60 < DAILY_CLOSE)
        records = self.on_banner(DAILY_BANNER, range(midnight - 70, midnight - 60))
        records += self.on_banner(DAILY_BANNER, range(midnight + 60, midnight + 65))
        progress = pity_progress(assign_banners(records, self.data), self.data, DAILY_BANNER, tz_offset=8)
        self.assertTrue(progress["daily"])
        self.assertEqual((progress["pulled"], progress["counter"], progress["to_pity"]), (15, 5, PITY - 5))
        # the same instants are still one day in a zone far enough west
        self.assertEqual(pity_progress(assign_banners(records, self.data), self.data, DAILY_BANNER, tz_offset=-8)["counter"], 15)

    def test_rotation_detection(self) -> None:
        from core.analysis import is_daily_rotation

        self.assertTrue(is_daily_rotation(self.data.banner_by_id(DAILY_BANNER)))
        self.assertFalse(is_daily_rotation(self.data.banner_by_id(WEEKLY_BANNER)))
        self.assertFalse(is_daily_rotation(self.data.banner_by_id(CASTORIA_BANNER)))
        self.assertFalse(is_daily_rotation(self.data.banner_by_id(FRIEND_BANNER)))
        self.assertFalse(is_daily_rotation(None))
        self.assertFalse(is_daily_rotation(self.data.banner_by_id(HAKUNO_BANNER).__class__("每日替换", "stone", 0, 86400, [])))

    def test_weekly_rotation_keeps_counting_across_days(self) -> None:
        midnight = ((DAILY_OPEN + 8 * 3600) // 86400 + 1) * 86400 - 8 * 3600
        records = self.on_banner(WEEKLY_BANNER, range(midnight - 10, midnight - 5))
        records += self.on_banner(WEEKLY_BANNER, range(midnight + 5, midnight + 10))
        progress = pity_progress(assign_banners(records, self.data), self.data, WEEKLY_BANNER)
        self.assertEqual((progress["daily"], progress["counter"]), (False, 10))

    def test_unknown_banner_and_banners_without_pickups(self) -> None:
        from core.analysis import CN_TZ_OFFSET, day_index

        self.assertIsNone(pity_progress([], self.data, 424242))
        # only 国服 is supported: daily banners reset at 0:00 Beijing time
        self.assertEqual(CN_TZ_OFFSET, 8)
        self.assertEqual(day_index(midnight := 1_800_000, 8), (midnight + 8 * 3600) // 86400)
        four_star_only = pity_progress([], self.data, HAKUNO_BANNER)
        self.assertEqual((four_star_only["targets"], four_star_only["to_pity"]), ([], PITY))
        self.assertIn("没有标注 UP 五星", four_star_only["note"])
        gssr = pity_progress([], self.data, GSSR_BANNER)
        self.assertEqual([row["svt_id"] for row in gssr["targets"]], [100100, 500300])

    def test_default_target_is_the_latest_banner_with_pickup_five(self) -> None:
        only_four = self.on_banner(HAKUNO_BANNER, range(OPEN_LATE, OPEN_LATE + 10))
        result = analyze(only_four, self.data)
        self.assertEqual((result["target"]["banner_id"], result["target"]["targets"]), (HAKUNO_BANNER, []))

        mixed = self.on_banner(CASTORIA_BANNER, range(OPEN_EARLY, OPEN_EARLY + 30)) + only_four
        result = analyze(mixed, self.data)
        self.assertEqual((result["target"]["banner_id"], result["target"]["counter"]), (CASTORIA_BANNER, 30))
        banner_rows = {row["banner_id"]: row for row in result["banners"]}
        self.assertEqual((banner_rows[CASTORIA_BANNER]["has_pity"], banner_rows[CASTORIA_BANNER]["pity"], banner_rows[CASTORIA_BANNER]["to_pity"]), (True, 30, PITY - 30))
        self.assertEqual((banner_rows[HAKUNO_BANNER]["has_pity"], banner_rows[HAKUNO_BANNER]["pity"], banner_rows[HAKUNO_BANNER]["to_pity"]), (False, None, None))

        pinned = analyze(mixed, self.data, target_banner_id=HAKUNO_BANNER)
        self.assertEqual(pinned["target"]["banner_id"], HAKUNO_BANNER)
        ignored = analyze(mixed, self.data, target_banner_id=424242)
        self.assertEqual(ignored["target"]["banner_id"], CASTORIA_BANNER)


class OwnershipAndBoardTests(unittest.TestCase):
    def setUp(self) -> None:
        self.data = GameData(make_snapshot())

    def test_owned_servants_estimate_np_level(self) -> None:
        records = [
            pull(OPEN_EARLY, 504500, "x", 5, 0),
            pull(OPEN_LATE, 504500, "x", 5, 0),
            rec(OPEN_LATE, FILLER_CE, name="测试礼装", n=1),
            pull(RERUN_OPEN, 2300700, "x", 4, 0),
        ]
        owned = owned_servants(assign_banners(records, self.data), self.data, min_rarity=4)
        self.assertEqual([(row["svt_id"], row["copies"], row["np"]) for row in owned], [(504500, 2, 2), (2300700, 1, 1)])
        self.assertEqual(owned[0]["name"], "阿尔托莉雅·卡斯特〔Caster〕")
        self.assertEqual(owned[0]["class_label"], "Caster")
        self.assertEqual(len(owned_servants(records, self.data)), 1)

    def test_board_summary_and_pagination(self) -> None:
        records = [filler(OPEN_EARLY, n) for n in range(120)] + [pull(OPEN_EARLY, 504500, "x", 5, 120), rec(OPEN_EARLY, 9400340, name="万华镜", rarity=5, n=121)]
        summary = summarize_for_board("御主", records, self.data)
        self.assertEqual((summary["total"], summary["five"], summary["avg_five"], summary["up_five"], summary["up_rate"]), (122, 1, 122.0, 1, 100.0))
        self.assertIsNone(summarize_for_board("御主", [], self.data))
        page, current, pages = paginate(list(range(25)), 2, 10)
        self.assertEqual((page, current, pages), ([10, 11, 12, 13, 14, 15, 16, 17, 18, 19], 2, 3))
        self.assertEqual(paginate([], 5, 10), ([], 1, 1))
        self.assertEqual(paginate(list(range(3)), 99, 10), ([0, 1, 2], 1, 1))


if __name__ == "__main__":
    unittest.main()
