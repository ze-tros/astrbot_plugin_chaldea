"""Unit tests for the read-only 国服 game client: login chain, decoding and summon history."""

from __future__ import annotations

import base64
import gzip
import json
import sys
import time
import unittest
import urllib.parse
import zlib
from pathlib import Path
from urllib.parse import urlsplit

import httpx

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests.framework_stub import ensure_framework_stubs

ensure_framework_stubs()

from core import fgo_cn  # noqa: E402
from core.fgo_cn import (  # noqa: E402
    ACTION_PATH,
    DEFAULT_APP_VERSION,
    LOGIN_PATH,
    MEMBER_PATH,
    SERVERS,
    FgoClient,
    FgoError,
    action_params,
    action_url,
    check_response,
    decode_response,
    draw_history_rows,
    hash_usk,
    login_params,
    member_center_params,
    server_label,
    server_of,
)
from tests.fixtures import CASTORIA_BANNER  # noqa: E402
from tests.test_account import toplogin_payload  # noqa: E402

DEVICE = "0123456789abcdef0123456789abcdef"
CREDENTIAL = {"uid": "123", "access_key": "key", "server": "android", "device_id": DEVICE, "uname": "昵称"}


def encode(root: dict) -> bytes:
    """The game's wire format: URL-encoded base64 JSON."""
    return urllib.parse.quote(base64.b64encode(json.dumps(root).encode()).decode(), safe="").encode()


def member_root():
    return {
        "response": [
            {
                "nid": "login_to_membercenter",
                "resCode": "00",
                "success": {"rguid": 111, "rgusk": "RGUSK", "rgtype": 2, "version": "21290", "dateVer": 21290, "dataVer": 21290},
                "fail": None,
                "usk": "MEMBER-USK",
            }
        ]
    }


def login_root():
    return {
        "response": [
            {
                "nid": "",
                "resCode": "00",
                "success": {"sguid": 987654321, "sgusk": "SGUSK", "nickname": "御主", "sgtype": 2, "sgtag": 0, "type": "login"},
                "fail": None,
                "usk": "LOGIN-USK",
            }
        ]
    }


def toplogin_root():
    root = toplogin_payload()
    root["response"][0]["usk"] = "TOPLOGIN-USK"
    return root


def history_root(session_id: int, *pairs: tuple[int, int], created_at: int = 1_800_000):
    rows = [
        {"userId": 987654321, "gachaId": CASTORIA_BANNER, "userGachaHistoryId": session_id, "giftType": 1, "objectId": object_id, "num": num, "createdAt": created_at}
        for object_id, num in pairs
    ]
    return {
        "response": [{"nid": "gacha_draw_history", "resCode": "00", "success": {}, "fail": None, "usk": "HISTORY-USK"}],
        "cache": {"serverTime": 1, "replaced": {"userGachaDrawHistory": rows}, "updated": {}, "deleted": {}},
    }


class FakeGame:
    """Scripted 国服 game server: records every request and answers by path."""

    def __init__(self, *, member: object = None, login: object = None, toplogin: object = None, history: object = None, down_hosts: tuple[str, ...] = ()) -> None:
        self.member = member if member is not None else member_root()
        self.login = login if login is not None else login_root()
        self.toplogin = toplogin if toplogin is not None else toplogin_root()
        self.history = history if history is not None else history_root(5, (504500, 1), (9409001, 10))
        self.down_hosts = down_hosts
        self.requests: list[dict] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        form = urllib.parse.parse_qs(request.content.decode(), keep_blank_values=True)
        self.requests.append(
            {
                "host": request.url.host,
                "path": request.url.path,
                "query": dict(request.url.params),
                "form": {key: values[0] for key, values in form.items()},
                "headers": request.headers,
            }
        )
        if request.url.host in {urlsplit(host).hostname for host in self.down_hosts}:
            raise httpx.ConnectError("connection refused", request=request)
        reply = {MEMBER_PATH: self.member, LOGIN_PATH: self.login, ACTION_PATH: None}
        if request.url.path == ACTION_PATH:
            reply[ACTION_PATH] = self.toplogin if request.url.params["_key"] == "toplogin" else self.history
        answer = reply[request.url.path]
        if isinstance(answer, int):
            return httpx.Response(answer, text="error")
        if isinstance(answer, dict) and "raw" in answer and len(answer) == 1:
            return httpx.Response(200, content=answer["raw"])
        return httpx.Response(200, content=encode(answer))

    def client(self, **kwargs) -> FgoClient:
        options: dict = {"pause": 0}
        options.update(kwargs)
        return FgoClient(httpx.AsyncClient(transport=httpx.MockTransport(self.handler)), **options)

    def actions(self) -> list[str]:
        return [entry["query"]["_key"] for entry in self.requests if entry["path"] == ACTION_PATH]


class ServerAndParamTests(unittest.TestCase):
    def test_server_helpers(self) -> None:
        self.assertEqual(server_of("安卓"), "android")
        self.assertEqual(server_of("B服"), "android")
        self.assertEqual(server_of("IOS"), "ios")
        self.assertEqual(server_of("苹果服"), "ios")
        for other in ("日服", "美服", "台服", "韩服", "国服", "", None):
            self.assertIsNone(server_of(other))
        self.assertEqual((server_label("android"), server_label("ios"), server_label("")), ("安卓B服", "苹果服", "未选择服务器"))
        self.assertEqual(SERVERS["android"].rkchannel, "24")
        self.assertEqual(SERVERS["ios"].rkchannel, "996")

    def test_session_key_hash(self) -> None:
        self.assertEqual(len(hash_usk("abc")), 32)
        self.assertEqual(hash_usk(""), fgo_cn.hashlib.md5(fgo_cn.SESSION_PREFIX.encode()).hexdigest())
        self.assertEqual(hash_usk(None), hash_usk(""))

    def test_member_center_params(self) -> None:
        params = member_center_params(CREDENTIAL, SERVERS["android"], device_id=DEVICE, app_ver="2.129.0", clock=lambda: 1_700_000_000.9)
        self.assertEqual(params["rkuid"], "123")
        self.assertEqual(params["access_token"], "key")
        self.assertEqual(params["type"], "token")
        self.assertEqual(params["bundleid"], fgo_cn.BUNDLE_ID)
        self.assertEqual((params["rkchannel"], params["uPlat"], params["cPlat"]), ("24", "3", "3"))
        self.assertEqual((params["dateVer"], params["dataVer"]), ("0", "0"))
        self.assertEqual(params["lastAccessTime"], "1700000000")
        self.assertEqual(params["developmentAuthCode"], fgo_cn.DEVELOPMENT_AUTH_CODE)
        self.assertEqual(params["appVer"], "2.129.0")
        self.assertEqual(len(params["idempotencyKey"]), 36)
        ios = member_center_params(dict(CREDENTIAL, uname="x" * 100), SERVERS["ios"], device_id=DEVICE, app_ver="2.129.0")
        self.assertEqual((ios["rkchannel"], ios["uPlat"]), ("996", "2"))
        self.assertEqual(len(ios["username"]), 64)
        for broken in ({"access_key": "key"}, {"uid": "123"}, {"uid": "abc", "access_key": "key"}, {}):
            with self.subTest(credential=broken), self.assertRaises(FgoError):
                member_center_params(broken, SERVERS["android"], device_id=DEVICE, app_ver="2.129.0")

    def test_login_and_action_params(self) -> None:
        params = login_params({"rguid": 111, "rgusk": "RGUSK123456", "dateVer": 21290, "dataVer": 21290}, SERVERS["android"], device_id=DEVICE, app_ver="2.129.0", clock=lambda: 5)
        self.assertEqual((params["rguid"], params["rgusk"], params["nickname"]), ("111", "RGUSK123456", "RGUSK12345"))
        self.assertEqual((params["dateVer"], params["dataVer"], params["type"], params["t"], params["s"]), ("21290", "21290", "login", "20399", "1"))
        with self.assertRaises(FgoError):
            login_params({"rguid": 1}, SERVERS["android"], device_id=DEVICE, app_ver="2.129.0")

        session = fgo_cn.Session("ios", "https://h", DEVICE, "2.129.0", user_id="42", usk="USK", date_ver="1", data_ver="2", started_at=100.0)
        body = action_params(session, SERVERS["ios"], "gachadrawhistory", {"gachaId": "5001"}, clock=lambda: 7)
        self.assertEqual((body["ac"], body["key"], body["gachaId"], body["userId"], body["usk"]), ("action", "gachadrawhistory", "5001", "42", "USK"))
        self.assertEqual((body["rkchannel"], body["uPlat"]), ("996", "2"))
        self.assertEqual((body["dateVer"], body["dataVer"], body["lastAccessTime"]), ("1", "2", "7"))
        self.assertEqual(body["umk"], "")
        self.assertEqual(body["userAgent"], "1")

        url = action_url(session, "toplogin", elapsed=3.5)
        self.assertTrue(url.startswith("https://h/rongame_beta/rgfate/60_1001/ac.php?_userId=42&_key=toplogin&_clientLocalTime="), url)
        self.assertTrue(url.endswith("3.50000"), url)
        # without an explicit elapsed time it is measured from the session start
        session.started_at = time.monotonic() - 2.0
        self.assertTrue(action_url(session, "home").startswith("https://h/rongame_beta/rgfate/60_1001/ac.php?_userId=42&_key=home&_clientLocalTime=2.00"))
        session.started_at = time.monotonic() + 60.0  # clock skew never yields a negative value
        self.assertIn("_clientLocalTime=0.00000", action_url(session, "home"))


class DecodeAndCheckTests(unittest.TestCase):
    def test_plain_and_wrapped_json(self) -> None:
        self.assertEqual(decode_response(b'{"a": 1}'), {"a": 1})
        self.assertEqual(decode_response(b'\xef\xbb\xbf{"a": 1}'), {"a": 1})
        self.assertEqual(decode_response(encode({"a": 1})), {"a": 1})
        self.assertEqual(decode_response(base64.b64encode(b'{"a": 1}')), {"a": 1})
        self.assertEqual(decode_response(b"  \n" + base64.b64encode(b'{"a": 1}') + b"\n"), {"a": 1})
        self.assertEqual(decode_response(base64.urlsafe_b64encode(json.dumps({"s": "a?b/c+d"}).encode())), {"s": "a?b/c+d"})

    def test_compressed_layers(self) -> None:
        self.assertEqual(decode_response(gzip.compress(b'{"a": 1}')), {"a": 1})
        self.assertEqual(decode_response(zlib.compress(b'{"a": 1}')), {"a": 1})
        self.assertEqual(decode_response(gzip.compress(encode({"a": 1}))), {"a": 1})

    def test_garbage_is_rejected(self) -> None:
        for raw in (b"", b"not a response", b"%%%not json%%%", b"[1, 2]", b'{"broken":', b"\x1f\x8b\x00\x00", b"abcd"):
            with self.subTest(raw=raw), self.assertRaises(FgoError):
                decode_response(raw)

    def test_check_response(self) -> None:
        ok = {"response": [{"nid": "login", "resCode": "00", "success": {"a": 1}, "fail": None}]}
        self.assertEqual(check_response(ok, "login", "login"), ok["response"][0])
        other_first = {"response": [{"nid": "x", "resCode": "00"}, {"nid": "gacha_draw_history", "resCode": "0", "success": {}}]}
        self.assertEqual(check_response(other_first, "gachadrawhistory", "gacha_draw_history"), other_first["response"][1])

        with self.assertRaises(FgoError) as caught:
            check_response({"response": [{"nid": "login", "resCode": "88", "fail": {"title": "登录失败", "detail": "invalid usk"}}]}, "login", "login")
        self.assertEqual((caught.exception.code, caught.exception.stage, caught.exception.transient), ("88", "login", False))
        self.assertIn("游戏服务器拒绝了请求（login，代码 88：登录失败 invalid usk）", str(caught.exception))

        with self.assertRaises(FgoError) as caught:
            check_response({"response": [{"nid": "login", "resCode": "00", "fail": {"message": "maintenance"}}]}, "login")
        self.assertIn("maintenance", str(caught.exception))
        for broken in ({}, {"response": []}, {"response": "x"}, {"response": [1]}):
            with self.subTest(root=broken), self.assertRaises(FgoError):
                check_response(broken, "login")


class LoginChainTests(unittest.IsolatedAsyncioTestCase):
    async def test_android_login_chain_and_session_key_rolling(self) -> None:
        game = FakeGame()
        client = game.client()
        try:
            session, root = await client.login(CREDENTIAL, "android")
        finally:
            await client.close()
        self.assertEqual(root["cache"]["serverTime"], toplogin_payload()["cache"]["serverTime"])
        self.assertEqual([entry["path"] for entry in game.requests], [MEMBER_PATH, LOGIN_PATH, ACTION_PATH])
        self.assertEqual((session.server, session.host, session.user_id, session.nickname), ("android", SERVERS["android"].hosts[0], "987654321", "御主"))
        self.assertEqual((session.date_ver, session.data_ver, session.app_ver), ("21290", "21290", DEFAULT_APP_VERSION))

        member, login, toplogin = game.requests
        self.assertEqual(member["form"]["access_token"], "key")
        self.assertEqual(login["form"]["rgusk"], "RGUSK")
        # the action carries the session key derived from login.php's sgusk, then rolls forward with each reply
        self.assertEqual(toplogin["form"]["usk"], hash_usk("SGUSK"))
        self.assertEqual(toplogin["form"]["nickname"], "御主")
        self.assertEqual(toplogin["form"]["sgtype"], "2")
        self.assertEqual(toplogin["query"]["_userId"], "987654321")
        self.assertIn("_clientLocalTime", toplogin["query"])
        self.assertNotIn("access_token", toplogin["form"])
        self.assertEqual(session.usk, hash_usk("TOPLOGIN-USK"))
        # credentials never leave the first request of the chain
        self.assertNotIn("access_token", login["form"])
        self.assertNotIn("access_token", toplogin["form"])
        self.assertEqual(toplogin["headers"]["content-type"], "application/x-www-form-urlencoded")
        self.assertEqual(toplogin["headers"]["user-agent"], fgo_cn.GAME_HEADERS["User-Agent"])

    async def test_ios_server_uses_its_own_host_and_channel(self) -> None:
        game = FakeGame()
        client = game.client()
        try:
            session, _root = await client.login(dict(CREDENTIAL, server="ios"), "ios")
        finally:
            await client.close()
        self.assertEqual(session.host, SERVERS["ios"].hosts[0])
        for entry in game.requests:
            self.assertEqual(entry["host"], urlsplit(SERVERS["ios"].hosts[0]).hostname)
        self.assertEqual(game.requests[0]["form"]["rkchannel"], "996")
        self.assertEqual(game.requests[-1]["form"]["uPlat"], "2")

    async def test_second_host_is_tried_when_the_first_one_is_unreachable(self) -> None:
        game = FakeGame(down_hosts=(SERVERS["android"].hosts[0],))
        client = game.client()
        try:
            session, _root = await client.login(CREDENTIAL, "android")
        finally:
            await client.close()
        self.assertEqual(session.host, SERVERS["android"].hosts[1])
        self.assertEqual([entry["path"] for entry in game.requests], [MEMBER_PATH, MEMBER_PATH, LOGIN_PATH, ACTION_PATH])

    async def test_rejections_are_final_and_explained(self) -> None:
        rejected = {"response": [{"nid": "login_to_membercenter", "resCode": "88", "success": None, "fail": {"title": "登录失败", "detail": "invalid token"}}]}
        for name, game in {
            "member center": FakeGame(member=rejected),
            "login.php": FakeGame(login={"response": [{"resCode": "99", "fail": {"detail": "server busy"}}]}),
            "toplogin": FakeGame(toplogin={"response": [{"nid": "login", "resCode": "01", "fail": None}]}),
            "http 500": FakeGame(member=500),
            "garbage": FakeGame(member={"raw": b"not a response"}),
        }.items():
            with self.subTest(stage=name):
                client = game.client()
                with self.assertRaises(FgoError) as caught:
                    await client.login(CREDENTIAL, "android")
                await client.close()
                self.assertFalse(caught.exception.transient)
                self.assertTrue(str(caught.exception).startswith("游戏服务器"), str(caught.exception))
        # a rejection is not retried on the next host
        game = FakeGame(member=rejected)
        client = game.client()
        with self.assertRaises(FgoError):
            await client.login(CREDENTIAL, "android")
        await client.close()
        self.assertEqual(len(game.requests), 1)

    async def test_bad_input_stops_before_any_request(self) -> None:
        game = FakeGame()
        client = game.client()
        try:
            for credential, server in ((CREDENTIAL, "jp"), (dict(CREDENTIAL, device_id=""), "android"), (dict(CREDENTIAL, device_id="short"), "android"), ({"access_key": "k"}, "android")):
                with self.subTest(credential=credential, server=server), self.assertRaises(FgoError):
                    await client.login(credential, server)
            self.assertEqual(game.requests, [])
        finally:
            await client.close()

    async def test_login_reply_without_session_is_rejected(self) -> None:
        for success in ({}, {"sguid": "1"}, {"sgusk": "x"}, {"sguid": "abc", "sgusk": "x"}):
            with self.subTest(success=success):
                client = FakeGame(login={"response": [{"resCode": "00", "success": success}]}).client()
                with self.assertRaises(FgoError) as caught:
                    await client.login(CREDENTIAL, "android")
                await client.close()
                self.assertEqual(caught.exception.stage, "login")

    async def test_draw_history_rows_and_key_rolling(self) -> None:
        game = FakeGame()
        client = game.client()
        try:
            session, _root = await client.login(CREDENTIAL, "android")
            self.assertEqual(session.usk, hash_usk("TOPLOGIN-USK"))
            rows = await client.draw_history(session, CASTORIA_BANNER)
        finally:
            await client.close()
        request = game.requests[-1]
        self.assertEqual((request["query"]["_key"], request["form"]["key"], request["form"]["gachaId"]), ("gachadrawhistory", "gachadrawhistory", str(CASTORIA_BANNER)))
        self.assertEqual(request["form"]["usk"], hash_usk("TOPLOGIN-USK"))
        self.assertEqual(session.usk, hash_usk("HISTORY-USK"))
        self.assertEqual([(row["objectId"], row["num"]) for row in rows], [(504500, 1), (9409001, 10)])
        self.assertEqual(game.actions(), ["toplogin", "gachadrawhistory"])

    async def test_draw_history_rows_helper_accepts_every_layout(self) -> None:
        rows = [{"gachaId": 1, "createdAt": 20}, {"gachaId": 1, "createdAt": 10}, "junk"]
        self.assertEqual(draw_history_rows({"cache": {"replaced": {"userGachaDrawHistory": rows}}})[0]["createdAt"], 10)
        self.assertEqual(draw_history_rows({"cache": {"updated": {"userGachaDrawHistory": rows[:1]}}}), rows[:1])
        self.assertEqual(draw_history_rows({"replaced": {"userGachaDrawHistory": rows[:2]}}), [rows[1], rows[0]])
        self.assertEqual(draw_history_rows({"cache": {"replaced": {"userGacha": rows}}}), [])
        self.assertEqual(draw_history_rows({}), [])
        self.assertEqual(draw_history_rows({"cache": None}), [])


class AppVersionTests(unittest.IsolatedAsyncioTestCase):
    async def test_version_is_parsed_from_the_launcher_config_and_cached(self) -> None:
        config = 'var $mngConfig = {"android_link": "https://pkg.biligame.com/games/my-gwzd_2.130.0_1_20261201.apk"}'
        calls: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request.url.host)
            if len(calls) == 1:
                return httpx.Response(200, text=config)
            if len(calls) == 2:
                return httpx.Response(503)
            return httpx.Response(200, text="no version here")

        now = [1_000.0]
        client = FgoClient(httpx.AsyncClient(transport=httpx.MockTransport(handler)), clock=lambda: now[0])
        try:
            self.assertEqual(await client.refresh_app_version(), "2.130.0")
            self.assertEqual(await client.refresh_app_version(), "2.130.0", "not fetched again within the TTL")
            self.assertEqual(calls, ["static.biligame.com"])
            now[0] += fgo_cn.VERSION_TTL
            self.assertEqual(await client.refresh_app_version(), "2.130.0", "a failed download keeps the current version")
            now[0] += fgo_cn.VERSION_TTL
            self.assertEqual(await client.refresh_app_version(), "2.130.0", "an unparsable config keeps the current version")
            self.assertEqual(len(calls), 3)
        finally:
            await client.close()
        self.assertEqual(FgoClient.parse_app_version("FateGO_2.1.2_x"), "2.1.2")
        self.assertIsNone(FgoClient.parse_app_version("nothing"))


class PauseTests(unittest.IsolatedAsyncioTestCase):
    async def test_login_paces_its_requests(self) -> None:
        sleeps: list[float] = []

        async def sleep(seconds: float) -> None:
            sleeps.append(seconds)

        client = FakeGame().client(pause=1.5, sleep=sleep)
        try:
            await client.login(CREDENTIAL, "android")
        finally:
            await client.close()
        self.assertEqual(sleeps, [1.5, 1.5])
        negative = FgoClient(pause=-3, sleep=sleep)
        self.assertEqual(negative._pause, 0.0)
        await negative.close()


if __name__ == "__main__":
    unittest.main()
