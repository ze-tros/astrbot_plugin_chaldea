"""Unit tests for the login credential store (B 站 access_key per account)."""

from __future__ import annotations

import hashlib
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

from core.credential_store import CREDENTIAL_FORMAT, CredentialStore, build_credential  # noqa: E402
from core.fgo_cn import new_device_id  # noqa: E402


class BuildCredentialTests(unittest.TestCase):
    def test_fields_are_normalized(self) -> None:
        credential = build_credential({"uid": 123, "access_key": " key ", "uname": "名" * 100}, server="android", device_id="ABCDEF0123456789abcdef0123456789", bound_at=5)
        self.assertEqual(
            credential,
            {
                "format": CREDENTIAL_FORMAT,
                "version": 1,
                "uid": "123",
                "access_key": " key ",
                "uname": "名" * 64,
                "server": "android",
                "device_id": "abcdef0123456789abcdef0123456789",
                "bound_at": 5,
                "last_login_at": 0,
            },
        )

    def test_missing_or_invalid_device_id_is_replaced(self) -> None:
        self.assertEqual(len(new_device_id()), 32)
        self.assertNotEqual(new_device_id(), new_device_id())
        for device_id in ("", None, "short", "z" * 32, "f" * 33):
            with self.subTest(device_id=device_id):
                self.assertRegex(build_credential({"uid": "1", "access_key": "k"}, server="ios", device_id=device_id or "")["device_id"], r"^[0-9a-f]{32}$")
        self.assertEqual(build_credential({"uid": "1", "access_key": "k"}, server="ios", device_id="f" * 32)["device_id"], "f" * 32)
        self.assertLessEqual(abs(build_credential({"uid": "1", "access_key": "k"}, server="ios")["bound_at"] - time.time()), 5)

    def test_unusable_authorizations_are_rejected(self) -> None:
        for auth, server in (
            ({}, "android"),
            ({"uid": "abc", "access_key": "k"}, "android"),
            ({"uid": "42abc", "access_key": "k"}, "android"),
            ({"uid": "4" * 33, "access_key": "k"}, "android"),
            ({"uid": "42"}, "android"),
            ({"uid": "42", "access_key": ""}, "android"),
            ({"uid": "42", "access_key": "x" * 5000}, "android"),
            ({"uid": "42", "access_key": "k"}, "jp"),
            ({"uid": "42", "access_key": "k"}, ""),
            ({"uid": "42", "access_key": "k"}, "IOS"),
        ):
            with self.subTest(auth=auth, server=server), self.assertRaises(ValueError):
                build_credential(auth, server=server)


class CredentialStoreTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = CredentialStore(root=self.root)

    async def asyncTearDown(self) -> None:
        self.tmp.cleanup()

    async def test_round_trip_find_touch_and_delete(self) -> None:
        self.assertIsNone(await self.store.get("u1", "cn:a1"))
        first = await self.store.put("u1", "cn:a1", build_credential({"uid": "42", "access_key": "k1", "uname": "名字"}, server="android", device_id="f" * 32, bound_at=9))
        await self.store.put("u1", "cn:a2", build_credential({"uid": "42", "access_key": "k1"}, server="ios", device_id="f" * 32))
        third = await self.store.put("u2", "cn:a1", build_credential({"uid": "42", "access_key": "k2"}, server="android"))

        loaded = await self.store.get("u1", "cn:a1")
        self.assertEqual(loaded, first)
        self.assertEqual((loaded["uname"], loaded["bound_at"]), ("名字", 9))
        self.assertEqual(loaded["last_login_at"], 0)
        self.assertEqual(await self.store.find("u1", "42", "android"), "cn:a1")
        self.assertEqual(await self.store.find("u1", "42", "ios"), "cn:a2")
        self.assertIsNone(await self.store.find("u1", "43", "android"))
        self.assertIsNone(await self.store.find("u3", "42", "android"))

        await self.store.touch("u1", "cn:a1", last_login_at=1234)
        await self.store.touch("u1", "cn:nope", last_login_at=1)  # unknown account: nothing happens
        await self.store.touch("u9", "cn:a1", last_login_at=1)  # unknown user: nothing is created
        self.assertEqual((await self.store.get("u1", "cn:a1"))["last_login_at"], 1234)
        self.assertEqual((await self.store.get("u1", "cn:a2"))["last_login_at"], 0)
        self.assertIsNone(await self.store.get("u9", "cn:a1"), "touching an unknown user creates nothing")

        # stored values are handed out as copies
        loaded["access_key"] = "changed"
        self.assertEqual((await self.store.get("u1", "cn:a1"))["access_key"], "k1")

        path = self.store._path("u1")
        self.assertTrue(await self.store.delete("u1", "cn:a1"))
        self.assertFalse(await self.store.delete("u1", "cn:a1"))
        self.assertIsNone(await self.store.get("u1", "cn:a1"))
        self.assertTrue(path.exists(), "the file stays while it still holds a credential")
        self.assertEqual((await self.store.get("u1", "cn:a2"))["access_key"], "k1")
        self.assertTrue(await self.store.delete("u1", "cn:a2"))
        self.assertFalse(path.exists(), "the last credential takes the file with it")
        self.assertFalse(await self.store.delete("u1", "cn:a2"))
        self.assertEqual((await self.store.get("u2", "cn:a1"))["access_key"], third["access_key"])
        self.assertEqual(third["server"], "android")

    async def test_files_are_private_and_per_user(self) -> None:
        await self.store.put("u1", "cn:a1", {"uid": "1", "access_key": "k", "server": "android"})
        await self.store.put("u2", "cn:a1", {"uid": "2", "access_key": "k", "server": "android"})
        path = self.store._path("u1")
        self.assertNotEqual(path, self.store._path("u2"))
        self.assertEqual(path.name, hashlib.sha1(b"credentials|u1").hexdigest()[:20] + ".json")
        self.assertEqual(oct(path.stat().st_mode & 0o777), "0o600")
        self.assertNotIn("u1", path.name, "user ids never appear in file names")
        self.assertEqual(sorted(entry.name for entry in (self.root / "credentials").iterdir()), sorted([path.name, self.store._path("u2").name]))

    async def test_invalid_entries_are_dropped_and_bad_writes_rejected(self) -> None:
        await self.store.put("u1", "cn:a1", {"uid": "1", "access_key": "k", "server": "android"})
        with self.assertRaises(ValueError):
            await self.store.put("u1", "cn:a2", {"uid": "abc", "access_key": "k", "server": "android"})
        with self.assertRaises(ValueError):
            await self.store.put("u1", "cn:a2", "not a dict")
        self.assertIsNone(await self.store.get("u1", "cn:a2"))

        # on disk: one valid entry with an unknown server, one unusable entry
        path = self.store._path("u1")
        path.write_text(
            '{"items": {"cn:a1": {"uid": "7", "access_key": "k7", "server": "mars", "last_login_at": "5"}, "cn:a9": {"uid": "x", "access_key": "k"}}}',
            encoding="utf-8",
        )
        loaded = await self.store.get("u1", "cn:a1")
        self.assertEqual((loaded["uid"], loaded["server"], loaded["last_login_at"]), ("7", "android", 5))
        self.assertIsNone(await self.store.get("u1", "cn:a9"))

    async def test_missing_and_corrupted_files_read_as_empty(self) -> None:
        self.assertIsNone(await self.store.get("u1", "cn:a1"))
        path = self.store._path("u1")
        path.parent.mkdir(parents=True, exist_ok=True)
        for content in (
            "{not json", "[]", '{"items": []}', '{"items": null}',
            '{"items": {"cn:a1": {"uid": "7", "access_key": "k", "bound_at": "broken"}}}',
        ):
            path.write_text(content, encoding="utf-8")
            with self.subTest(content=content):
                self.assertIsNone(await self.store.get("u1", "cn:a1"))
                self.assertIsNone(await self.store.find("u1", "1", "android"))
                with self.assertRaises(OSError):
                    await self.store.delete("u1", "cn:a1")
                with self.assertRaises(OSError):
                    await self.store.put("u1", "cn:a2", {"uid": "2", "access_key": "k", "server": "ios"})
                self.assertEqual(path.read_text(), content)


if __name__ == "__main__":
    unittest.main()
