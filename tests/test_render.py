"""Tests for ``core.render`` (t2i HTTP rendering and trusted image URL checks)."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests.framework_stub import ensure_framework_stubs  # noqa: E402

ensure_framework_stubs()

from core.render import Renderer, is_trusted_image_url  # noqa: E402


class TrustedUrlTests(unittest.TestCase):
    def test_trusted_hosts_require_https(self) -> None:
        self.assertTrue(is_trusted_image_url("https://static.atlasacademy.io/CN/Faces/f_1001000.png"))
        self.assertTrue(is_trusted_image_url("https://media.fgo.wiki/a/b/c.png"))
        self.assertFalse(is_trusted_image_url("http://static.atlasacademy.io/CN/Faces/f_1001000.png"))
        self.assertFalse(is_trusted_image_url("https://evil.example.com/a.png"))
        self.assertFalse(is_trusted_image_url("not a url"))


class RendererTests(unittest.IsolatedAsyncioTestCase):
    def _make_renderer(self, root: Path, handler) -> Renderer:
        resources = root / "resources"
        resources.mkdir(parents=True, exist_ok=True)
        (resources / "card.html").write_text("<div>{{ msg }}</div>", encoding="utf-8")
        renderer = Renderer(resources, root / "cache", endpoint="http://t2i.local")
        renderer._t2i_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        return renderer

    async def test_render_html_writes_jpeg_on_200_image(self) -> None:
        seen: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append({"url": str(request.url), "body": json.loads(request.content)})
            return httpx.Response(200, content=b"\xff\xd8\xff\xe0fake-jpeg", headers={"content-type": "image/jpeg"})

        with tempfile.TemporaryDirectory() as tmpdir:
            renderer = self._make_renderer(Path(tmpdir), handler)
            try:
                out = await renderer.render_html("card.html", {"msg": "hello"}, viewport_width=800)
                self.assertIsNotNone(out)
                self.assertTrue(out.is_file())
                self.assertEqual(out.stat().st_mode & 0o777, 0o600)
                self.assertEqual(out.suffix, ".jpg")
                self.assertEqual(seen[0]["url"], "http://t2i.local/text2img/generate")
                self.assertIn("<div>hello</div>", seen[0]["body"]["html"])
                self.assertEqual(seen[0]["body"]["options"]["viewport_width"], 800)
            finally:
                await renderer.close()

    async def test_render_html_returns_none_on_error_or_non_image(self) -> None:
        def error_handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(500, text="boom")

        def html_handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, text="<html>err</html>", headers={"content-type": "text/html"})

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            r1 = self._make_renderer(root, error_handler)
            try:
                self.assertIsNone(await r1.render_html("card.html", {"msg": "x"}))
            finally:
                await r1.close()

            r2 = self._make_renderer(root, html_handler)
            try:
                self.assertIsNone(await r2.render_html("card.html", {"msg": "x"}))
            finally:
                await r2.close()


if __name__ == "__main__":
    unittest.main()
