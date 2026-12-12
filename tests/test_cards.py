"""Unit tests for card contexts and their plain-text fallbacks."""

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

from core.account import parse_toplogin  # noqa: E402
from core.analysis import analyze  # noqa: E402
from core.cards import (  # noqa: E402
    HELP_GROUPS,
    account_text,
    box_text,
    build_account_context,
    build_box_context,
    build_gacha_counts_context,
    build_help_context,
    build_inventory_context,
    classify_item,
    fmt_ago,
    fmt_compact,
    fmt_duration,
    fmt_num,
    fmt_ts,
    gacha_counts_text,
    help_text,
    inventory_text,
    mask_middle,
    owner_label,
    parse_box_filters,
    parse_resource_args,
    pull_breakdown,
    resource_view,
    resources_text,
)
from core.gacha import KIND_EQUIP, KIND_SERVANT  # noqa: E402
from core.gacha_cards import (  # noqa: E402
    analysis_text,
    banners_text,
    board_text,
    build_analysis_context,
    build_banners_context,
    build_board_context,
    build_five_context,
    build_pity_context,
    build_record_context,
    build_trend_context,
    five_text,
    pity_text,
    rarity_stars,
    record_text,
    trend_text,
)
from core.gamedata import GameData  # noqa: E402
from tests.fixtures import (  # noqa: E402
    CASTORIA_BANNER,
    CASTORIA_RERUN,
    DAILY_CLOSE,
    FILLER_CE,
    HAKUNO_BANNER,
    OPEN_EARLY,
    OPEN_LATE,
    make_snapshot,
)
from tests.test_account import SERVER_TIME, toplogin_payload  # noqa: E402


def rec(ts: int, svt_id: int, name: str, rarity: int, kind: str, n: int = 0) -> dict:
    return {"ts": ts, "svt_id": svt_id, "name": name, "rarity": rarity, "kind": kind, "n": n, "banner_id": 0, "time_exact": True}


def sample_records() -> list[dict]:
    rows = [rec(OPEN_EARLY, FILLER_CE, "测试礼装", 3, KIND_EQUIP, n) for n in range(5)]
    rows += [
        rec(OPEN_EARLY, 504500, "阿尔托莉雅·卡斯特〔Caster〕", 5, KIND_SERVANT, 5),
        rec(OPEN_EARLY, 9400340, "万华镜", 5, KIND_EQUIP, 6),
        rec(OPEN_EARLY + 60, FILLER_CE, "测试礼装", 3, KIND_EQUIP, 0),
        rec(OPEN_EARLY + 60, 100100, "阿尔托莉雅·潘德拉贡〔Saber〕", 5, KIND_SERVANT, 1),
    ]
    return rows


class PullEstimateTests(unittest.TestCase):
    def test_quartz_and_ticket_estimate(self) -> None:
        from core.cards import estimate_pulls

        # 3 quartz per summon, 30 quartz per 11-pull: eleven-pulls are always the better deal
        self.assertEqual(estimate_pulls(3, 0), 1)
        self.assertEqual(estimate_pulls(30, 0), 11)
        self.assertEqual(estimate_pulls(29, 0), 9)
        self.assertEqual(estimate_pulls(33, 0), 12)
        self.assertEqual(estimate_pulls(60, 5), 27)
        self.assertEqual(estimate_pulls(0, 7), 7)
        self.assertEqual(estimate_pulls(1234, 77), 529)
        self.assertEqual(estimate_pulls(0, 0), 0)
        self.assertEqual(estimate_pulls(-5, -1), 0)
        # 7 fragments make one quartz; leftovers do not
        self.assertEqual(estimate_pulls(154, 2, 15), 59)
        self.assertEqual(estimate_pulls(0, 0, 6), 0)
        self.assertEqual(estimate_pulls(0, 0, 7), 0, "one quartz is not enough for a single summon")
        self.assertEqual(estimate_pulls(0, 0, 21), 1)
        self.assertEqual(estimate_pulls(0, 0, -7), 0)
        self.assertEqual(pull_breakdown(154, 2, 15), "十一连 5 次（55 抽），余 6 石单抽 2 次，呼符 2")
        self.assertEqual(pull_breakdown(30, 0), "十一连 1 次（11 抽）")
        self.assertEqual(pull_breakdown(0, 3), "呼符 3")
        self.assertEqual(pull_breakdown(2, 0), "石头和呼符都不够单抽")


class FormattingTests(unittest.TestCase):
    def test_numbers_times_and_durations(self) -> None:
        self.assertEqual(fmt_ts(0), "-")
        self.assertEqual(fmt_ts(SERVER_TIME), time.strftime("%Y-%m-%d %H:%M", time.localtime(SERVER_TIME)))
        self.assertEqual(fmt_ts("bad"), "-")
        self.assertEqual(fmt_num(1234567), "1,234,567")
        self.assertEqual(fmt_num(None), "0")
        self.assertEqual(fmt_num("abc"), "abc")
        self.assertEqual(fmt_compact(386_520_440), "3.87亿")
        self.assertEqual(fmt_compact(23145), "2.3万")
        self.assertEqual(fmt_compact(10000), "1万")
        self.assertEqual(fmt_compact(9999), "9999")
        self.assertEqual(fmt_duration(90000), "1天1小时")
        self.assertEqual(fmt_duration(8100), "2小时15分")
        self.assertEqual(fmt_duration(300), "5分钟")
        self.assertEqual(fmt_duration(-5), "0分钟")
        self.assertEqual(fmt_duration("x"), "-")

    def test_ago_and_masking(self) -> None:
        self.assertEqual(fmt_ago(0, 100), "未知")
        self.assertEqual(fmt_ago(95, 100), "刚刚")
        self.assertEqual(fmt_ago(100, 100 + 300), "5 分钟前")
        self.assertEqual(fmt_ago(100, 100 + 7200), "2 小时前")
        self.assertEqual(fmt_ago(100, 100 + 3 * 86400), "3 天前")
        self.assertEqual(fmt_ago(100, 100 + 60 * 86400), fmt_ts(100, "%Y-%m-%d"))
        self.assertEqual(mask_middle("123456789"), "12*****89")
        self.assertEqual(mask_middle("12"), "1*")
        self.assertEqual(mask_middle(""), "")

    def test_box_filter_and_star_parsing(self) -> None:
        self.assertEqual(parse_box_filters(["5星", "术", "关键词", "2"]), (5, "caster", "关键词", 2))
        self.assertEqual(parse_box_filters(["★4"]), (4, "", "", 1))
        self.assertEqual(parse_box_filters([]), (None, "", "", 1))
        self.assertEqual(parse_box_filters(["caster", "Lancer"]), (None, "lancer", "", 1))
        self.assertEqual(rarity_stars(5), "★★★★★")
        self.assertEqual(rarity_stars(None), "?")

    def test_owner_label_is_the_nickname_and_qq_number(self) -> None:
        self.assertEqual(owner_label("小明", "10001"), "小明（10001）")
        self.assertEqual(owner_label("  群名片\n换行  ", 10001), "群名片 换行（10001）", "one line, whatever the nickname contains")
        self.assertEqual(owner_label("x" * 40, "1"), "x" * 24 + "（1）")
        # nothing to pair with the number: the number alone
        self.assertEqual(owner_label("", "10001"), "10001")
        self.assertEqual(owner_label(None, "10001"), "10001")
        self.assertEqual(owner_label("N/A", "10001"), "10001")
        self.assertEqual(owner_label("10001", "10001"), "10001")


class HelpTests(unittest.TestCase):
    def test_help_context_and_text(self) -> None:
        ctx = build_help_context()
        self.assertEqual(ctx["helpGroup"] + build_help_context(2)["helpGroup"], HELP_GROUPS)
        self.assertEqual(ctx["helpCfg"]["title"], "FGO 迦勒底档案室")
        titles = [item["title"] for group in HELP_GROUPS for item in group["list"]]
        for command in ("fgo抽卡", "fgo导入", "fgo登录", "fgo同步", "fgo从者箱", "fgo素材", "fgo欧非榜", "fgo卡池"):
            self.assertTrue(any(title.startswith(command) for title in titles), command)
        text = help_text()
        self.assertIn("【抽卡记录】", text)
        self.assertIn("fgo保底", text)


class SnapshotTestCase(unittest.TestCase):
    """Shared synthetic snapshot for the snapshot-backed cards."""

    def setUp(self) -> None:
        self.data = GameData(make_snapshot())
        self.snapshot = parse_toplogin(toplogin_payload(), self.data)
        self.account = {"name": "国服主号", "server": "android"}

class AccountContextTests(SnapshotTestCase):
    def test_overview_from_snapshot(self) -> None:
        ctx = build_account_context(self.account, self.snapshot, now=SERVER_TIME + 1500)
        self.assertEqual((ctx["masterName"], ctx["masterLv"]), ("迦勒底御主", 130))
        self.assertEqual(ctx["friendCode"], "123456789012")
        values = {stat["label"]: (stat["value"], stat["sub"]) for stat in ctx["stats"]}
        self.assertEqual(values["圣晶石"], ("1,234", "无偿 1,000 · 有偿 234"))
        self.assertEqual(values["呼符"], ("77", "召唤道具"))
        self.assertEqual(values["量子"], ("10亿", "999,999,999"))
        self.assertEqual(values["AP"], ("133/138", "25分钟后回满"))
        self.assertEqual(ctx["bilibili"], {"uid": "99887766", "name": "bili_user"})
        self.assertEqual(ctx["pullEstimate"], "约 529 抽")
        self.assertEqual(ctx["pullEstimateNote"], "按十一连 30 石、单抽 3 石估算")
        self.assertEqual(ctx["loginLine"], "连续登录 12 天 · 累计 3456 天")
        self.assertIn("迦勒底御主", account_text(ctx))

    def test_bilibili_hidden_and_manual_resources_override(self) -> None:
        hidden = build_account_context(self.account, self.snapshot, now=SERVER_TIME, show_bilibili=False)
        self.assertIsNone(hidden["bilibili"])
        manual = build_account_context(
            self.account,
            self.snapshot,
            now=SERVER_TIME + 500,
            resources={"quartz": 1200, "tickets": 30, "fields": ["quartz", "tickets"], "updated_at": SERVER_TIME + 100},
        )
        values = {stat["label"]: stat["value"] for stat in manual["stats"]}
        self.assertEqual((values["圣晶石"], values["呼符"]), ("1,200", "30"))
        self.assertEqual(manual["pullEstimate"], "约 470 抽")
        self.assertIn("可抽：约 470 抽（按十一连", account_text(manual))
        self.assertEqual(values["AP"], "129/138")

        # a note older than the sync never hides the game's numbers
        stale = build_account_context(
            self.account, self.snapshot, now=SERVER_TIME + 500,
            resources={"quartz": 1200, "tickets": 30, "fields": ["quartz", "tickets"], "updated_at": SERVER_TIME - 1},
        )
        values = {stat["label"]: stat["value"] for stat in stale["stats"]}
        self.assertEqual((values["圣晶石"], values["呼符"]), ("1,234", "77"))
        self.assertEqual(stale["pullEstimate"], "约 529 抽")

    def test_resource_view_and_text(self) -> None:
        snapshot = dict(self.snapshot, items=self.snapshot["items"] + [{"id": 11, "num": 15}, {"id": 6999, "num": 3}])
        snapshot["master"].update(stone=154, free_stone=100, charge_stone=54)
        snapshot["tickets"] = 2

        # 1. synced data only
        view = resource_view(self.account, snapshot)
        self.assertEqual(
            (view["source"], view["at"], view["quartz"], view["free_stone"], view["charge_stone"], view["tickets"], view["fragments"], view["crystals"], view["manual_fields"]),
            ("snapshot", snapshot["captured_at"], 154, 100, 54, 2, 15, 3, []),
        )
        text = resources_text(self.account, snapshot, now=snapshot["captured_at"] + 120)
        self.assertEqual(
            text.split("\n"),
            [
                f"国服主号 资源（同步于 {fmt_ts(snapshot['captured_at'], '%m-%d %H:%M')}）：",
                "圣晶石 154（无偿 100 · 有偿 54）",
                "呼符 2 · 圣晶片 15 · 传承结晶 3",
                "约可抽 59 抽：十一连 5 次（55 抽），余 6 石单抽 2 次，呼符 2；圣晶片 7 个折 1 石",
                "数据是 2 分钟前的，发送 `fgo同步` 可刷新",
            ],
        )

        # 2. a note made after the sync overrides the fields it names, and only those
        noted = {"name": "国服主号", "server": "android", "resources": {"quartz": 500, "tickets": 0, "fragments": 0, "fields": ["quartz"], "updated_at": snapshot["captured_at"] + 60}}
        view = resource_view(noted, snapshot)
        self.assertEqual((view["source"], view["manual_fields"], view["quartz"], view["tickets"], view["fragments"], view["free_stone"]), ("manual", ["quartz"], 500, 2, 15, 0))
        self.assertIn("圣晶石 500 · 呼符 2 · 圣晶片 15", resources_text(noted, snapshot))
        self.assertIn("（圣晶石 手动记录于", resources_text(noted, snapshot))
        self.assertIn("手动记录的数字在下次 `fgo同步` 后以游戏数据为准。", resources_text(noted, snapshot))
        info = build_account_context(noted, snapshot, now=snapshot["captured_at"] + 120)
        self.assertEqual(info["stats"][0]["sub"], "手动记录于 1 分钟前")
        self.assertIn("（含手动记录）", info["pullEstimateNote"])
        self.assertEqual(info["pullEstimate"], "约 185 抽")  # (500 + 15 // 7) quartz → 16 eleven-pulls + 7 singles, plus 2 tickets

        # 3. an empty ledger (never typed into) is not a note
        empty = {"name": "国服主号", "server": "android", "resources": {"quartz": 0, "tickets": 0, "fragments": 0, "fields": [], "updated_at": snapshot["captured_at"] + 999}}
        self.assertEqual(resource_view(empty, snapshot)["source"], "snapshot")

        # 4. notes written before ``fields`` existed: every non-zero number was typed in
        legacy = {"resources": {"quartz": 1200, "tickets": 30, "fragments": 0, "updated_at": snapshot["captured_at"] + 1}}
        view = resource_view(legacy, snapshot)
        self.assertEqual((view["source"], view["manual_fields"], view["quartz"], view["tickets"], view["fragments"]), ("manual", ["quartz", "tickets"], 1200, 30, 15))

        # 5. typed in the same second as the sync: the note came after it
        same_second = {"resources": {"quartz": 9, "tickets": 0, "fragments": 0, "fields": ["quartz"], "updated_at": snapshot["captured_at"]}}
        self.assertEqual(resource_view(same_second, snapshot)["quartz"], 9)

        # 6. no sync yet: the note alone, or nothing at all
        only_note = {"resources": {"quartz": 7, "tickets": 0, "fragments": 0, "fields": ["quartz"], "updated_at": 50}}
        view = resource_view(only_note, None)
        self.assertEqual((view["source"], view["quartz"], view["at"]), ("manual", 7, 50))
        self.assertEqual(resource_view(self.account, None)["source"], "none")
        self.assertEqual(resource_view({"resources": {"quartz": 0, "tickets": 0, "fragments": 0, "updated_at": 0}}, None)["source"], "none")
        self.assertEqual(resources_text(self.account, None), "国服主号 还没有资源数据。发送 `fgo同步` 后即可查看。")
        self.assertEqual(resources_text(self.account, None, missing="请先 `fgo登录`。"), "国服主号 还没有资源数据。请先 `fgo登录`。")

    def test_resource_args(self) -> None:
        self.assertEqual(parse_resource_args(["圣晶石", "1200", "呼符", "30"]), {"quartz": 1200, "tickets": 30})
        self.assertEqual(parse_resource_args(["圣晶片", "14", "石头", "5"]), {"fragments": 14, "quartz": 5})
        self.assertEqual(parse_resource_args(["圣晶石", "abc"]), {})
        self.assertEqual(parse_resource_args(["呼符"]), {})
        self.assertEqual(parse_resource_args(["未知", "3", "圣晶石", "-1"]), {})

    def test_full_ap_label(self) -> None:
        ctx = build_account_context(self.account, self.snapshot, now=SERVER_TIME + 300 * 100)
        ap = next(stat for stat in ctx["stats"] if stat["label"] == "AP")
        self.assertEqual((ap["value"], ap["sub"]), ("138/138", "AP 已满"))


class BoxContextTests(SnapshotTestCase):
    def test_filters_paging_and_text(self) -> None:
        everything = build_box_context(self.snapshot, self.data)
        self.assertEqual((everything["total"], everything["five"], [row["name"] for row in everything["rows"]][:1]), (3, 2, ["阿尔托莉雅·卡斯特〔Caster〕"]))
        top = everything["rows"][0]
        self.assertEqual((top["lv"], top["ascension"], top["skills"], top["np"], top["locked"]), (90, 4, "10/9/8", 2, True))
        self.assertTrue(top["skillsMax"] is False)
        self.assertEqual(build_box_context(self.snapshot, self.data, min_rarity=4)["total"], 2)
        self.assertEqual(build_box_context(self.snapshot, self.data, class_key="lancer")["total"], 0)
        gil = build_box_context(self.snapshot, self.data, keyword="吉尔")
        self.assertEqual((gil["total"], gil["rows"][0]["storage"]), (1, True))
        filtered = build_box_context(self.snapshot, self.data, page_size=1, min_rarity=5, keyword="〔")
        self.assertEqual(filtered["nextTip"], "fgo从者箱 5星 〔 2")
        paged = build_box_context(self.snapshot, self.data, page_size=2, page=2)
        self.assertEqual((paged["page"], paged["pages"], len(paged["rows"])), (2, 2, 1))
        self.assertEqual(build_box_context(self.snapshot, self.data, page=99)["page"], 1)
        self.assertIn("Lv.90 再临4 技能 10/9/8 宝具2", box_text(everything))


class InventoryContextTests(SnapshotTestCase):
    def test_categories_and_default_tab(self) -> None:
        summon = self.data.get_item(4001)
        feather = self.data.get_item(6501)
        piece = self.data.get_item(7001)
        event = self.data.get_item(9900010)
        self.assertEqual([classify_item(self.data, item) for item in (summon, feather, piece, event)], ["summon", "material", "piece", "event"])
        material = build_inventory_context(self.snapshot, self.data)
        self.assertEqual((material["category"], [row["name"] for row in material["rows"]]), ("material", ["凤凰羽毛"]))
        self.assertEqual([tab["key"] for tab in material["tabs"]], ["material", "piece", "summon"])
        pieces = build_inventory_context(self.snapshot, self.data, category="piece")
        self.assertEqual([row["name"] for row in pieces["rows"]], ["剑阶银棋"])
        self.assertTrue(next(tab for tab in pieces["tabs"] if tab["key"] == "piece")["active"])
        self.assertIn("凤凰羽毛 ×120", inventory_text(material))

    def test_empty_snapshot(self) -> None:
        ctx = build_inventory_context({"items": []}, self.data)
        self.assertEqual((ctx["category"], ctx["rows"], ctx["tabs"]), ("", [], []))
        self.assertIn("暂无数据", ctx["subtitle"])


class GachaCountsContextTests(SnapshotTestCase):
    def test_rows_newest_first_or_by_pulls_on_request(self) -> None:
        ctx = build_gacha_counts_context(self.snapshot, self.data)
        self.assertEqual((ctx["totalPulls"], ctx["bannerCount"]), (340, 2))
        # newest banner first by default: 岸波白野 opened later than the Caster banner
        self.assertEqual([row["gachaId"] for row in ctx["rows"]], [HAKUNO_BANNER, CASTORIA_BANNER])
        self.assertFalse(ctx["sortedByMost"])
        self.assertEqual([entry["name"] for entry in ctx["rows"][0]["featured"]], ["岸波白野"])
        self.assertIn("共 340 抽", gacha_counts_text(ctx))
        by_pulls = build_gacha_counts_context(self.snapshot, self.data, most=True)
        self.assertEqual([row["gachaId"] for row in by_pulls["rows"]], [CASTORIA_BANNER, HAKUNO_BANNER])
        self.assertTrue(by_pulls["sortedByMost"])
        self.assertEqual([item["label"] for item in by_pulls["summary"]], ["推荐召唤", "友情点"])


class GachaContextTests(unittest.TestCase):
    def setUp(self) -> None:
        self.data = GameData(make_snapshot())
        self.account = {"name": "国服主号", "server": "android"}
        self.result = analyze(sample_records(), self.data)

    def test_analysis_context_and_text(self) -> None:
        ctx = build_analysis_context(self.result, self.account, self.data, now=SERVER_TIME)
        values = {stat["label"]: stat["value"] for stat in ctx["stats"]}
        self.assertEqual(values["总抽数"], "9")
        self.assertEqual(values["五星从者"], "2")
        self.assertEqual(values["平均出五星"], "4.5抽")
        self.assertEqual((values["UP / 歪"], values["本池已垫"]), ("1 / 1", "0抽"))
        self.assertNotIn("已垫", values, "no streak across banners")
        self.assertEqual(ctx["luck"], "样本不足")
        self.assertEqual(len(ctx["bannerRows"]), 1)
        self.assertEqual([row["tag"] for row in ctx["bannerRows"][0]["fiveRows"]], ["UP", "歪"])
        banner_row = ctx["bannerRows"][0]
        self.assertEqual((banner_row["hasPity"], banner_row["pity"], banner_row["toPity"]), (True, 3, 327))
        self.assertEqual(ctx["target"]["bannerName"], "「冠位戴冠战：Caster」 阿尔托莉雅·卡斯特推荐召唤")
        self.assertEqual(
            [(row["name"], row["obtained"], row["copies"]) for row in ctx["target"]["targets"]],
            [("阿尔托莉雅·卡斯特〔Caster〕", True, 1), ("玉藻前〔Lancer〕", False, 0)],
        )
        self.assertEqual(
            (ctx["target"]["counter"], ctx["target"]["toPity"], ctx["target"]["threshold"], ctx["target"]["complete"]),
            (3, 327, 330, True),
        )
        self.assertIsNone(ctx["target"]["gamePulls"])
        self.assertEqual([(reset["at"], reset["name"]) for reset in ctx["target"]["resets"]], [(6, "阿尔托莉雅·卡斯特〔Caster〕")])
        self.assertEqual([row["tag"] for row in ctx["fiveHistory"]], ["歪", "UP"])
        self.assertEqual([row["gap"] for row in ctx["fiveHistory"]], [3, 6], "the same numbers as the banner's ★5 chips")
        self.assertEqual({row["bannerName"] for row in ctx["fiveHistory"]}, {ctx["bannerRows"][0]["name"]})
        self.assertTrue(all("bannerGap" not in row and "inBanner" not in row for row in ctx["fiveHistory"]))
        text = analysis_text(ctx)
        self.assertIn("最近出金（N 抽 = 本卡池内距上个五星的抽数）", text)
        self.assertIn("3抽 阿尔托莉雅·潘德拉贡〔Saber〕（歪）", text)
        self.assertNotIn("跨卡池", text)
        self.assertIn("UP 1 / 歪 1", text)
        self.assertIn("确定召唤 · 「冠位戴冠战：Caster」", text)
        self.assertIn("本轮已召唤 3 / 330 次，距确定召唤还差 327 抽", text)
        self.assertIn("第 6 抽获得 阿尔托莉雅·卡斯特〔Caster〕，重新计数", text)
        self.assertIn("（本池 3抽 歪）", text)
        incomplete = build_analysis_context(self.result, self.account, self.data, now=SERVER_TIME, game_pulls=300)
        self.assertEqual((incomplete["target"]["gamePulls"], incomplete["target"]["complete"]), (300, False))
        self.assertIn("游戏内统计 300 抽", analysis_text(incomplete))
        self.assertIn("本地记录不全", analysis_text(incomplete))
        self.assertEqual(build_analysis_context(self.result, self.account, self.data, game_pulls=9)["target"]["complete"], True)

    def test_recent_five_star_rows_count_pulls_inside_their_banner(self) -> None:
        def filler(ts: int, banner_id: int, n: int) -> dict:
            return {"ts": ts, "svt_id": FILLER_CE, "name": "测试礼装", "rarity": 3, "kind": "equip", "banner_id": banner_id, "n": n, "time_exact": True}

        def five(ts: int, svt_id: int, n: int) -> dict:
            return {"ts": ts, "svt_id": svt_id, "name": "x", "rarity": 5, "kind": "servant", "banner_id": CASTORIA_BANNER, "n": n, "time_exact": True}

        records = (
            [filler(OPEN_EARLY, CASTORIA_BANNER, n) for n in range(3)]
            + [filler(OPEN_EARLY + 60, HAKUNO_BANNER, n) for n in range(2)]
            + [filler(OPEN_EARLY + 120, CASTORIA_BANNER, 0), five(OPEN_EARLY + 120, 504500, 1)]
        )
        ctx = build_analysis_context(analyze(records, self.data), self.account, self.data, now=SERVER_TIME)
        row = ctx["fiveHistory"][0]
        self.assertEqual((row["name"], row["gap"], row["tag"]), ("x", 5, "UP"))
        self.assertEqual(row["bannerName"], "「冠位戴冠战：Caster」 阿尔托莉雅·卡斯特推荐召唤")
        stats = {stat["label"]: stat for stat in ctx["stats"]}
        self.assertEqual((stats["本池已垫"]["value"], stats["本池已垫"]["sub"]), ("0抽", "最近抽取的卡池"))
        self.assertEqual(stats["平均出五星"]["value"], "7.0抽", "the average keeps counting every pull")
        text = analysis_text(ctx)
        self.assertIn("本池已垫 0抽", text)
        self.assertIn("5抽 x（UP）", text)
        self.assertIn("· 「冠位戴冠战：Caster」 阿尔托莉雅·卡斯特推荐召唤", text)
        self.assertNotIn("跨卡池", text)

        # the top streak belongs to the banner pulled most recently
        more = records + [filler(OPEN_EARLY + 180, HAKUNO_BANNER, 0), filler(OPEN_EARLY + 180, HAKUNO_BANNER, 1)]
        stats = {stat["label"]: stat for stat in build_analysis_context(analyze(more, self.data), self.account, self.data, now=SERVER_TIME)["stats"]}
        self.assertEqual(stats["本池已垫"]["value"], "4抽", "Hakuno's banner: 2 + 2 pulls and no ★5")
        empty = build_analysis_context(analyze([], self.data), self.account, self.data, now=SERVER_TIME)
        self.assertEqual(empty["stats"][3], {"label": "本池已垫", "value": "0抽", "sub": "最近抽取的卡池"})

    def test_pity_context(self) -> None:
        ctx = build_pity_context(self.result, self.account, now=SERVER_TIME)
        self.assertEqual(ctx["title"], "确定召唤进度")
        self.assertEqual((ctx["threshold"], ctx["counter"], ctx["toPity"], ctx["percent"], ctx["pulled"]), (330, 3, 327, 1, 9))
        self.assertEqual([(row["name"], row["obtained"]) for row in ctx["targets"]], [("阿尔托莉雅·卡斯特〔Caster〕", True), ("玉藻前〔Lancer〕", False)])
        text = pity_text(ctx)
        self.assertIn("本轮已召唤 3 / 330 次，距确定召唤还差 327 抽", text)
        self.assertIn("阿尔托莉雅·卡斯特〔Caster〕（已获得 ×1）、玉藻前〔Lancer〕（未获得）", text)
        self.assertIn("次数不继承到其他卡池", text)
        self.assertNotIn("游戏内统计", text)
        short = build_pity_context(self.result, self.account, now=SERVER_TIME, game_pulls=120)
        self.assertEqual((short["gamePulls"], short["complete"]), (120, False))
        self.assertIn("游戏内统计 120 抽 · 本地记录不全", pity_text(short))
        empty = build_pity_context({**self.result, "target": {"banner_id": 1, "banner_name": "x", "targets": [], "note": "n", "pulled": 0}}, None)
        self.assertIn("n", pity_text(empty))
        self.assertEqual(build_pity_context({"target": None}, None)["subtitle"], "未指定目标卡池")

    def test_record_context_tags_and_batch_banner(self) -> None:
        ctx = build_record_context(self.result, self.account, self.data)
        self.assertEqual((ctx["total"], ctx["page"], ctx["pages"], len(ctx["rows"])), (9, 1, 1, 9))
        newest_first = ctx["rows"]
        self.assertTrue(newest_first[0]["showBanner"])
        self.assertFalse(newest_first[1]["showBanner"])
        self.assertEqual([row["tag"] for row in newest_first[:4]], ["歪", "", "", "UP"])
        self.assertFalse(newest_first[2]["isServant"])
        self.assertEqual(newest_first[0]["stars"], "★★★★★")
        self.assertIn("共 9 条", record_text(ctx))
        only_five = build_record_context(self.result, self.account, self.data, rarity=5)
        self.assertEqual((only_five["total"], only_five["title"]), (3, "抽卡记录 · 5星"))
        paged = build_record_context(self.result, self.account, self.data, page_size=4, page=3)
        self.assertEqual((paged["page"], len(paged["rows"]), paged["nextTip"]), (3, 1, ""))

    def test_record_pages_repeat_context_without_losing_pulls(self) -> None:
        for seconds in (0, 60):
            rows = [
                {**self.result["records"][0], "ts": OPEN_EARLY + i * seconds, "n": i, "name": str(i)}
                for i in range(31)
            ]
            result = analyze(rows, self.data)
            names = []
            page = 1
            while True:
                ctx = build_record_context(result, self.account, self.data, page=page)
                self.assertTrue(ctx["rows"][0]["showName"])
                self.assertTrue(ctx["rows"][0]["showBanner"])
                self.assertLessEqual(len(ctx["rows"]) + sum(r["showBanner"] for r in ctx["rows"]), 15)
                names.extend(r["name"] for r in ctx["rows"])
                if page == ctx["pages"]:
                    break
                page += 1
            self.assertEqual(names, [str(i) for i in reversed(range(31))])

    def test_banners_and_board_have_reachable_following_pages(self) -> None:
        first = build_banners_context(self.data, limit=1, now=OPEN_LATE + 10)
        last = build_banners_context(self.data, limit=1, now=OPEN_LATE + 10, page=9)
        self.assertEqual(first["nextTip"], "fgo卡池 2")
        self.assertEqual((last["page"], last["nextTip"]), (2, ""))
        self.assertNotEqual(first["rows"], last["rows"])
        self.assertIn("fgo卡池预告 2", banners_text(
            build_banners_context(self.data, limit=1, now=OPEN_LATE + 10, upcoming=True)
        ))
        entries = [
            dict(name=str(i), total=300, five=3, avg_five=100, up_rate=None, luck="中规中矩")
            for i in range(12)
        ]
        self.assertIn("fgo欧非榜 2", board_text(build_board_context(entries, scope_label="本群")))
        second = build_board_context(entries, scope_label="本群", page=2)
        self.assertEqual([r["rank"] for r in second["rows"]], [11, 12])

    def test_five_context_without_collection_falls_back_to_records(self) -> None:
        # account data saved before the 图鉴 was read: the local records are all there is
        ctx = build_five_context(self.result, self.account, self.data)
        self.assertEqual(
            [(row["name"], row["np"], row["rarity"], row["totalGet"], row["gone"]) for row in ctx["rows"]],
            [("阿尔托莉雅·潘德拉贡〔Saber〕", 1, 5, None, False), ("阿尔托莉雅·卡斯特〔Caster〕", 1, 5, None, False)],
        )
        self.assertIn("宝具1", five_text(ctx))
        self.assertEqual((ctx["title"], ctx["tiles"], ctx["nextTip"]), ("五星从者", [], ""))
        self.assertIn("按本地抽卡记录统计", ctx["subtitle"])
        self.assertIn("fgo同步", ctx["hint"])
        self.assertIn("按本地抽卡记录统计", five_text(ctx))
        four = build_five_context(self.result, self.account, self.data, min_rarity=4)
        self.assertEqual(four["title"], "四星以上从者")
        self.assertEqual([row["name"] for row in four["rows"]], [row["name"] for row in ctx["rows"]], "no ★4 servant in the sample")
        paged = build_five_context(self.result, self.account, self.data, page=2, page_size=1, min_rarity=4)
        self.assertEqual((paged["page"], paged["pages"], paged["nextTip"]), (2, 2, ""))
        self.assertEqual(build_five_context(self.result, self.account, self.data, page=1, page_size=1, min_rarity=4)["nextTip"], "fgo五星 2 4星")

    def test_trend_context_and_text(self) -> None:
        ctx = build_trend_context(self.result, self.account, self.data, now=SERVER_TIME)
        self.assertEqual((ctx["title"], ctx["expected"], ctx["yMax"], ctx["clippedPulls"]), ("五星出率走势", "1%", "25", 0))
        stats = {stat["label"]: stat for stat in ctx["stats"]}
        self.assertEqual((stats["累计五星从者出率"]["value"], stats["累计五星从者出率"]["sub"]), ("22.222%", "期望 1% · 高出 21.222 个百分点"))
        self.assertEqual((stats["累计抽数"]["value"], stats["累计抽数"]["sub"]), ("9抽", "平均 4.5 抽出 1 个五星从者"))
        self.assertEqual((stats["累计五星从者"]["value"], stats["累计五星从者"]["sub"]), ("2骑", "礼装 1 · 期望 0.1 个"))
        self.assertIn('<line class="ref" x1="46" y1="258.3" x2="646" y2="258.3"/>', ctx["chartSvg"], "the 1% baseline")
        self.assertIn('>期望 1%</text>', ctx["chartSvg"])
        self.assertIn('>22.222%</text>', ctx["chartSvg"])
        self.assertEqual(ctx["chartSvg"].count('class="mark"'), 2, "a dot for every ★5 servant")
        self.assertEqual(
            [(row["name"], row["pull"], row["tag"]) for row in ctx["recentFives"]],
            [("阿尔托莉雅·潘德拉贡〔Saber〕", 9, "歪"), ("阿尔托莉雅·卡斯特〔Caster〕", 6, "UP")],
        )
        self.assertEqual((ctx["checkpoints"][0], ctx["checkpoints"][-1]), ("第 1 抽 0.000%", "第 9 抽 22.222%"))
        text = trend_text(ctx)
        self.assertIn("累计五星从者出率 22.222%（期望 1% · 高出 21.222 个百分点）", text)
        self.assertIn("累计出率折线（期望基准 1%）", text)
        self.assertIn("第 6 抽 阿尔托莉雅·卡斯特〔Caster〕（UP）", text)
        self.assertNotIn("纵轴上界", text)

    @staticmethod
    def _pulls(total: int, *fives_at: int) -> list[dict]:
        """``total`` summons a second apart; the ones at the given positions are a ★5 servant."""
        records = [rec(OPEN_EARLY + index, FILLER_CE, "测试礼装", 3, KIND_EQUIP) for index in range(total)]
        for at in fives_at:
            records[at - 1] = rec(OPEN_EARLY + at - 1, 504500, "x", 5, KIND_SERVANT)
        return records

    def test_trend_scale_skips_the_first_tenth_and_names_the_cut_off_points(self) -> None:
        records = self._pulls(400, 3, 300, 301)
        ctx = build_trend_context(analyze(records, self.data), self.account, self.data, now=SERVER_TIME)
        # a ★5 among the first three pulls is 33%, but the first tenth of the record does not set
        # the scale: the highest rate after pull 40 is the 1 / 41 it has sunk to by then, so the
        # axis stops at 2.5% and the line re-enters the plot at pull 40
        self.assertEqual((ctx["yMax"], ctx["clippedPulls"]), ("2.5", 39))
        self.assertEqual((ctx["stats"][0]["value"], ctx["stats"][0]["sub"]), ("0.750%", "期望 1% · 低于 0.250 个百分点"))
        self.assertIn("开头到第 39 抽之间有超出纵轴上界 2.5% 的点，图上未画出", trend_text(ctx))
        self.assertIn("第 300 抽 0.667%", trend_text(ctx))

    def test_trend_without_five_servants_or_records(self) -> None:
        def sub(ctx: dict, label: str) -> str:
            return next(stat["sub"] for stat in ctx["stats"] if stat["label"] == label)

        even = analyze(self._pulls(100, 1), self.data)
        even = build_trend_context(even, self.account, self.data)
        self.assertEqual((even["stats"][0]["value"], sub(even, "累计五星从者出率")), ("1.000%", "期望 1% · 与期望持平"))

        none = build_trend_context(analyze(self._pulls(30), self.data), self.account, self.data)
        self.assertEqual(sub(none, "累计抽数"), "还没有出过五星从者")
        self.assertEqual((none["recentFives"], none["yMax"], none["clippedPulls"]), ([], "2", 0))
        self.assertNotIn("按获得先后", trend_text(none))

        empty = build_trend_context(analyze([], self.data), None, self.data)
        self.assertEqual((empty["stats"][0]["value"], empty["checkpoints"], empty["accountName"]), ("0.000%", [], ""))

    def test_board_sorts_insufficient_samples_last(self) -> None:
        entries = [
            {"name": "新御主", "total": 90, "five": 1, "avg_five": 90.0, "up_rate": None, "luck": "样本不足"},
            {"name": "乙", "total": 500, "five": 5, "avg_five": 100.0, "up_rate": 60.0, "luck": "中规中矩"},
            {"name": "甲", "total": 500, "five": 8, "avg_five": 62.5, "up_rate": 70.0, "luck": "欧皇"},
        ]
        ctx = build_board_context(entries, scope_label="本群")
        self.assertEqual([row["name"] for row in ctx["rows"]], ["甲", "乙", "新御主"])
        self.assertIn("#1 甲", board_text(ctx))

    def test_banners_current_and_upcoming(self) -> None:
        current = build_banners_context(self.data, now=OPEN_LATE + 10)
        self.assertEqual(current["title"], "当前卡池")
        self.assertEqual([row["gachaId"] for row in current["rows"]], [HAKUNO_BANNER, CASTORIA_BANNER])
        self.assertEqual([entry["name"] for entry in current["rows"][0]["featured"]], ["岸波白野"])
        self.assertIn("后结束", current["rows"][0]["endsIn"] + "后结束")
        self.assertIn("当前卡池", banners_text(current))
        upcoming = build_banners_context(self.data, upcoming=True, now=OPEN_LATE + 10)
        self.assertEqual((upcoming["title"], [row["gachaId"] for row in upcoming["rows"]]), ("卡池预告", [CASTORIA_RERUN, 5004, 5005]))
        self.assertIn("开启于", banners_text(upcoming))
        self.assertEqual(build_banners_context(self.data, upcoming=True, now=DAILY_CLOSE + 10)["rows"], [])


if __name__ == "__main__":
    unittest.main()
