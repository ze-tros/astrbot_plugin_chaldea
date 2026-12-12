"""Unit tests for account profiles, gacha record storage and snapshot storage."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests.framework_stub import ensure_framework_stubs

ensure_framework_stubs()

from core.fgo_cn import server_label, server_of  # noqa: E402
from core.gacha import KIND_EQUIP, record_dedup_key  # noqa: E402
from core.gacha_store import GachaStore, SnapshotStore, account_file_stem  # noqa: E402
from core.store import Store  # noqa: E402


def record(ts: int, svt_id: int, name: str, rarity: int = 5, n: int = 0, **extra) -> dict:
    entry = {"ts": ts, "svt_id": svt_id, "name": name, "rarity": rarity, "kind": KIND_EQUIP, "n": n, "time_exact": True}
    entry.update(extra)
    return entry


class StoreTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(path=Path(self.tmp.name) / "accounts.json")

    async def asyncTearDown(self) -> None:
        self.tmp.cleanup()

    async def test_add_accounts_sets_primary_names_and_limits(self) -> None:
        first, error = await self.store.add_account(
            "u1", name="主号", server="android", bili_uid="10001", umo="umo"
        )
        self.assertEqual(error, "")
        self.assertEqual(
            (first["name"], first["server"], first["bili_uid"], first["key"]),
            ("主号", "android", "10001", "cn:a1"),
        )
        self.assertNotIn("region", first)
        second, error = await self.store.add_account("u1", server="ios", bili_uid="10002")
        self.assertEqual((second["name"], second["server"], second["key"]), ("苹果服账号1", "ios", "cn:a2"))
        user = await self.store.get_user("u1")
        self.assertEqual(user["primary_key"], first["key"])
        self.assertEqual(len(user["accounts"]), 2)

        _, error = await self.store.add_account("u1", server="android", bili_uid="10001")
        self.assertIn("已绑定", error)
        _, error = await self.store.add_account("u1", server="android", bili_uid="10003", max_accounts=2)
        self.assertIn("最多绑定 2 个", error)
        self.assertIsNone(await self.store.get_user("nobody"))

    async def test_same_bili_account_on_both_servers_is_two_accounts(self) -> None:
        android, _ = await self.store.add_account("u1", server="android", bili_uid="10001")
        ios, error = await self.store.add_account("u1", server="ios", bili_uid="10001")
        self.assertEqual(error, "")
        self.assertNotEqual(android["key"], ios["key"])
        user = await self.store.get_user("u1")
        self.assertEqual(Store.find_bound(user, "10001", "ios")["key"], ios["key"])
        self.assertEqual(Store.find_bound(user, "10001", "android")["key"], android["key"])
        self.assertIsNone(Store.find_bound(user, "10002", "ios"))
        self.assertIsNone(Store.find_bound(None, "10001", "ios"))

    async def test_bind_attaches_bili_account_to_a_profile(self) -> None:
        legacy, _ = await self.store.add_account("u1", name="旧档案")
        self.assertEqual((legacy["name"], legacy["server"], legacy["key"]), ("旧档案", "", "cn:a1"))
        self.assertEqual([entry["key"] for entry in Store.unbound(await self.store.get_user("u1"))], ["cn:a1"])

        bound = await self.store.bind_account(
            "u1", "cn:a1", server="IOS", bili_uid="10001", bili_name="B站昵称"
        )
        self.assertEqual(
            (bound["name"], bound["server"], bound["bili_uid"], bound["bili_name"]),
            ("旧档案", "ios", "10001", "B站昵称"),
        )
        self.assertEqual(Store.unbound(await self.store.get_user("u1")), [])
        self.assertEqual(Store.unbound(None), [])
        self.assertIsNone(await self.store.bind_account("u1", "cn:nope", server="ios", bili_uid="1"))

    async def test_sessions_are_remembered_for_group_scoping(self) -> None:
        # unknown users and empty sessions are ignored
        await self.store.touch_umo("nobody", "aiocqhttp:GroupMessage:1")
        await self.store.touch_umo("u1", "")
        await self.store.add_account("u1", name="主号")
        await self.store.touch_umo("u1", "aiocqhttp:FriendMessage:u1")
        await self.store.touch_umo("u1", "aiocqhttp:GroupMessage:7")
        await self.store.touch_umo("u1", "aiocqhttp:GroupMessage:7")
        user = await self.store.get_user("u1")
        self.assertEqual(user["umos"], ["aiocqhttp:FriendMessage:u1", "aiocqhttp:GroupMessage:7"])
        for index in range(40):
            await self.store.touch_umo("u1", f"aiocqhttp:GroupMessage:{index}")
        self.assertEqual(len((await self.store.get_user("u1"))["umos"]), 30)

    async def test_files_from_the_multi_region_version_still_load(self) -> None:
        # accounts.json written before scan login existed: the region key is dropped, nothing else breaks
        import time

        self.store.path.parent.mkdir(parents=True, exist_ok=True)
        self.store.path.write_text(
            json.dumps(
                {
                    "users": {
                        "u1": {
                            "accounts": [
                                {
                                    "key": "cn:a1",
                                    "name": "国服账号1",
                                    "region": "jp",
                                    "uid": "",
                                    "master": "",
                                    "created_at": 1,
                                    "target_banner": 0,
                                    "resources": {"quartz": 0, "tickets": 0, "fragments": 0, "updated_at": 0},
                                }
                            ],
                            "primary_key": "cn:a1",
                            "umo": "",
                            "created_at": 1,
                            "updated_at": 1,
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        user = await self.store.get_user("u1")
        account = user["accounts"][0]
        self.assertNotIn("region", account)
        self.assertEqual((account["name"], account["server"], account["bili_uid"]), ("国服账号1", "", ""))
        self.assertGreater(time.time(), 0)

    async def test_anonymous_accounts_get_unique_keys(self) -> None:
        keys = set()
        for _ in range(3):
            account, error = await self.store.add_account("u2")
            self.assertEqual(error, "")
            keys.add(account["key"])
        self.assertEqual(keys, {"cn:a1", "cn:a2", "cn:a3"})

    async def test_primary_update_resources_and_remove(self) -> None:
        first, _ = await self.store.add_account("u1", name="主号")
        second, _ = await self.store.add_account("u1", name="小号")
        self.assertFalse(await self.store.set_primary("u1", "cn:nope"))
        self.assertTrue(await self.store.set_primary("u1", second["key"]))
        user = await self.store.get_user("u1")
        self.assertEqual(user["primary_key"], second["key"])
        user["accounts"].clear()
        self.assertEqual(len((await self.store.get_user("u1"))["accounts"]), 2)

        updated = await self.store.update_account("u1", first["key"], name="新名字", master="御主A", target_banner="5001", uid="")
        self.assertEqual((updated["name"], updated["master"], updated["target_banner"]), ("新名字", "御主A", 5001))
        self.assertIsNone(await self.store.update_account("u1", "cn:nope", name="x"))

        resources = await self.store.update_resources("u1", first["key"], {"quartz": 1200, "tickets": "30", "fragments": -5})
        self.assertEqual((resources["resources"]["quartz"], resources["resources"]["tickets"], resources["resources"]["fragments"]), (1200, 30, 0))
        self.assertEqual(resources["resources"]["fields"], ["fragments", "quartz", "tickets"])
        # later notes add the fields they name and keep the earlier ones
        tickets = await self.store.update_resources("u1", first["key"], {"tickets": 9})
        self.assertEqual((tickets["resources"]["tickets"], tickets["resources"]["quartz"]), (9, 1200))
        self.assertEqual(tickets["resources"]["fields"], ["fragments", "quartz", "tickets"])
        self.assertIsNone(await self.store.update_resources("u2", first["key"], {"quartz": 1}))

        self.assertFalse(await self.store.remove_account("u1", "cn:nope"))
        self.assertTrue(await self.store.remove_account("u1", second["key"]))
        user = await self.store.get_user("u1")
        self.assertEqual(user["primary_key"], first["key"])
        self.assertTrue(await self.store.remove_account("u1", first["key"]))
        self.assertIsNone(await self.store.get_user("u1"))

    async def test_file_is_private_and_corruption_falls_back_to_empty(self) -> None:
        await self.store.add_account("u1", name="主号")
        self.assertEqual(oct(os.stat(self.store.path).st_mode & 0o777), "0o600")
        self.store.path.write_text("{not json", encoding="utf-8")
        self.assertEqual(await self.store.all_users(), {})

    async def test_writes_preserve_unreadable_or_malformed_data(self) -> None:
        gacha = GachaStore(Path(self.tmp.name))
        for path, write, bad in (
            (self.store.path, lambda: self.store.add_account("new"), '{"users":{"old":null}}'),
            (self.store.path, lambda: self.store.add_account("new"), '{"users":{"old":{"umos":1}}}'),
            (gacha._path("u", "a"), lambda: gacha.merge("u", "a", []), '{"records":[null]}'),
            (gacha._path("u", "a"), lambda: gacha.merge("u", "a", []), '{"records":[{"ts":"invalid"}]}'),
        ):
            path.parent.mkdir(parents=True, exist_ok=True)
            for raw in ("{truncated", "[]", "{}", bad):
                with self.subTest(path=path, raw=raw):
                    path.write_text(raw)
                    with self.assertRaises(OSError):
                        await write()
                    self.assertEqual(path.read_text(), raw)

    def test_server_helpers(self) -> None:
        self.assertEqual(server_of("B服"), "android")
        self.assertEqual(server_of(" 安卓 "), "android")
        self.assertEqual(server_of("苹果"), "ios")
        self.assertEqual(server_of("IOS"), "ios")
        # other servers are not an entry point any more
        self.assertIsNone(server_of("日服"))
        self.assertIsNone(server_of("美服"))
        self.assertIsNone(server_of("国服"))
        self.assertEqual(server_label("android"), "安卓B服")
        self.assertEqual(server_label("ios"), "苹果服")
        self.assertEqual(server_label(""), "未选择服务器")


class GachaStoreTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.store = GachaStore(root=root)
        self.snapshots = SnapshotStore(root=root)

    async def asyncTearDown(self) -> None:
        self.tmp.cleanup()

    async def test_merge_is_idempotent_and_sorted(self) -> None:
        later = record(2000, 9400340, "万华镜", n=0)
        earlier = record(1000, 9400010, "顽强", rarity=1, n=0)
        added, total = await self.store.merge("u1", "cn:a1", [later, dict(later)])
        self.assertEqual((added, total), (1, 1))
        added, total = await self.store.merge("u1", "cn:a1", [earlier, dict(later)])
        self.assertEqual((added, total), (1, 2))
        data = await self.store.get("u1", "cn:a1")
        self.assertEqual([entry["ts"] for entry in data["records"]], [1000, 2000])
        self.assertGreater(data["updated_at"], 0)

    async def test_merge_enriches_previously_unresolved_records(self) -> None:
        await self.store.merge("u1", "cn:a1", [record(1000, 0, "玉藻前", n=0, banner_id=0, is_new=None)])
        await self.store.merge("u1", "cn:a1", [record(1000, 302400, "玉藻前〔Lancer〕", n=0, banner_id=5001, is_new=True)])
        data = await self.store.get("u1", "cn:a1")
        self.assertEqual(len(data["records"]), 1)
        stored = data["records"][0]
        self.assertEqual((stored["svt_id"], stored["banner_id"], stored["is_new"]), (302400, 5001, True))
        # the game's own row fields are filled in the same way when a re-sync brings them
        await self.store.merge("u1", "cn:a1", [record(1000, 302400, "玉藻前〔Lancer〕", n=0, row={"idx": 41, "session": 9})])
        self.assertEqual((await self.store.get("u1", "cn:a1"))["records"][0]["row"], {"idx": 41, "session": 9})

    async def test_distinct_pulls_in_one_batch_both_survive(self) -> None:
        first = record(1000, 9400340, "万华镜", n=0)
        second = record(1000, 9400340, "万华镜", n=1)
        self.assertNotEqual(record_dedup_key(first), record_dedup_key(second))
        self.assertEqual(await self.store.merge("u1", "cn:a1", [first, second]), (2, 2))
        self.assertEqual(await self.store.merge("u1", "cn:a1", [dict(first), dict(second)]), (0, 2))

    async def test_same_item_and_second_in_different_banners(self) -> None:
        rows = [record(1000, 9400340, "万华镜", banner_id=b) for b in (5001, 5002)]
        self.assertEqual(await self.store.merge("u", "a", rows), (2, 2))
        self.assertEqual(await self.store.merge("u", "a", rows[::-1]), (0, 2))
        self.assertEqual(await self.store.merge("u", "a", [record(1000, 9400340, "万华镜")]), (0, 2))
        history = await self.store.get("u", "a")
        self.assertEqual({r["banner_id"] for r in history["records"]}, {5001, 5002})

    async def test_replace_clear_and_isolation_between_users(self) -> None:
        await self.store.merge("u1", "cn:a1", [record(1000, 9400010, "顽强", rarity=1)])
        await self.store.merge("u2", "cn:a1", [record(1000, 9400340, "万华镜")])
        self.assertNotEqual(account_file_stem("u1", "cn:a1"), account_file_stem("u2", "cn:a1"))
        self.assertEqual(len((await self.store.get("u1", "cn:a1"))["records"]), 1)
        self.assertEqual(len((await self.store.get("u2", "cn:a1"))["records"]), 1)
        self.assertEqual(await self.store.replace("u1", "cn:a1", [record(3000, 9400340, "万华镜")]), 1)
        self.assertEqual((await self.store.get("u1", "cn:a1"))["records"][0]["ts"], 3000)
        self.assertEqual(await self.store.get("u9", "cn:a1"), {"updated_at": 0, "records": [], "sync": {"banners": {}, "updated_at": 0, "order": 0}})
        self.assertTrue(await self.store.clear("u1", "cn:a1"))
        self.assertFalse(await self.store.clear("u1", "cn:a1"))
        self.assertEqual((await self.store.get("u1", "cn:a1"))["records"], [])

    async def test_files_are_private_and_concurrent_merge_is_serialized(self) -> None:
        await self.store.merge("u1", "cn:a1", [record(1000, 9400010, "顽强", rarity=1)])
        path = self.store._dir() / f"{account_file_stem('u1', 'cn:a1')}.json"
        self.assertEqual(oct(os.stat(path).st_mode & 0o777), "0o600")
        await asyncio.gather(
            *(
                self.store.merge("u1", "cn:a1", [record(2000 + index, 9400340, "万华镜")])
                for index in range(8)
            )
        )
        self.assertEqual(len((await self.store.get("u1", "cn:a1"))["records"]), 9)

    async def test_failed_replace_leaves_only_the_original_private_file(self) -> None:
        await self.store.merge("u", "a", [record(1, 1, "原记录")])
        path = self.store._path("u", "a")
        before = path.read_bytes()
        with patch("core.storage.os.replace", side_effect=PermissionError), self.assertRaises(PermissionError):
            await self.store.merge("u", "a", [record(2, 2, "新记录")])
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(list(path.parent.iterdir()), [path])

    async def test_sync_state_survives_merges_and_replaces(self) -> None:
        await self.store.set_sync("u1", "cn:a1", {"5001": 33})
        await self.store.merge("u1", "cn:a1", [record(1000, 9400010, "顽强", rarity=1)])
        await self.store.replace("u1", "cn:a1", [record(2000, 9400340, "万华镜")])
        data = await self.store.get("u1", "cn:a1")
        self.assertEqual(data["sync"]["banners"], {"5001": 33})
        self.assertGreater(data["sync"]["updated_at"], 0)
        await self.store.set_sync("u1", "cn:a1", {"5001": 40, 5002: "12", "bad": "x"})
        self.assertEqual((await self.store.get("u1", "cn:a1"))["sync"]["banners"], {"5001": 40, "5002": 12})
        self.assertEqual((await self.store.get("u1", "cn:a1"))["sync"]["order"], 0, "positions not kept unless told so")
        await self.store.set_sync("u1", "cn:a1", {"5001": 40}, order=2)
        sync_state = (await self.store.get("u1", "cn:a1"))["sync"]
        self.assertEqual((sync_state["banners"], sync_state["order"]), ({"5001": 40}, 2))
        # per-account and per-user isolation
        self.assertEqual((await self.store.get("u1", "cn:a2"))["sync"]["banners"], {})
        self.assertEqual((await self.store.get("u2", "cn:a1"))["sync"]["banners"], {})

    async def test_cancelled_merge_does_not_overwrite_a_later_clear(self) -> None:
        loop = asyncio.get_running_loop()
        started, release = asyncio.Event(), threading.Event()
        merge = self.store._merge

        def delayed_merge(path, rows):
            loop.call_soon_threadsafe(started.set)
            if not release.wait(5):
                raise TimeoutError("merge not released")
            return merge(path, rows)

        with patch.object(self.store, "_merge", side_effect=delayed_merge):
            writer = asyncio.create_task(self.store.merge("u", "a", [record(1, 123, "万华镜")]))
            try:
                await asyncio.wait_for(started.wait(), 2)
                writer.cancel()
                await asyncio.sleep(0)
                writer.cancel()
                clear = asyncio.create_task(self.store.clear("u", "a"))
                await asyncio.sleep(0)
                await asyncio.sleep(0)
                self.assertFalse(clear.done())
            finally:
                release.set()
            with self.assertRaises(asyncio.CancelledError):
                await writer
            self.assertTrue(await clear)
        self.assertFalse(self.store._path("u", "a").exists())

    async def test_snapshot_store_round_trip(self) -> None:
        self.assertIsNone(await self.snapshots.get("u1", "cn:a1"))
        await self.snapshots.put("u1", "cn:a1", {"master": {"name": "御主"}})
        snapshot = await self.snapshots.get("u1", "cn:a1")
        snapshot["master"]["name"] = "changed"
        self.assertEqual((await self.snapshots.get("u1", "cn:a1"))["master"]["name"], "御主")
        path = self.snapshots._dir() / f"{account_file_stem('u1', 'cn:a1')}.json"
        self.assertEqual(oct(os.stat(path).st_mode & 0o777), "0o600")
        self.assertTrue(await self.snapshots.clear("u1", "cn:a1"))
        self.assertFalse(await self.snapshots.clear("u1", "cn:a1"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("[]", encoding="utf-8")
        self.assertIsNone(await self.snapshots.get("u1", "cn:a1"))



class StoredOrderTests(unittest.IsolatedAsyncioTestCase):
    """Cards of one summon share a timestamp; the store keeps them in draw order."""

    async def asyncSetUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = GachaStore(root=Path(self.tmp.name))

    async def asyncTearDown(self) -> None:
        self.tmp.cleanup()

    async def _stored(self) -> list[tuple[int, int]]:
        return [(entry["svt_id"], entry["n"]) for entry in (await self.store.get("u1", "cn:a1"))["records"]]

    async def test_stored_order_is_the_order_the_cards_came_out_in(self) -> None:
        multi = [
            record(1000, 9409001, "测试礼装", n=3),
            record(1000, 9400340, "万华镜", n=0),
            record(1000, 9400010, "顽强", rarity=1, n=2),
            record(1000, 9409001, "测试礼装", n=1),
        ]
        await self.store.merge("u1", "cn:a1", multi)
        self.assertEqual(await self._stored(), [(9400340, 0), (9409001, 1), (9400010, 2), (9409001, 3)])
        self.assertEqual(await self.store.merge("u1", "cn:a1", [record(1001, 9400340, "万华镜", n=0)]), (1, 5))
        self.assertEqual([entry["ts"] for entry in (await self.store.get("u1", "cn:a1"))["records"]], [1000] * 4 + [1001])

    async def test_resync_with_real_positions_rewrites_stored_pulls_in_place(self) -> None:
        # the layout written before positions were kept: every card n = 0 except repeated copies of one item
        legacy = [
            record(1000, 9400010, "顽强", rarity=1),
            record(1000, 9409001, "测试礼装"),
            record(1000, 9409001, "测试礼装", n=1),
            record(1000, 9400340, "万华镜"),
        ]
        self.assertEqual(await self.store.merge("u1", "cn:a1", legacy), (4, 4))

        # the same multi, synced again in the order the game shows it
        real = [
            record(1000, 9409001, "测试礼装"),
            record(1000, 9400010, "顽强", rarity=1, n=1),
            record(1000, 9409001, "测试礼装", n=2),
            record(1000, 9400340, "万华镜", n=3),
        ]
        self.assertEqual(await self.store.merge("u1", "cn:a1", real), (0, 4), "nothing is added twice")
        self.assertEqual(await self._stored(), [(9409001, 0), (9400010, 1), (9409001, 2), (9400340, 3)])
        self.assertEqual(await self.store.merge("u1", "cn:a1", real), (0, 4))
        self.assertEqual(await self._stored(), [(9409001, 0), (9400010, 1), (9409001, 2), (9400340, 3)])

    async def test_records_without_positions_never_overwrite_stored_ones(self) -> None:
        await self.store.merge("u1", "cn:a1", [record(1000, 9400010, "顽强", rarity=1), record(1000, 9400340, "万华镜", n=1)])
        # an export made before positions were kept lists every card as n = 0
        await self.store.merge("u1", "cn:a1", [record(1000, 9400340, "万华镜"), record(1000, 9400010, "顽强", rarity=1)])
        self.assertEqual(await self._stored(), [(9400010, 0), (9400340, 1)])

    async def test_the_same_pull_pasted_twice_is_stored_once(self) -> None:
        once = record(1000, 9400340, "万华镜")
        self.assertEqual(await self.store.merge("u1", "cn:a1", [once, dict(once)]), (1, 1))

    async def test_file_written_before_order_was_recorded_still_loads(self) -> None:
        path = self.store._path("u1", "cn:a1")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            '{"updated_at": 1, "records": ['
            '{"ts": 1000, "svt_id": 9400340, "name": "万华镜", "rarity": 5, "kind": "equip", "n": 0}, '
            '{"ts": 1000, "svt_id": 9409001, "name": "测试礼装", "rarity": 3, "kind": "equip", "n": 0}], '
            '"sync": {"banners": {"5001": 2}, "updated_at": 1}}',
            encoding="utf-8",
        )
        data = await self.store.get("u1", "cn:a1")
        self.assertEqual(data["sync"], {"banners": {"5001": 2}, "updated_at": 1, "order": 0})
        self.assertEqual(len(data["records"]), 2)


if __name__ == "__main__":
    unittest.main()
