"""Bounded input and format detection for the summon-record importer."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import socket
import time
from pathlib import Path
from typing import Any

import httpx

from .account import decode_toplogin, is_toplogin
from .gacha import ImportResult, parse_import_payload, parse_record_lines
from .gamedata import GameData

MAX_SOURCE_BYTES = 8 * 1024 * 1024
MAX_REDIRECTS = 3
TOO_LARGE = "文件过大（上限 8MB）。"


def read_local_file(path: str) -> tuple[str | None, str]:
    try:
        with Path(path).open("rb") as stream:
            content = stream.read(MAX_SOURCE_BYTES + 1)
    except OSError:
        return None, "读取文件失败，请重新发送文件。"
    if len(content) > MAX_SOURCE_BYTES:
        return None, TOO_LARGE
    return content.decode("utf-8-sig", errors="replace"), ""


def _public_address(url: httpx.URL) -> str | None:
    if url.scheme not in ("http", "https") or not url.host or url.userinfo:
        return None
    try:
        infos = socket.getaddrinfo(url.raw_host.decode("ascii"), None, type=socket.SOCK_STREAM)
        addresses = [ipaddress.ip_address(info[4][0]) for info in infos]
    except (OSError, ValueError):
        return None
    if not addresses or any(not ip.is_global or ip.is_multicast for ip in addresses):
        return None
    return str(addresses[0])


async def download(client: httpx.AsyncClient, link: str) -> tuple[str | None, str]:
    """Validate each hop and connect directly to the checked address, preserving TLS SNI."""
    try:
        url = httpx.URL(link)
        for _ in range(MAX_REDIRECTS + 1):
            address = await asyncio.to_thread(_public_address, url)
            if not address:
                return None, "仅支持公网 http(s) 链接。"
            headers = {"Host": url.netloc.decode("ascii"), "Accept-Encoding": "identity", "Cookie": ""}
            async with client.stream(
                "GET", url.copy_with(host=address), headers=headers,
                extensions={"sni_hostname": url.raw_host.decode("ascii")}, follow_redirects=False,
            ) as response:
                if response.is_redirect:
                    location = response.headers.get("location")
                    if not location:
                        return None, "下载失败：链接发生了无效的跳转。"
                    url = url.join(location)
                    continue
                if response.status_code >= 400:
                    return None, f"下载失败：HTTP {response.status_code}。"
                if response.headers.get("content-encoding", "identity").lower() != "identity":
                    return None, "请直接上传未压缩的记录文件。"
                content = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(content) + len(chunk) > MAX_SOURCE_BYTES:
                        return None, TOO_LARGE
                    content.extend(chunk)
                return content.decode("utf-8-sig", errors="replace"), ""
    except (httpx.HTTPError, httpx.InvalidURL, ValueError):
        return None, "下载失败，请检查链接或直接上传文件。"
    return None, "下载失败：链接跳转次数过多。"


def _reject_constant(value: str) -> None:
    raise ValueError(f"Invalid JSON constant: {value}")


def parse_import_text(text: str, game_data: GameData) -> ImportResult | str:
    stripped = text.strip()
    now = int(time.time())
    data: Any = None
    try:
        data = json.loads(stripped, parse_constant=_reject_constant)
    except json.JSONDecodeError:
        # A damaged export is not a list of hand-written card names. Keep accepting
        # bracketed class markers such as "[Caster]" in the text format.
        if stripped.startswith("{") or (
            stripped.startswith("[") and stripped[1:].lstrip().startswith(("{", '"', "["))
        ):
            return "JSON 格式错误，请检查文件是否完整。"
        data = decode_toplogin(stripped)
    if isinstance(data, dict) and is_toplogin(data):
        parsed = parse_import_payload(data, game_data, now=now, source="snapshot")
        if not parsed.records:
            return "这是 toplogin 账号数据文件，里面没有召唤履历。账号信息在 `fgo登录` 后会自动同步。"
        return parsed
    if data is not None:
        return parse_import_payload(data, game_data, now=now)
    return parse_record_lines(stripped, game_data, now=now)
