"""Unit tests for the Bilibili game SDK QR login (scan → access_key)."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests.framework_stub import ensure_framework_stubs

ensure_framework_stubs()

from core import bili_auth  # noqa: E402
from core.bili_auth import (  # noqa: E402
    SDK_BASE,
    SDK_HEADERS,
    STATE_AUTHORIZED,
    STATE_EXPIRED,
    STATE_WAITING_CONFIRM,
    STATE_WAITING_SCAN,
    BiliAuth,
    BiliAuthError,
    build_qr_content,
    parse_poll,
    sdk_sign,
)

TICKET = "0123456789abcdef0123456789abcdef"
GENERATE = {
    "requestId": "x",
    "timestamp": "1795575836200",
    "code": 0,
    "message": "success",
    "data": {"ticket": TICKET, "redirect_url": "https://game.bilibili.com/sdk/scanH5/", "game_base_id": 49},
}
WAITING = {"requestId": "y", "timestamp": "1795575836307", "code": 710000, "message": "等待扫码", "server_message": ""}
AUTHORIZED = {"code": 0, "message": "success", "data": {"uid": 1234567, "access_key": "ak-123", "uname": "B站昵称"}}


def form_of(request: httpx.Request) -> dict[str, str]:
    return {key: value for key, value in (pair.split("=", 1) for pair in request.content.decode().split("&") if "=" in pair)}


class SignAndQrContentTests(unittest.TestCase):
    def test_sign_covers_sorted_values_then_app_key(self) -> None:
        params = {"timestamp": "1795575836200", **SDK_BASE}
        signed = dict(params, sign="ignored")
        expected = bili_auth.hashlib.md5(
            ("".join(params[name] for name in sorted(params)) + bili_auth.SDK_KEY).encode()
        ).hexdigest()
        self.assertEqual(sdk_sign(signed), expected)
        self.assertNotEqual(sdk_sign(dict(params, timestamp="1")), expected)

    def test_qr_content_uses_the_official_redirect_and_falls_back_to_the_native_link(self) -> None:
        url = build_qr_content(TICKET, "https://game.bilibili.com/sdk/scanH5/", 49)
        self.assertTrue(url.startswith("https://game.bilibili.com/sdk/scanH5/?"))
        self.assertIn(f"ticket={TICKET}", url)
        self.assertIn("fromNative=biligame%3A%2F%2Fportal%2Fauth%2Flogin%2Fqrcode", url)
        self.assertIn("id=49", url)
        self.assertIn("st=0", url)

        # anything that is not a plain bilibili https link is never put into the QR
        for bad in (
            "http://game.bilibili.com/sdk/scanH5/",
            "https://evil.example/scan",
            "https://game.bilibili.com.evil.example/scan",
            "https://user@game.bilibili.com/sdk/scanH5/",
            "https://game.bilibili.com:8443/sdk/scanH5/",
            "https://game.bilibili.com/sdk/scanH5/?a=1",
            "",
            None,
        ):
            with self.subTest(redirect=bad):
                self.assertEqual(build_qr_content(TICKET, bad, 49), f"{bili_auth.QR_FROM_NATIVE}?{TICKET}")


class PollParsingTests(unittest.TestCase):
    def test_states(self) -> None:
        self.assertEqual(parse_poll(WAITING), (STATE_WAITING_SCAN, {}))
        self.assertEqual(parse_poll(dict(WAITING, code=710002)), (STATE_WAITING_CONFIRM, {}))
        self.assertEqual(parse_poll(dict(WAITING, code=710001)), (STATE_EXPIRED, {}))
        state, credential = parse_poll(AUTHORIZED)
        self.assertEqual(state, STATE_AUTHORIZED)
        self.assertEqual(credential, {"uid": "1234567", "access_key": "ak-123", "uname": "B站昵称"})

    def test_username_field_is_accepted_and_blanks_are_dropped(self) -> None:
        _state, credential = parse_poll({"code": "0", "data": {"uid": "42", "access_key": "k", "username": "名字", "uname": ""}})
        self.assertEqual(credential, {"uid": "42", "access_key": "k", "uname": "名字"})

    def test_rejections(self) -> None:
        for payload in (
            {"code": 710003},
            {"code": -400},
            {"code": "abc"},
            {},
            {"code": 0, "data": {"uid": "42"}},
            {"code": 0, "data": {"access_key": "k"}},
            {"code": 0, "data": {"uid": "abc", "access_key": "k"}},
            {"code": 0},
        ):
            with self.subTest(payload=payload):
                with self.assertRaises(BiliAuthError):
                    parse_poll(payload)


class BiliAuthClientTests(unittest.IsolatedAsyncioTestCase):
    async def _client(self, replies: dict[str, object]) -> tuple[BiliAuth, list[httpx.Request]]:
        requests: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            reply = replies[request.url.path]
            if isinstance(reply, Exception):
                raise reply
            status, payload = reply  # type: ignore[misc]
            return httpx.Response(status, json=payload)

        return BiliAuth(httpx.AsyncClient(transport=httpx.MockTransport(handler)), clock=lambda: 1795575836.2), requests

    async def test_generate_and_poll_are_signed_and_sent_to_the_sdk(self) -> None:
        auth, requests = await self._client(
            {
                "/api/external/qrcode.login/generate/v3": (200, GENERATE),
                "/api/external/qrcode.login/status/v3": (200, WAITING),
            }
        )
        try:
            qr = await auth.create_qr()
            self.assertEqual(qr["ticket"], TICKET)
            self.assertIn("game.bilibili.com/sdk/scanH5/", qr["url"])
            generate = form_of(requests[0])
            self.assertEqual({key: generate[key] for key in SDK_BASE}, SDK_BASE)
            self.assertEqual(generate["timestamp"], "1795575836200")
            self.assertEqual(generate["sign"], sdk_sign(generate))
            self.assertEqual(requests[0].headers["user-agent"], SDK_HEADERS["User-Agent"])
            self.assertEqual(requests[0].headers["content-type"], "application/x-www-form-urlencoded")

            self.assertEqual(await auth.poll(TICKET), (STATE_WAITING_SCAN, {}))
            status = form_of(requests[1])
            self.assertEqual(status["ticket"], TICKET)
            self.assertEqual(status["sign"], sdk_sign(status))
            self.assertNotIn("ticket", form_of(requests[0]))
        finally:
            await auth.close()

    async def test_errors_are_reported_as_bili_auth_error(self) -> None:
        cases = {
            "generate rejected": {"/api/external/qrcode.login/generate/v3": (200, dict(GENERATE, code=1001, message="busy"))},
            "generate malformed": {"/api/external/qrcode.login/generate/v3": (200, {"code": "x"})},
            "no ticket": {"/api/external/qrcode.login/generate/v3": (200, {"code": 0, "data": {}})},
            "http error": {"/api/external/qrcode.login/generate/v3": (503, {"oops": 1})},
            "network error": {"/api/external/qrcode.login/generate/v3": httpx.ConnectError("down")},
        }
        for name, replies in cases.items():
            with self.subTest(case=name):
                auth, _requests = await self._client(replies)
                with self.assertRaises(BiliAuthError):
                    await auth.create_qr()
                await auth.close()

        auth, _requests = await self._client({"/api/external/qrcode.login/status/v3": (200, dict(WAITING, code=710009))})
        with self.assertRaises(BiliAuthError):
            await auth.poll(TICKET)
        await auth.close()

    async def test_owned_client_is_created_lazily_and_closed_once(self) -> None:
        auth = BiliAuth(base_url="https://127.0.0.1:9/")
        self.assertIsNone(auth._client)
        first = auth._get_client()
        self.assertIs(first, auth._get_client())
        await auth.close()
        self.assertIsNone(auth._client)
        await auth.close()  # closing twice is harmless


if __name__ == "__main__":
    unittest.main()
