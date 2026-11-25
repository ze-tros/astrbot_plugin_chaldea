"""Playwright + Jinja2 HTML-to-JPEG card renderer."""

from __future__ import annotations

import asyncio
import hashlib
import re
import time
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
import jinja2
from astrbot.api import logger

CACHE_MAX_AGE_SECONDS = 300
DEVICE_SCALE_FACTOR = 2.0
MAX_TEXTURE_PX = 16384
MAX_CARD_PX = 30000
IMG_CACHE_TTL_SECONDS = 30 * 86400
IMG_CACHE_MAX_BYTES = 5 * 1024 * 1024
TRUSTED_IMAGE_HOSTS = ("static.atlasacademy.io", "media.fgo.wiki", "fgo.wiki")

_HTML_IMG_URL_RE = re.compile(
    r"""(?:src\s*=\s*["']|url\(\s*["']?)(https://[^"')\s>]+)["') ]?""",
    re.I,
)


def is_trusted_image_url(url: str) -> bool:
    """Return True if ``url`` is HTTPS and hosted on a known FGO asset CDN (Atlas Academy / Mooncell)."""
    try:
        parsed = urlparse(str(url or "").strip())
    except ValueError:
        return False
    if parsed.scheme.lower() != "https" or not parsed.hostname:
        return False
    host = parsed.hostname.lower()
    return any(host == suffix or host.endswith(f".{suffix}") for suffix in TRUSTED_IMAGE_HOSTS)


def _capture_is_usable(path: Path) -> bool:
    try:
        return path.is_file() and path.stat().st_size > 0
    except OSError:
        return False


class Renderer:
    """Render Jinja2 HTML templates inside ``resources_dir`` to JPEG cards."""

    def __init__(
        self,
        resources_dir: Path,
        cache_dir: Path,
        timeout_ms: int = 30000,
    ) -> None:
        self.resources_dir = Path(resources_dir).resolve()
        self.cache_dir = Path(cache_dir).resolve()
        self.timeout_ms = int(timeout_ms or 30000)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._env = jinja2.Environment(
            loader=jinja2.FileSystemLoader(str(self.resources_dir)),
            autoescape=True,
        )
        self._lock = asyncio.Lock()
        self._playwright: Any = None
        self._browser: Any = None
        self._img_cache_dir = self.cache_dir / "img_cache"
        self._img_cache_dir.mkdir(parents=True, exist_ok=True)
        self._http_client: httpx.AsyncClient | None = None

    async def start(self) -> bool:
        """Lazily start the shared headless Chromium browser."""
        async with self._lock:
            if self._browser is not None:
                if self._browser.is_connected():
                    return True
                logger.warning("检测到 Chromium 连接断开，正在重建")
                await self._stop_locked()
            try:
                from playwright.async_api import async_playwright
            except ImportError:
                logger.error("未安装 playwright，图片渲染不可用")
                return False
            try:
                self._playwright = await async_playwright().start()
                self._browser = await self._playwright.chromium.launch()
                return True
            except Exception as exc:  # noqa: BLE001
                logger.error(
                    "启动 Chromium 失败（是否已执行 playwright install chromium?）: %s",
                    exc,
                )
                await self._stop_locked()
                return False

    async def close(self) -> None:
        """Close the shared browser, HTTP image client, and Playwright runtime."""
        if self._http_client is not None:
            try:
                await self._http_client.aclose()
            except Exception as exc:  # noqa: BLE001
                logger.debug("关闭图片缓存客户端失败: %s", exc)
            self._http_client = None
        async with self._lock:
            await self._stop_locked()

    async def _stop_locked(self) -> None:
        if self._browser is not None:
            try:
                await self._browser.close()
            except Exception as exc:  # noqa: BLE001
                logger.debug("关闭浏览器失败: %s", exc)
            self._browser = None
        if self._playwright is not None:
            try:
                await self._playwright.stop()
            except Exception as exc:  # noqa: BLE001
                logger.debug("停止 playwright 失败: %s", exc)
            self._playwright = None

    def _prune_cache(self) -> None:
        cutoff = time.time() - CACHE_MAX_AGE_SECONDS
        try:
            for pattern in ("render_*.jpg", "render_*.png"):
                for path in self.cache_dir.glob(pattern):
                    if path.stat().st_mtime < cutoff:
                        path.unlink(missing_ok=True)
        except OSError as exc:
            logger.debug("清理渲染缓存失败: %s", exc)

    async def prefetch_urls(self, urls: list[str] | tuple[str, ...] | Any) -> dict[str, str]:
        """Pre-download trusted HTTPS image URLs into ``render_cache/images``."""
        unique = [
            u for u in dict.fromkeys(str(x or "").strip() for x in urls)
            if is_trusted_image_url(u)
        ]
        if not unique:
            return {}
        now = time.time()
        replacements: dict[str, str] = {}
        to_fetch: list[tuple[str, Path]] = []

        for url in unique:
            ext = Path(urlparse(url).path).suffix.lower()
            if ext not in (".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg"):
                ext = ".img"
            digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:32]
            local_path = self._img_cache_dir / f"{digest}{ext}"
            try:
                if local_path.is_file() and local_path.stat().st_size > 0:
                    if now - local_path.stat().st_mtime < IMG_CACHE_TTL_SECONDS:
                        replacements[url] = local_path.resolve().as_uri()
                        continue
            except OSError:
                pass
            to_fetch.append((url, local_path))

        if to_fetch:
            if self._http_client is None:
                self._http_client = httpx.AsyncClient(timeout=4.0, follow_redirects=True)
            sem = asyncio.Semaphore(8)

            async def _fetch_one(u: str, dest: Path) -> None:
                async with sem:
                    try:
                        resp = await self._http_client.get(u)  # type: ignore[union-attr]
                        if resp.status_code == 200 and 0 < len(resp.content) <= IMG_CACHE_MAX_BYTES:
                            tmp = dest.with_name(dest.name + f".{uuid.uuid4().hex[:6]}.tmp")
                            tmp.write_bytes(resp.content)
                            tmp.replace(dest)
                            replacements[u] = dest.resolve().as_uri()
                    except Exception:  # noqa: BLE001
                        pass

            await asyncio.gather(*(_fetch_one(u, p) for u, p in to_fetch))

        return replacements

    async def _prefetch_images(self, html: str) -> str:
        urls = _HTML_IMG_URL_RE.findall(html)
        replacements = await self.prefetch_urls(urls)
        if not replacements:
            return html
        for remote_url, file_uri in replacements.items():
            html = html.replace(remote_url, file_uri)
        return html

    async def _wait_page_ready(self, page: Any) -> None:
        await page.evaluate(
            """() => {
                const imgPromises = Array.from(document.images).map(img => {
                    if (img.complete) return Promise.resolve();
                    return Promise.race([
                        new Promise(resolve => {
                            img.onload = resolve;
                            img.onerror = resolve;
                        }),
                        new Promise(resolve => setTimeout(resolve, 2000)),
                    ]);
                });
                const bgUrls = new Set();
                for (const el of document.querySelectorAll('*')) {
                    const bg = getComputedStyle(el).backgroundImage;
                    if (!bg || bg === 'none') continue;
                    const matches = bg.matchAll(/url\\(["']?(https?:\\/\\/[^"')]+)["']?\\)/g);
                    for (const m of matches) bgUrls.add(m[1]);
                }
                const bgPromises = Array.from(bgUrls).map(u => Promise.race([
                    new Promise(resolve => {
                        const probe = new Image();
                        probe.onload = resolve;
                        probe.onerror = resolve;
                        probe.src = u;
                    }),
                    new Promise(resolve => setTimeout(resolve, 2000)),
                ]));
                return Promise.all([
                    document.fonts ? document.fonts.ready.catch(() => null) : Promise.resolve(),
                    ...imgPromises,
                    ...bgPromises,
                ]);
            }"""
        )

    async def render_html(
        self,
        template_name: str,
        data: dict[str, Any],
        viewport_width: int = 1300,
        device_scale_factor: float | None = None,
        image_type: str = "jpeg",
    ) -> Path | None:
        """Render a template under ``resources_dir`` to a JPEG or PNG file."""
        res_uri = self.resources_dir.as_uri().rstrip("/") + "/"
        render_data = dict(data or {})
        render_data["pluResPath"] = res_uri
        render_data["_res_path"] = res_uri
        try:
            html = self._env.get_template(template_name).render(**render_data)
        except Exception as exc:  # noqa: BLE001
            logger.error("渲染模板 %s 失败: %s", template_name, exc)
            return None

        if not await self.start():
            return None

        self._prune_cache()
        html = await self._prefetch_images(html)
        width = max(320, int(viewport_width or 1300))
        scale = float(device_scale_factor or DEVICE_SCALE_FACTOR)
        fmt = "png" if str(image_type).lower() == "png" else "jpeg"
        ext = "png" if fmt == "png" else "jpg"
        token = uuid.uuid4().hex[:8]
        tmp_html = self.cache_dir / f"tmp_{token}.html"
        output = self.cache_dir / f"render_{token}.{ext}"
        page = None
        context = None
        try:
            tmp_html.write_text(html, encoding="utf-8")
            html_uri = tmp_html.resolve().as_uri()

            context = await self._browser.new_context(
                device_scale_factor=scale,
                viewport={"width": width, "height": 800},
            )
            page = await context.new_page()
            await page.goto(html_uri, wait_until="load", timeout=self.timeout_ms)
            await self._wait_page_ready(page)
            target = page.locator("body > *").first
            box = await target.bounding_box()

            if box and max(box["width"], box["height"]) > MAX_CARD_PX:
                logger.warning(
                    "页面尺寸 %.0fx%.0fpx 超过最大卡片高度限制 %dpx，已回退文本输出",
                    box["width"],
                    box["height"],
                    MAX_CARD_PX,
                )
                return None

            if box and max(box["width"], box["height"]) * scale > MAX_TEXTURE_PX:
                fallback_scale = (
                    2.0
                    if scale > 2.0 and max(box["width"], box["height"]) * 2.0 <= MAX_TEXTURE_PX
                    else 1.0
                )
                logger.info(
                    "页面尺寸 %.0fx%.0fpx 超过 %.1fx 纹理上限，降级为 %.1fx 渲染",
                    box["width"],
                    box["height"],
                    scale,
                    fallback_scale,
                )
                await page.close()
                await context.close()
                context = await self._browser.new_context(
                    device_scale_factor=fallback_scale,
                    viewport={"width": width, "height": 800},
                )
                page = await context.new_page()
                await page.goto(html_uri, wait_until="load", timeout=self.timeout_ms)
                await self._wait_page_ready(page)
                target = page.locator("body > *").first
                box = await target.bounding_box()
                if box and max(box["width"], box["height"]) > MAX_CARD_PX:
                    logger.warning(
                        "页面尺寸 %.0fx%.0fpx 超过最大卡片高度限制 %dpx，已回退文本输出",
                        box["width"],
                        box["height"],
                        MAX_CARD_PX,
                    )
                    return None

            shot_kwargs: dict[str, Any] = {"path": str(output), "type": fmt}
            if fmt == "jpeg":
                shot_kwargs["quality"] = 92

            if box:
                need_w = int(box["width"]) + 4
                if need_w > width:
                    await page.set_viewport_size(
                        {
                            "width": need_w,
                            "height": max(800, min(int(box["height"]) + 4, MAX_TEXTURE_PX)),
                        }
                    )
                await target.screenshot(**shot_kwargs)
            else:
                await page.screenshot(full_page=True, **shot_kwargs)

            if not _capture_is_usable(output):
                logger.error("渲染 %s 产出空文件", template_name)
                output.unlink(missing_ok=True)
                return None
            return output
        except Exception as exc:  # noqa: BLE001
            logger.error("渲染 %s 截图失败: %s", template_name, exc)
            output.unlink(missing_ok=True)
            if self._browser is not None and not self._browser.is_connected():
                async with self._lock:
                    await self._stop_locked()
            return None
        finally:
            if page is not None:
                try:
                    await page.close()
                except Exception as exc:  # noqa: BLE001
                    logger.debug("关闭页面失败: %s", exc)
            if context is not None:
                try:
                    await context.close()
                except Exception as exc:  # noqa: BLE001
                    logger.debug("关闭上下文失败: %s", exc)
            try:
                tmp_html.unlink(missing_ok=True)
            except OSError as exc:
                logger.debug("清理临时 HTML 失败: %s", exc)
