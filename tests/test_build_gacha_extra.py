"""Tests for the supplement builder's reading of Mooncell's daily rotation tables.

``scripts/build_gacha_extra.py`` is a maintenance script; what is tested here is the pure part
that turns a banner page's ``卡池日替情况`` table into time spans, since every daily banner's
pickup list rests on it.
"""

from __future__ import annotations

import sys
import unittest
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for directory in (ROOT, ROOT / "scripts"):
    if str(directory) not in sys.path:
        sys.path.insert(0, str(directory))

from tests.framework_stub import ensure_framework_stubs

ensure_framework_stubs()

from build_gacha_extra import CN_TIME, alike, ranges_of, rotation_spans, title_pickups  # noqa: E402
from core.gamedata import GameData  # noqa: E402
from tests.fixtures import CASTORIA_BANNER, HAKUNO_BANNER, make_snapshot  # noqa: E402


def cn(text: str) -> int:
    return int(datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=CN_TIME).timestamp())


class RotationTableTests(unittest.TestCase):
    def test_cells_on_one_line_and_a_range_over_two_lines(self) -> None:
        page = (
            "==推荐召唤具体情况==\n===卡池日替情况===\n"
            '{| class="wikitable"\n!width="50%"|每日替换推荐召唤期间\n!width="50%"|五星推荐召唤从者\n|-\n'
            "|6月4日(周一) 维护后～6月5日(周二) 23:59||[[文件:Servant 090.png|60px|link=尼禄·克劳狄乌斯〔新娘〕]]\n|-\n"
            "|6月6日(周三) 0:00～6月7日(周四) 23:59||[[文件:Servant 012.png|60px|link=吉尔伽美什]]\n|}\n"
            "==推荐卡牌抽取概率==\n{| class=\"wikitable\"\n|-\n! colspan=\"2\" |5星从者\n|-\n|0.7%\n|}"
        )
        start, end = cn("2018-06-04 17:00"), cn("2018-06-18 23:59")
        self.assertEqual(
            rotation_spans(page, start, end),
            (
                [
                    (start, cn("2018-06-05 23:59"), ["尼禄·克劳狄乌斯〔新娘〕"]),
                    (cn("2018-06-06 00:00"), cn("2018-06-07 23:59"), ["吉尔伽美什"]),
                ],
                0,
            ),
        )

    def test_several_spans_in_one_cell_across_new_year(self) -> None:
        cell = (
            "12月30日(周四) 维护后～12月31日(周五) 23:59<br/>1月7日(周五) 0:00～23:59<br/>"
            "1月14日(周五) 0:00～1月15日(周六) 13:59"
        )
        page = (
            "===卡池日替情况===\n{| class=\"wikitable\"\n! 推荐召唤时段\n! 推荐召唤从者\n! 推荐召唤概念礼装\n|-\n"
            f"|{cell}\n|[[文件:Servant 302.png|60px|link=千子村正]]\n|[[文件:礼装 1333.png|60px|link=春之琴弦]]\n|}}"
        )
        start, end = cn("2021-12-30 17:00"), cn("2022-01-15 13:59")
        self.assertEqual(
            rotation_spans(page, start, end),
            (
                [
                    (start, cn("2021-12-31 23:59"), ["千子村正"]),
                    (cn("2022-01-07 00:00"), cn("2022-01-07 23:59"), ["千子村正"]),
                    (cn("2022-01-14 00:00"), cn("2022-01-15 13:59"), ["千子村正"]),
                ],
                0,
            ),
            "the year comes from the banner's own dates, and craft essences are not servants",
        )

    def test_template_icons_and_the_last_minutes_of_a_banner(self) -> None:
        page = (
            "===卡池日替情况===\n{| class=\"wikitable\"\n!时段\n!5星从者\n!4星从者\n|-\n"
            "|12月21日(五) 18:00～<br />12月23日(日) 23:59\n|{{拿破仑|size=60px}}\n|{{瓦尔基里|size=60px}} {{托马斯·爱迪生|size=60px}}\n|-\n"
            "|12月24日(一) 0:00～23:59<br/>12月31日(二) 0:00～维护前\n|{{拿破仑|size=60px}}\n|{{瓦尔基里|size=60px}}\n|}"
        )
        start, end = cn("2018-12-21 18:00"), cn("2018-12-31 12:59")
        spans, dropped = rotation_spans(page, start, end)
        self.assertEqual(dropped, 0)
        self.assertEqual([(span[0], span[1]) for span in spans], [(start, cn("2018-12-23 23:59")), (cn("2018-12-24 00:00"), cn("2018-12-24 23:59")), (cn("2018-12-31 00:00"), end)])
        self.assertEqual(spans[0][2], ["拿破仑", "瓦尔基里", "托马斯·爱迪生"])

    def test_the_schedule_of_another_server_is_left_out(self) -> None:
        page = "===卡池日替情况===\n{| class=\"wikitable\"\n!时段\n!从者\n|-\n|8月29日(周三) 18:00～ 8月31日(周五) 23:59||[[文件:Servant 012.png|60px|link=吉尔伽美什]]\n|}"
        self.assertEqual(rotation_spans(page, cn("2019-09-30 17:00"), cn("2019-10-14 13:59")), ([], 1), "dates outside the 国服 banner are not its rotation")
        self.assertEqual(rotation_spans("no table here", 0, 1), ([], 0))

    def test_lines_of_a_time_cell(self) -> None:
        self.assertEqual(ranges_of("1月7日(周二) 19:00～<br />1月9日(周四) 23:59<br/>1月10日(周五) 0:00～23:59"), ["1月7日(周二) 19:00～ 1月9日(周四) 23:59", "1月10日(周五) 0:00～23:59"])
        self.assertEqual(ranges_of("4月28日(周三)\n0:00～23:59"), ["4月28日(周三) 0:00～23:59"], "a line break between the date and the time")

    def test_24_00_and_invalid_clock_in_rotation_spans(self) -> None:
        page = (
            "===卡池日替情况===\n"
            "{| class=\"wikitable\"\n!时段\n!从者\n|-\n"
            "|12月24日(一) 0:00～24:00<br/>12月25日(二) 0:00～25:99\n|{{拿破仑|size=60px}}\n|}"
        )
        start, end = cn("2018-12-24 00:00"), cn("2018-12-26 00:00")
        spans, dropped = rotation_spans(page, start, end)
        self.assertEqual(dropped, 1)
        self.assertEqual([(s[0], s[1]) for s in spans], [(cn("2018-12-24 00:00"), cn("2018-12-25 00:00"))])


class TitleAndLikenessTests(unittest.TestCase):
    def setUp(self) -> None:
        self.data = GameData(make_snapshot())

    def test_the_servant_before_推荐召唤_and_the_class_behind_it(self) -> None:
        # two ★5 are called 阿尔托莉雅·卡斯特: only the class behind the name tells them apart
        self.assertEqual(title_pickups(self.data, "新年2025 阿尔托莉雅·卡斯特推荐召唤"), [])
        self.assertEqual(title_pickups(self.data, "新年2025 阿尔托莉雅·卡斯特（魔术师）推荐召唤"), [504500])
        self.assertEqual(title_pickups(self.data, "「冠位戴冠战：Berserker」\n阿尔托莉雅·卡斯特（狂战士）推荐召唤"), [704700])
        self.assertEqual(title_pickups(self.data, "新年2025 阿尔托莉雅·卡斯特（Berserker）推荐召唤"), [704700])
        self.assertEqual(title_pickups(self.data, "「冠位戴冠战：Caster」 玉藻前（魔术师）推荐召唤(每日替换)"), [500300])
        # a parenthetical may be the servant's other name or its class rather than a class word
        self.assertEqual(title_pickups(self.data, "白色情人节回忆\n玉藻前(Lancer)&白色情人节2024概念礼装"), [302400])
        self.assertEqual(title_pickups(self.data, "白色情人节回忆\n玉藻前&白色情人节2024概念礼装"), [], "two ★5 are called 玉藻前 here")
        # only a ★5 is read as the pickup: 岸波白野 is a ★4 here
        self.assertEqual(title_pickups(self.data, "「冠位戴冠战：Caster」 岸波白野推荐召唤"), [])
        for name in ("新年2025推荐召唤", "剧情召唤", "「冠位戴冠战：Caster」", "阿周那&礼装推荐召唤"):
            self.assertEqual(title_pickups(self.data, name), [], name)

    def test_names_are_compared_ignoring_wording_that_carries_nothing(self) -> None:
        self.assertEqual(alike("新年2024 格里戈里·拉斯普京推荐召唤", "新年2024推荐召唤"), 1.0)
        self.assertGreaterEqual(alike("「Fate/Samurai Remnant」发售纪念\n宫本武藏(剑士)推荐召唤", "「Fate/Samurai Remnant」特别纪念推荐召唤"), 0.6)
        self.assertEqual(alike("新年卡池0224", "“山中老人”推荐召唤"), 0.0)
        self.assertEqual(alike(CASTORIA_BANNER and "「冠位戴冠战：Caster」 阿尔托莉雅·卡斯特推荐召唤", HAKUNO_BANNER and "限时 岸波白野推荐召唤"), 0.0)


if __name__ == "__main__":
    unittest.main()
