"""Render the shipped Jinja templates without needing t2i or a network connection."""

from __future__ import annotations

import random
import re
import unittest

import jinja2

from scripts.render_preview import RESOURCES, build_contexts


class CardTemplateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.env = jinja2.Environment(
            loader=jinja2.FileSystemLoader(str(RESOURCES)),
            autoescape=True,
            undefined=jinja2.StrictUndefined,
        )
        state = random.getstate()
        try:
            cls.cards = build_contexts()
        finally:
            random.setstate(state)

    def render(self, name: str, **overrides) -> str:
        data, _, path = self.cards[name]
        return self.env.get_template(path).render(**{**data, **overrides}, pluResPath="/assets/")

    def test_every_template_has_a_mobile_preview_and_styles(self) -> None:
        templates = {str(path.relative_to(RESOURCES)) for path in RESOURCES.glob("*/*.html") if path.parent.name != "common"}
        self.assertEqual(templates, {t for _, _, t in self.cards.values()})
        for name, (data, width, _) in self.cards.items():
            with self.subTest(name=name):
                self.assertEqual(width, 720)
                html = self.render(name)
                self.assertEqual(html.count("<article>"), 1)
                self.assertIn("/assets/common/base.css", html)
                for css in re.findall(r'href="/assets/([^"]+\.css)"', html):
                    self.assertTrue((RESOURCES / css).is_file(), css)
                if data.get("nextTip"):
                    self.assertIn(data["nextTip"], html)

    def test_account_privacy_and_user_escaping(self) -> None:
        html = self.render("account", bilibili=None, masterName="<script>test</script>")
        self.assertIn("&lt;script&gt;", html)
        self.assertNotIn("<script>", html)
        self.assertNotIn("27182818", html)
        self.assertNotIn("某位御主", html)

    def test_summary_and_progress_caveats(self) -> None:
        html = self.render("pity", complete=False, daily=True, inferred=True)
        for hint in ("本地记录不全", "日替卡池", "推断"):
            self.assertIn(hint, html)
        no_target = self.render("pity", targets=[], bannerName="", note="")
        self.assertIn("fgo目标", no_target)
        self.assertNotIn("距确定召唤", no_target)
        self.assertIn('class="line-chart"', self.render("trend"))
        self.assertIn("早期", self.render("trend"))
        self.assertNotIn("早期", self.render("trend-local"))

    def test_empty_lists_and_missing_portraits(self) -> None:
        for name in ("box", "inventory", "records", "five", "gacha-counts", "banners", "banners-upcoming"):
            with self.subTest(name=name):
                self.assertIn('class="empty"', self.render(name, rows=[], total=0, nextTip=""))
        row = self.cards["box"][0]["rows"][0]
        html = self.render("box", rows=[dict(row, face="", name="示例从者")])
        self.assertIn("示例从者", html)
        self.assertNotIn("<img", html)

    def test_help_separates_queries_and_management(self) -> None:
        first, second = self.render("help"), self.render("help-admin")
        self.assertIn("fgo抽卡", first)
        self.assertNotIn("fgo删除账号", first)
        self.assertIn("fgo删除账号", second)
        self.assertIn("fgo导入", second)
        self.assertIn("fgo帮助 2", first)

    def test_board_highlights_only_the_first_three_overall(self) -> None:
        self.assertEqual(self.render("board").count('class="rank podium'), 3)
        rows = [dict(row, rank=row["rank"] + 10) for row in self.cards["board"][0]["rows"]]
        self.assertNotIn("podium", self.render("board", rows=rows, page=2, pages=2))
