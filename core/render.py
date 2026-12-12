"""Jinja2 HTML-to-image card renderer backed by the AstrBot t2i HTTP service."""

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

from .storage import run_write, write_private

CACHE_MAX_AGE_SECONDS = 300
CARD_WIDTH = 720
DEVICE_SCALE_FACTOR = 2.0
IMG_CACHE_TTL_SECONDS = 30 * 86400
IMG_CACHE_MAX_BYTES = 5 * 1024 * 1024
TRUSTED_IMAGE_HOSTS = ("static.atlasacademy.io", "media.fgo.wiki", "fgo.wiki")
DEFAULT_T2I_ENDPOINT = "http://127.0.0.1:8999"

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
    """Render Jinja2 HTML templates inside ``resources_dir`` to image cards.

    Rendering is delegated to the local AstrBot t2i service so this plugin no
    longer needs to keep its own Playwright/Chromium instance alive.
    """

    def __init__(
        self,
        resources_dir: Path,
        cache_dir: Path,
        timeout_ms: int = 30000,
        endpoint: str | None = None,
    ) -> None:
        self.resources_dir = Path(resources_dir).resolve()
        self.cache_dir = Path(cache_dir).resolve()
        self.timeout_ms = int(timeout_ms or 30000)
        self.endpoint = (endpoint or DEFAULT_T2I_ENDPOINT).rstrip("/")
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._env = jinja2.Environment(
            loader=jinja2.FileSystemLoader(str(self.resources_dir)),
            autoescape=True,
        )
        self._img_cache_dir = self.cache_dir / "img_cache"
        self._img_cache_dir.mkdir(parents=True, exist_ok=True)
        self._http_client: httpx.AsyncClient | None = None
        self._t2i_client: httpx.AsyncClient | None = None

    async def start(self) -> bool:
        """Kept for API compatibility; the t2i service is contacted on demand."""
        return True

    async def close(self) -> None:
        """Close the image-cache and t2i HTTP clients."""
        if self._http_client is not None:
            try:
                await self._http_client.aclose()
            except Exception as exc:  # noqa: BLE001
                logger.debug("关闭图片缓存客户端失败: %s", exc)
            self._http_client = None
        if self._t2i_client is not None:
            try:
                await self._t2i_client.aclose()
            except Exception as exc:  # noqa: BLE001
                logger.debug("关闭 t2i 客户端失败: %s", exc)
            self._t2i_client = None

    def _t2i(self) -> httpx.AsyncClient:
        if self._t2i_client is None:
            self._t2i_client = httpx.AsyncClient(
                timeout=max(10.0, self.timeout_ms / 1000 + 10),
                follow_redirects=True,
            )
        return self._t2i_client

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
        """Pre-download trusted HTTPS image URLs into ``render_cache/img_cache``."""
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

    async def render_html(
        self,
        template_name: str,
        data: dict[str, Any],
        viewport_width: int = CARD_WIDTH,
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

        self._prune_cache()
        html = await self._prefetch_images(html)
        width = max(320, int(viewport_width or CARD_WIDTH))
        scale = float(device_scale_factor or DEVICE_SCALE_FACTOR)
        fmt = "png" if str(image_type).lower() == "png" else "jpeg"
        ext = "png" if fmt == "png" else "jpg"
        output = self.cache_dir / f"render_{uuid.uuid4().hex}.{ext}"

        options: dict[str, Any] = {
            "type": fmt,
            "full_page": False,
            "selector": "body > *",
            "viewport_width": width,
            "device_scale_factor": scale,
            "timeout": self.timeout_ms,
        }
        if fmt == "jpeg":
            options["quality"] = 92

        try:
            resp = await self._t2i().post(
                f"{self.endpoint}/text2img/generate",
                json={"html": html, "options": options},
            )
        except Exception as exc:  # noqa: BLE001
            logger.error("调用 t2i 服务渲染 %s 失败: %s", template_name, exc)
            return None

        if resp.status_code != 200 or not resp.content:
            logger.error(
                "t2i 渲染 %s 返回 %s: %s",
                template_name,
                resp.status_code,
                resp.headers.get("content-type", ""),
            )
            return None
        content_type = resp.headers.get("content-type", "")
        if not content_type.startswith("image/"):
            logger.error("t2i 返回非图片内容(%s)", content_type)
            return None

        try:
            await run_write(write_private, output, resp.content)
        except OSError as exc:
            logger.error("保存渲染结果失败: %s", exc)
            return None
        if not _capture_is_usable(output):
            logger.error("渲染 %s 产出空文件", template_name)
            output.unlink(missing_ok=True)
            return None
        return output
