"""Unit tests for account sync: history planning, the login → snapshot → 召唤履历 flow and its summary."""

from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests.framework_stub import ensure_framework_stubs

ensure_framework_stubs()

import core.sync as sync_module  # noqa: E402
from core.fgo_cn import FgoError  # noqa: E402
from core.gacha_store import GachaStore  # noqa: E402
from core.gamedata import GameData, merge_extra_banners, parse_extra_banners  # noqa: E402
from core.sync import (  # noqa: E402
    history_payload,
    is_fresh_account,
    plan_history,
    sync_account,
    sync_summary_text,
)
from tests.fixtures import CASTORIA_BANNER, FRIEND_BANNER, GSSR_BANNER, HAKUNO_BANNER, make_snapshot  # noqa: E402
from tests.test_account import toplogin_payload  # noqa: E402
from tests.test_gacha_extra import OLD_BAG, OLD_BANNER  # noqa: E402

CREDENTIAL = {"uid": "1", "access_key": "key", "server": "android", "device_id": "f" * 32}
UNKNOWN_BANNER = 999999


def rows(gacha_id: int, *pairs: tuple[int, int], created_at: int = 1_800_000) -> list[dict]:
    return [
        {"userId": 1, "gachaId": gacha_id, "userGachaHistoryId": 5, "giftType": 1, "objectId": object_id, "num": num, "createdAt": created_at}
        for object_id, num in pairs
    ]


def root_with_counts() -> dict:
    """toplogin whose ``userGacha`` table lists one friend-point, one unknown and three card banners."""
    root = toplogin_payload()
    root["cache"]["replaced"]["userGacha"] = [
        {"userId": 1, "gachaId": entry["gacha_id"], "num": entry["num"], "createdAt": entry["created_at"]} for entry in counts()
    ]
    return root


def counts() -> list[dict]:
    return [
        {"gacha_id": CASTORIA_BANNER, "num": 330, "created_at": 1_500_000},
        {"gacha_id": HAKUNO_BANNER, "num": 10, "created_at": 1_550_000},
        {"gacha_id": FRIEND_BANNER, "num": 40, "created_at": 1_560_000},
        {"gacha_id": UNKNOWN_BANNER, "num": 5, "created_at": 1_570_000},
        {"gacha_id": GSSR_BANNER, "num": 11, "created_at": 1_600_000},
    ]


HISTORY = {
    CASTORIA_BANNER: rows(CASTORIA_BANNER, (504500, 1), (9409001, 10)),
    HAKUNO_BANNER: rows(HAKUNO_BANNER, (2300700, 1), created_at=1_810_000),
    GSSR_BANNER: rows(GSSR_BANNER, (100100, 1)),
}


class FakeGameClient:
    """What :func:`sync_account` needs from an FgoClient, without any network."""

    def __init__(self, root: dict, history: dict, *, login_error: Exception | None = None, history_errors: dict | None = None) -> None:
        self.root = root
        self.history = history
        self.login_error = login_error
        self.history_errors = history_errors or {}
        self.logins: list[tuple[str, str, str]] = []
        self.fetched: list[int] = []

    async def login(self, credential: dict, server: str):
        if self.login_error is not None:
            raise self.login_error
        self.logins.append((credential["access_key"], server, credential["device_id"]))
        return object(), self.root

    async def draw_history(self, session, gacha_id: int) -> list[dict]:
        self.fetched.append(gacha_id)
        error = self.history_errors.get(gacha_id)
        if error is not None:
            raise error
        return self.history.get(gacha_id, [])


class SyncCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = GachaStore(root=Path(self.tmp.name))
        self.data = GameData(make_snapshot())
        self.snapshots: list[dict] = []
        self.progress: list[tuple[int, int]] = []

    def tearDown(self) -> None:
        self.tmp.cleanup()

    async def put_snapshot(self, snapshot: dict) -> None:
        self.snapshots.append(snapshot)

    async def progress_hook(self, done: int, total: int) -> None:
        self.progress.append((done, total))


class PlanTests(unittest.TestCase):
    def setUp(self) -> None:
        self.data = GameData(make_snapshot())

    def test_only_known_card_banners_with_a_changed_counter(self) -> None:
        plan = plan_history(counts(), None, self.data)
        self.assertEqual(plan.fetch, [(GSSR_BANNER, 11), (HAKUNO_BANNER, 10), (CASTORIA_BANNER, 330)], "newest banner first")
        self.assertEqual((plan.deferred, plan.skipped), (0, 2), "friend-point and unknown banners are skipped")

        self.assertEqual(plan_history(counts(), {"5001": 330}, self.data).fetch, [(GSSR_BANNER, 11), (HAKUNO_BANNER, 10)])
        self.assertEqual(plan_history(counts(), {str(CASTORIA_BANNER): 331, "5002": "10", str(GSSR_BANNER): 11}, self.data).fetch, [(CASTORIA_BANNER, 330)])
        self.assertEqual(plan_history(counts(), {5001: 330, 5002: 10, 5900: 11}, self.data).fetch, [])

    def test_empty_and_malformed_counts(self) -> None:
        self.assertEqual(plan_history(None, {}, self.data).fetch, [])
        self.assertEqual(plan_history([], None, self.data).fetch, [])
        plan = plan_history([{"gacha_id": 0, "num": 3}, {"gacha_id": "x", "num": 1}, {"gacha_id": CASTORIA_BANNER, "num": "bad"}, "junk"], None, self.data)
        self.assertEqual(plan.fetch, [(CASTORIA_BANNER, 0)])
        self.assertEqual(plan_history([{"gacha_id": "5001", "num": 7}], {"5001": "7"}, self.data).fetch, [])

    def test_cap_leaves_the_rest_for_the_next_sync(self) -> None:
        original = sync_module.MAX_HISTORY_BANNERS
        sync_module.MAX_HISTORY_BANNERS = 2
        try:
            plan = plan_history(counts(), None, self.data)
        finally:
            sync_module.MAX_HISTORY_BANNERS = original
        self.assertEqual(plan.fetch, [(GSSR_BANNER, 11), (HAKUNO_BANNER, 10)])
        self.assertEqual((plan.deferred, plan.skipped), (1, 2))

    def test_supplement_banners_are_never_fetched(self) -> None:
        # the early-CN banners closed long before the game's history begins: no request, and
        # not a "skipped" one either, now that the data knows them
        data = GameData(merge_extra_banners(make_snapshot(), parse_extra_banners([OLD_BANNER, OLD_BAG])))
        old = [{"gacha_id": OLD_BANNER["id"], "num": 20, "created_at": 1_580_000}, {"gacha_id": OLD_BAG["id"], "num": 11, "created_at": 1_590_000}]
        plan = plan_history(counts() + old, None, data)
        self.assertEqual(plan.fetch, [(GSSR_BANNER, 11), (HAKUNO_BANNER, 10), (CASTORIA_BANNER, 330)])
        self.assertEqual((plan.deferred, plan.skipped), (0, 2))

    def test_history_payload_and_fresh_account(self) -> None:
        self.assertEqual(history_payload([{"a": 1}]), {"cache": {"replaced": {"userGachaDrawHistory": [{"a": 1}]}}})
        now = 1_000_000
        self.assertFalse(is_fresh_account({"master": {"created_at": 1, "lv": 130}}, now))
        self.assertFalse(is_fresh_account({"master": {"created_at": 1, "lv": 1}}, now))
        self.assertFalse(is_fresh_account({"master": {"created_at": now - 60, "lv": 5}}, now))
        self.assertFalse(is_fresh_account({"master": {"created_at": 0, "lv": 1}}, now))
        self.assertTrue(is_fresh_account({"master": {"created_at": now - 60, "lv": 1}}, now))
        self.assertTrue(is_fresh_account({"master": {"created_at": now + 30, "lv": 0}}, now), "server clock slightly ahead")


class SyncAccountTests(SyncCase):
    async def test_login_snapshot_and_history_end_up_in_the_stores(self) -> None:
        client = FakeGameClient(root_with_counts(), HISTORY)
        result = await sync_account(
            client,
            CREDENTIAL,
            self.data,
            put_snapshot=self.put_snapshot,
            gacha_store=self.store,
            owner="u1",
            account_key="cn:a1",
            on_progress=self.progress_hook,
        )

        self.assertTrue(result.logged_in)
        self.assertEqual((result.error, result.stage), ("", ""))
        self.assertEqual((result.server, result.master_name, result.master_lv, result.friend_code), ("android", "迦勒底御主", 130, "123456789012"))
        self.assertEqual((result.servants, result.equips, result.stone, result.tickets), (3, 1, 1234, 77))
        self.assertEqual((result.banners_total, result.history_banners, result.skipped, result.deferred, result.failed), (5, 3, 2, 0, 0))
        # 11 + 10 + 1 cards in the history against the game's own counters 330 + 10 + 11
        self.assertEqual((result.history_pulls, result.counted_pulls), (13, 351))
        self.assertEqual((result.records_added, result.records_total), (13, 13))
        self.assertFalse(result.new_account)

        # the login used the stored credential as-is
        self.assertEqual(client.logins, [("key", "android", "f" * 32)])
        self.assertEqual(client.fetched, [GSSR_BANNER, HAKUNO_BANNER, CASTORIA_BANNER])

        self.assertEqual(len(self.snapshots), 1)
        self.assertEqual((self.snapshots[0]["master"]["lv"], self.snapshots[0]["captured_at"] > 0), (130, True))
        stored = await self.store.get("u1", "cn:a1")
        self.assertEqual(len(stored["records"]), 13)
        self.assertEqual(
            sorted((record["banner_id"], record["svt_id"], record["n"]) for record in stored["records"])[:3],
            [(CASTORIA_BANNER, 504500, 0), (CASTORIA_BANNER, 9409001, 1), (CASTORIA_BANNER, 9409001, 2)],
        )
        self.assertTrue(all(record["source"] == "server:history" and record["time_exact"] for record in stored["records"]))
        self.assertEqual(stored["sync"]["banners"], {str(CASTORIA_BANNER): 330, str(HAKUNO_BANNER): 10, str(GSSR_BANNER): 11})

        text = sync_summary_text(result, account_name="主号")
        self.assertIn("主号 · 迦勒底御主（Lv.130）· 安卓B服", text)
        self.assertIn("从者 3 位 · 礼装 1 张 · 圣晶石 1234 · 呼符 77", text)
        self.assertIn("召唤履历：已同步 3 个卡池，新增 13 条记录（当前共 13 条）", text)
        self.assertIn("履历共 13 抽，游戏计数为 351 抽；差额可能是游戏已不再保留的早期记录。", text)
        self.assertIn("另有 2 个友情点 / 未知卡池不拉取履历。", text)
        self.assertNotIn("登录失败", text)
        self.assertNotIn("同步中断", text)
        self.assertNotIn("还有", text)

    async def test_result_carries_whole_history_numbers_and_table_sizes(self) -> None:
        from tests.test_collection import history_payload

        client = FakeGameClient(history_payload(), HISTORY)
        result = await sync_account(client, CREDENTIAL, self.data, put_snapshot=self.put_snapshot, gacha_store=self.store, owner="u1", account_key="cn:a1")
        self.assertEqual((result.total_pulls, result.total_banners, result.five_owned, result.five_total), (356, 4, 2, 5))
        self.assertEqual((result.tables["userGame"], result.tables["userSvtCollection"], result.tables["userGacha"]), (1, 7, 5))
        self.assertNotIn("userGachaDrawHistory", result.tables)
        text = sync_summary_text(result, account_name="主号")
        self.assertIn("历年召唤 356 抽（4 个卡池，不含友情点） · 五星从者持有 2 张 / 累计获得 5 张", text)
        self.assertTrue(text.splitlines()[2].startswith("历年召唤 "), "right after the account line")

    async def test_history_line_without_a_collection_table(self) -> None:
        result = await sync_account(
            FakeGameClient(toplogin_payload(), HISTORY),
            CREDENTIAL,
            self.data,
            put_snapshot=self.put_snapshot,
            gacha_store=self.store,
            owner="u1",
            account_key="cn:a1",
        )
        self.assertEqual((result.total_pulls, result.total_banners, result.five_owned, result.five_total), (340, 2, 0, None))
        self.assertIn("历年召唤 340 抽（2 个卡池，不含友情点）", sync_summary_text(result))
        self.assertNotIn("累计获得", sync_summary_text(result))
        # a login that failed never got as far as the account data: no line at all
        error = FgoError("游戏服务器拒绝了请求（login，代码 88）", code="88", stage="login")
        failed = await sync_account(
            FakeGameClient(toplogin_payload(), HISTORY, login_error=error),
            CREDENTIAL,
            self.data,
            put_snapshot=self.put_snapshot,
            gacha_store=self.store,
            owner="u1",
            account_key="cn:a1",
        )
        self.assertEqual((failed.total_banners, failed.tables), (0, {}))
        self.assertNotIn("历年召唤", sync_summary_text(failed))

    async def test_second_sync_fetches_only_what_changed(self) -> None:
        client = FakeGameClient(toplogin_payload(), HISTORY)
        kwargs = dict(put_snapshot=self.put_snapshot, gacha_store=self.store, owner="u1", account_key="cn:a1")
        await sync_account(client, CREDENTIAL, self.data, **kwargs)
        client.root = toplogin_payload()
        for entry in client.root["cache"]["replaced"]["userGacha"]:
            if entry["gachaId"] == CASTORIA_BANNER:
                entry["num"] = 331
        client.history[HAKUNO_BANNER] = rows(HAKUNO_BANNER, (2300700, 1), created_at=1_810_000)
        self.assertEqual(client.fetched, [HAKUNO_BANNER, CASTORIA_BANNER])
        result = await sync_account(client, CREDENTIAL, self.data, **kwargs)
        self.assertEqual(client.fetched[2:], [CASTORIA_BANNER])
        self.assertEqual((result.history_banners, result.records_added, result.records_total, result.deferred), (1, 0, 12, 0))
        self.assertEqual(len(self.snapshots), 2)
        self.assertEqual((await self.store.get("u1", "cn:a1"))["sync"]["banners"][str(CASTORIA_BANNER)], 331)

        # nothing changed at all
        result = await sync_account(client, CREDENTIAL, self.data, **kwargs)
        self.assertEqual((result.history_banners, client.fetched[3:], result.error), (0, [], ""))
        self.assertIn("召唤履历：没有需要更新的卡池。", sync_summary_text(result))

    async def test_records_stored_before_positions_were_kept_are_refetched_once(self) -> None:
        client = FakeGameClient(root_with_counts(), HISTORY)
        kwargs = dict(put_snapshot=self.put_snapshot, gacha_store=self.store, owner="u1", account_key="cn:a1")
        first = await sync_account(client, CREDENTIAL, self.data, **kwargs)
        self.assertEqual((first.reordered, (await self.store.get("u1", "cn:a1"))["sync"]["order"]), (0, sync_module.SYNC_ORDER_VERSION))

        # rewind the store to the layout written before card positions were kept
        path = self.store._path("u1", "cn:a1")
        legacy = json.loads(path.read_text(encoding="utf-8"))
        for record in legacy["records"]:
            record["n"] = 0
        legacy["sync"].pop("order")
        path.write_text(json.dumps(legacy, ensure_ascii=False), encoding="utf-8")

        client.fetched.clear()
        result = await sync_account(client, CREDENTIAL, self.data, **kwargs)
        self.assertEqual(sorted(client.fetched), sorted([GSSR_BANNER, HAKUNO_BANNER, CASTORIA_BANNER]), "banners that hold records are fetched again")
        self.assertEqual((result.reordered, result.records_added, result.records_total), (3, 0, 13))
        self.assertIn("已按召唤履历返回的行序补齐各次召唤内的出卡顺序。", sync_summary_text(result))
        stored = await self.store.get("u1", "cn:a1")
        self.assertEqual(stored["sync"]["order"], sync_module.SYNC_ORDER_VERSION)
        self.assertEqual(stored["sync"]["banners"][str(CASTORIA_BANNER)], 330, "the game counters are kept")
        castoria = [record["n"] for record in stored["records"] if record["banner_id"] == CASTORIA_BANNER]
        self.assertEqual(castoria, list(range(11)), "the ★5 came out first, then ten more cards")

        client.fetched.clear()
        result = await sync_account(client, CREDENTIAL, self.data, **kwargs)
        self.assertEqual((client.fetched, result.reordered), ([], 0), "done once; later syncs fetch only what changed")
        self.assertNotIn("出卡顺序", sync_summary_text(result))

    async def test_login_failures(self) -> None:
        error = FgoError("游戏服务器拒绝了请求（logintomembercenter，代码 88）", code="88", stage="logintomembercenter")
        result = await sync_account(
            FakeGameClient(root_with_counts(), HISTORY, login_error=error),
            CREDENTIAL,
            self.data,
            put_snapshot=self.put_snapshot,
            gacha_store=self.store,
            owner="u1",
            account_key="cn:a1",
        )
        self.assertEqual((result.logged_in, result.error, result.stage), (False, str(error), "logintomembercenter"))
        self.assertEqual(self.snapshots, [])
        self.assertEqual((await self.store.get("u1", "cn:a1"))["records"], [])
        self.assertEqual(sync_summary_text(result), f"登录失败：{error}")
        self.assertFalse(self.progress)

        result = await sync_account(
            FakeGameClient({"response": [{"nid": "login", "resCode": "00"}]}, HISTORY),
            CREDENTIAL,
            self.data,
            put_snapshot=self.put_snapshot,
            gacha_store=self.store,
            owner="u1",
            account_key="cn:a1",
        )
        self.assertFalse(result.logged_in)
        self.assertEqual(result.stage, "toplogin")
        self.assertIn("toplogin 缺少 userGame", result.error)

    async def test_transient_history_failures_are_retried_next_time(self) -> None:
        client = FakeGameClient(
            root_with_counts(),
            HISTORY,
            history_errors={HAKUNO_BANNER: FgoError("连接游戏服务器失败（ConnectError）", transient=True)},
        )
        result = await sync_account(client, CREDENTIAL, self.data, put_snapshot=self.put_snapshot, gacha_store=self.store, owner="u1", account_key="cn:a1")
        self.assertTrue(result.logged_in)
        self.assertEqual((result.history_banners, result.failed, result.error), (2, 1, ""))
        text = sync_summary_text(result)
        self.assertIn("1 个卡池的履历暂时拉取失败，稍后发送 `fgo同步` 重试。", text)
        self.assertNotIn("同步中断", text)
        synced = (await self.store.get("u1", "cn:a1"))["sync"]["banners"]
        self.assertEqual(sorted(synced), sorted([str(CASTORIA_BANNER), str(GSSR_BANNER)]))

        client.history_errors = {}
        result = await sync_account(client, CREDENTIAL, self.data, put_snapshot=self.put_snapshot, gacha_store=self.store, owner="u1", account_key="cn:a1")
        self.assertEqual(client.fetched[3:], [HAKUNO_BANNER], "only the banner that failed is tried again")
        self.assertEqual((result.failed, result.history_banners), (0, 1))

    async def test_rejected_session_stops_the_run_and_keeps_progress(self) -> None:
        error = FgoError("游戏服务器拒绝了请求（gachadrawhistory，代码 88）", code="88")
        client = FakeGameClient(
            root_with_counts(),
            HISTORY,
            history_errors={GSSR_BANNER: error},
        )
        result = await sync_account(client, CREDENTIAL, self.data, put_snapshot=self.put_snapshot, gacha_store=self.store, owner="u1", account_key="cn:a1")
        self.assertTrue(result.logged_in, "the snapshot was stored before the history fetch started")
        self.assertEqual(len(self.snapshots), 1)
        self.assertEqual(client.fetched, [GSSR_BANNER], "nothing else is requested after the game ends the session")
        self.assertEqual((result.error, result.stage, result.history_banners), (str(error), error.stage, 0))
        self.assertEqual((await self.store.get("u1", "cn:a1"))["sync"]["banners"], {})
        self.assertEqual(sync_summary_text(result).splitlines()[-1], f"同步中断：{error}")

    async def test_too_many_connection_failures_pause_the_run(self) -> None:
        banners = [CASTORIA_BANNER, HAKUNO_BANNER, 5003, 5004, 5005]  # every known limited banner in the fixture
        root = toplogin_payload()
        root["cache"]["replaced"]["userGacha"] = [
            {"userId": 1, "gachaId": gacha_id, "num": 1, "createdAt": 1_500_000 + index} for index, gacha_id in enumerate(banners)
        ]
        unreachable = FgoError("连接游戏服务器失败（ConnectError）", transient=True)
        client = FakeGameClient(root, {}, history_errors={gacha_id: unreachable for gacha_id in banners})

        # every request fails: the run stops after the configured number of consecutive failures
        result = await sync_account(client, CREDENTIAL, self.data, put_snapshot=self.put_snapshot, gacha_store=self.store, owner="u1", account_key="cn:a1")
        self.assertEqual(client.fetched, [5005, 5004, 5003, HAKUNO_BANNER, CASTORIA_BANNER])
        self.assertEqual((result.failed, result.error, result.stage), (5, "连续多次拉取召唤履历失败，已暂停同步", "gachadrawhistory"))
        self.assertEqual(len(self.snapshots), 1, "the snapshot is kept")
        self.assertEqual((await self.store.get("u1", "cn:a1"))["sync"]["banners"], {}, "failed banners are not marked as fetched")

        original = sync_module.MAX_CONSECUTIVE_FAILURES
        sync_module.MAX_CONSECUTIVE_FAILURES = 2
        try:
            client.fetched.clear()
            result = await sync_account(client, CREDENTIAL, self.data, put_snapshot=self.put_snapshot, gacha_store=self.store, owner="u1", account_key="cn:a1")
        finally:
            sync_module.MAX_CONSECUTIVE_FAILURES = original
        self.assertEqual((client.fetched, result.failed), ([5005, 5004], 2), "the oldest banners are left for the next sync")

    async def test_progress_is_reported_for_long_runs(self) -> None:
        banners = [CASTORIA_BANNER, HAKUNO_BANNER, 5003, 5004, 5005]
        root = toplogin_payload()
        root["cache"]["replaced"]["userGacha"] = [
            {"userId": 1, "gachaId": gacha_id, "num": 1, "createdAt": 1_500_000 + index} for index, gacha_id in enumerate(banners)
        ]
        # one distinct pull per banner (same item, different summon times)
        client = FakeGameClient(root, {gacha_id: rows(gacha_id, (9409001, 1), created_at=1_800_000 + index) for index, gacha_id in enumerate(banners)})
        original = sync_module.PROGRESS_EVERY
        sync_module.PROGRESS_EVERY = 2
        try:
            result = await sync_account(client, CREDENTIAL, self.data, put_snapshot=self.put_snapshot, gacha_store=self.store, owner="u1", account_key="cn:a1", on_progress=self.progress_hook)
        finally:
            sync_module.PROGRESS_EVERY = original
        self.assertEqual(client.fetched, list(reversed(banners)), "newest banner first")
        self.assertEqual(self.progress, [(2, 5), (4, 5)], "reported after every second banner, not after the last one")
        self.assertEqual((result.history_banners, result.records_total), (5, 5))

    async def test_fresh_character_is_flagged(self) -> None:
        root = toplogin_payload()
        root["cache"]["replaced"]["userGame"][0].update(lv=1, createdAt=int(time.time()) - 30)
        result = await sync_account(FakeGameClient(root, {}), CREDENTIAL, self.data, put_snapshot=self.put_snapshot, gacha_store=self.store, owner="u1", account_key="cn:a1")
        self.assertTrue(result.new_account)
        self.assertIn("看起来是刚创建的角色", sync_summary_text(result))


if __name__ == "__main__":
    unittest.main()
