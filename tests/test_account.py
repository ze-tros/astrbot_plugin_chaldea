"""Unit tests for account snapshots (toplogin responses)."""

from __future__ import annotations

import base64
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests.framework_stub import ensure_framework_stubs

ensure_framework_stubs()

from core.account import (  # noqa: E402
    GACHA_FRIEND,
    GACHA_PICKUP,
    GACHA_STORY,
    GACHA_UNKNOWN,
    clean_master_name,
    counter_category,
    current_ap,
    decode_toplogin,
    is_toplogin,
    looks_like_snapshot,
    parse_toplogin,
    summarize_counts,
)
from core.gamedata import GameData  # noqa: E402
from tests.fixtures import CASTORIA_BANNER, HAKUNO_BANNER, make_snapshot  # noqa: E402

SERVER_TIME = 1_800_000
USER_ID = 123456789


def toplogin_payload() -> dict:
    """A miniature ``toplogin`` response using the table and field names of the real protocol."""
    return {
        "response": [{"nid": "login", "resCode": "00", "success": {}, "fail": {}, "usk": "abc"}],
        "cache": {
            "serverTime": SERVER_TIME,
            "replaced": {
                "userGame": [
                    {
                        "userId": USER_ID,
                        "name": "[ff0000]迦勒底[-]御主",
                        "lv": 130,
                        "exp": 100,
                        "qp": 999_999_999,
                        "stone": 1234,
                        "freeStone": 1000,
                        "chargeStone": 234,
                        "actMax": 138,
                        "actRecoverAt": SERVER_TIME + 300 * 10,
                        "carryOverActPoint": 0,
                        "costMax": 120,
                        "friendCode": "123456789012",
                        "mana": 50,
                        "rarePri": 3,
                        "svtKeep": 300,
                        "svtEquipKeep": 200,
                        "createdAt": 1_000_000,
                        "appuid": "99887766",
                        "appname": "bili_user",
                        "rkchannel": 24,
                    }
                ],
                "tblUserGame": [{"userId": USER_ID, "friendPoint": 45678}],
                "userLogin": [
                    {"userId": USER_ID, "seqLoginCount": 12, "totalLoginCount": 3456, "lastLoginAt": SERVER_TIME}
                ],
                "userItem": [
                    {"itemId": 4001, "num": 77},
                    {"itemId": 6501, "num": 120},
                    {"itemId": 5, "num": 0},
                    {"itemId": 7001, "num": 30},
                ],
                "userSvt": [
                    {
                        "id": 1, "svtId": 504500, "limitCount": 4, "lv": 90, "exp": 5,
                        "skillLv1": 10, "skillLv2": 9, "skillLv3": 8, "treasureDeviceLv1": 2,
                        "exceedCount": 2, "hp": 15000, "atk": 12000, "isLock": 1, "createdAt": 1_100_000,
                    },
                    {
                        "id": 2, "svtId": 504500, "limitCount": 0, "lv": 1, "exp": 0,
                        "skillLv1": 1, "skillLv2": 1, "skillLv3": 1, "treasureDeviceLv1": 1,
                        "exceedCount": 0, "hp": 1500, "atk": 1200, "isLock": 0, "createdAt": 1_200_000,
                    },
                    {"id": 3, "svtId": 9400340, "limitCount": 0, "lv": 20, "exp": 0, "isLock": 0},
                    {"id": 4, "svtId": 9701500, "limitCount": 0, "lv": 1, "exp": 0},
                ],
                "userSvtStorage": [
                    {
                        "id": 5, "svtId": 102200, "limitCount": 2, "lv": 30, "skillLv1": 4, "skillLv2": 4,
                        "skillLv3": 4, "treasureDeviceLv1": 1, "exceedCount": 0, "hp": 3000, "atk": 2000,
                        "isLock": 0, "createdAt": 1_050_000,
                    }
                ],
                "userGacha": [
                    {"userId": USER_ID, "gachaId": CASTORIA_BANNER, "num": 330, "freeDrawAt": 0, "status": 0, "createdAt": 1_500_000},
                    {"userId": USER_ID, "gachaId": HAKUNO_BANNER, "num": 10, "freeDrawAt": 0, "status": 0, "createdAt": 1_550_000},
                ],
                "userPresentBox": [
                    {"presentId": 1, "giftType": 1, "objectId": 6501, "num": 10},
                    {"presentId": 2, "giftType": 1, "objectId": 6501, "num": 5},
                    {"presentId": 3, "giftType": 1, "objectId": 4001, "num": 3},
                ],
                "userCommandCode": [{"id": 1, "commandCodeId": 8300010, "status": 0}],
            },
            "updated": {},
            "deleted": {},
        },
        "sign": "x",
    }


class DecodeTests(unittest.TestCase):
    def test_dict_passthrough_and_plain_json(self) -> None:
        payload = toplogin_payload()
        self.assertIs(decode_toplogin(payload), payload)
        self.assertEqual(decode_toplogin(json.dumps(payload, ensure_ascii=False)), payload)
        self.assertEqual(decode_toplogin(json.dumps(payload, ensure_ascii=False).encode("utf-8-sig")), payload)

    def test_urlsafe_base64_wrapper(self) -> None:
        raw = json.dumps(toplogin_payload(), ensure_ascii=False).encode("utf-8")
        encoded = base64.urlsafe_b64encode(raw).rstrip(b"=")
        self.assertEqual(decode_toplogin(encoded.decode()), toplogin_payload())
        self.assertEqual(decode_toplogin(encoded), toplogin_payload())

    def test_garbage_is_rejected(self) -> None:
        self.assertIsNone(decode_toplogin(None))
        self.assertIsNone(decode_toplogin(""))
        self.assertIsNone(decode_toplogin("e30=trailing-garbage"))
        self.assertIsNone(decode_toplogin("[1, 2, 3]"))
        self.assertIsNone(decode_toplogin("not json at all"))


class ParseTests(unittest.TestCase):
    def setUp(self) -> None:
        self.data = GameData(make_snapshot())
        self.snapshot = parse_toplogin(toplogin_payload(), self.data)

    def test_rejects_non_toplogin_payloads(self) -> None:
        self.assertFalse(is_toplogin({"cache": {"replaced": {"userItem": []}}}))
        self.assertFalse(is_toplogin(None))
        self.assertIsNone(parse_toplogin({"foo": 1}, self.data))
        self.assertTrue(is_toplogin(toplogin_payload()))

    def test_region_is_always_cn(self) -> None:
        # only 国服 is supported: a response that looks like another server is still read as CN
        self.assertEqual(parse_toplogin(toplogin_payload(), self.data)["region"], "cn")
        tw = toplogin_payload()
        tw["cache"]["replaced"]["userGame"][0]["rkchannel"] = 1000
        self.assertEqual(parse_toplogin(tw, self.data)["region"], "cn")

    def test_master_overview(self) -> None:
        master = self.snapshot["master"]
        self.assertEqual(master["name"], "迦勒底御主")
        self.assertEqual(clean_master_name("[og]玛修[abcdef]·基列莱特"), "玛修·基列莱特")
        self.assertEqual(
            (master["lv"], master["qp"], master["stone"], master["free_stone"], master["charge_stone"]),
            (130, 999_999_999, 1234, 1000, 234),
        )
        self.assertEqual((master["act_max"], master["cost_max"], master["friend_code"]), (138, 120, "123456789012"))
        self.assertEqual((master["app_uid"], master["app_name"]), ("99887766", "bili_user"))
        self.assertEqual((self.snapshot["friend_point"], self.snapshot["tickets"]), (45678, 77))
        self.assertEqual(self.snapshot["login"], {"seq": 12, "total": 3456, "last_at": SERVER_TIME})
        self.assertEqual((self.snapshot["region"], self.snapshot["captured_at"]), ("cn", SERVER_TIME))

    def test_items_drop_zero_counts_and_sort(self) -> None:
        self.assertEqual(self.snapshot["items"], [{"id": 4001, "num": 77}, {"id": 6501, "num": 120}, {"id": 7001, "num": 30}])

    def test_servants_equips_and_other_cards(self) -> None:
        servants = self.snapshot["servants"]
        self.assertEqual([(entry["svt_id"], entry["lv"], entry["storage"]) for entry in servants], [(504500, 90, False), (504500, 1, False), (102200, 30, True)])
        top = servants[0]
        self.assertEqual((top["ascension"], top["grail"], top["skills"], top["np"], top["locked"]), (4, 2, [10, 9, 8], 2, True))
        self.assertEqual(self.snapshot["equips"], [{"svt_id": 9400340, "lv": 20, "locked": False, "storage": False, "created_at": 0, "limit_count": 0}])
        self.assertEqual(self.snapshot["other_cards"], 1)

    def test_gacha_counts_present_box_and_codes(self) -> None:
        self.assertEqual(
            self.snapshot["gacha_counts"],
            [
                {"gacha_id": HAKUNO_BANNER, "num": 10, "created_at": 1_550_000, "category": "pickup", "last_pull_at": 0, "pickup_get": None, "pickup_lose": None},
                {"gacha_id": CASTORIA_BANNER, "num": 330, "created_at": 1_500_000, "category": "pickup", "last_pull_at": 0, "pickup_get": None, "pickup_lose": None},
            ],
        )
        self.assertEqual(
            self.snapshot["present_box"],
            [{"object_id": 6501, "gift_type": 1, "num": 15}, {"object_id": 4001, "gift_type": 1, "num": 3}],
        )
        self.assertEqual(self.snapshot["command_codes"], [8300010])

    def test_pickup_counter_and_last_summon_join_their_banner(self) -> None:
        payload = toplogin_payload()
        replaced = payload["cache"]["replaced"]
        replaced["userGachaPickupCollateral"] = [
            # created with the Caster banner's first summon, stamped at its last pickup ★5
            {"userId": USER_ID, "gachaPickupCollateralGroupId": 1, "type": 1, "rarity": 5, "stackLoseNum": 30, "getNum": 1, "createdAt": 1_500_000, "updatedAt": 1_518_000},
            # the ★4 pickup counter of another banner is not the ★5 one
            {"userId": USER_ID, "gachaPickupCollateralGroupId": 2, "type": 1, "rarity": 4, "stackLoseNum": 3, "getNum": 2, "createdAt": 1_550_002, "updatedAt": 1_550_100},
        ]
        replaced["userGachaExtraCount"] = [
            {"userId": USER_ID, "extraGroupId": 1, "count": 4, "createdAt": 1_503_000, "updatedAt": 1_517_000},
        ]
        counts = {entry["gacha_id"]: entry for entry in parse_toplogin(payload, self.data)["gacha_counts"]}
        caster = counts[CASTORIA_BANNER]
        self.assertEqual((caster["last_pull_at"], caster["pickup_get"], caster["pickup_lose"]), (1_518_000, 1, 30))
        hakuno = counts[HAKUNO_BANNER]
        self.assertEqual((hakuno["last_pull_at"], hakuno["pickup_get"], hakuno["pickup_lose"]), (0, None, None))

    def test_gacha_counts_ignores_zero_created_at(self) -> None:
        payload = toplogin_payload()
        replaced = payload["cache"]["replaced"]
        replaced["userGacha"] = [{"userId": USER_ID, "gachaId": CASTORIA_BANNER, "num": 10, "createdAt": 0}]
        replaced["userGachaPickupCollateral"] = [
            {"userId": USER_ID, "gachaPickupCollateralGroupId": 1, "type": 1, "rarity": 5, "stackLoseNum": 5, "getNum": 1, "createdAt": 0, "updatedAt": 100},
        ]
        replaced["userGachaExtraCount"] = [
            {"userId": USER_ID, "extraGroupId": 1, "count": 1, "createdAt": 0, "updatedAt": 200},
        ]
        counts = parse_toplogin(payload, self.data)["gacha_counts"]
        self.assertEqual((counts[0]["last_pull_at"], counts[0]["pickup_get"], counts[0]["pickup_lose"]), (0, None, None))

    def test_counts_summary(self) -> None:
        counts = summarize_counts(self.snapshot)
        self.assertEqual(
            counts,
            {
                "servants": 3, "servant_kinds": 2, "equips": 1, "equip_kinds": 1, "other_cards": 1,
                "gacha_banners": 2, "gacha_pulls": 340, "friend_point_pulls": 0, "lucky_bags": 0,
                "collection_kinds": 0, "collection_total": 0,
                "items": 3, "present": 18,
            },
        )
        self.assertTrue(looks_like_snapshot(self.snapshot))

    def test_missing_optional_tables(self) -> None:
        minimal = parse_toplogin({"cache": {"replaced": {"userGame": [{"userId": 1, "name": "新人", "lv": 1}]}}}, self.data, now=42)
        self.assertEqual(minimal["captured_at"], 42)
        self.assertEqual((minimal["friend_point"], minimal["tickets"], minimal["servants"]), (0, 0, []))
        self.assertEqual(minimal["login"], {"seq": 0, "total": 0, "last_at": 0})


class CounterCategoryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.data = GameData(make_snapshot())

    def test_a_known_banner_decides_and_an_unknown_one_keeps_what_was_stored(self) -> None:
        caster = self.data.banner_by_id(CASTORIA_BANNER)
        self.assertEqual(counter_category({"gacha_id": CASTORIA_BANNER, "category": GACHA_UNKNOWN}, caster), GACHA_PICKUP)
        self.assertEqual(counter_category({"gacha_id": CASTORIA_BANNER}, caster), GACHA_PICKUP)
        hakuno = {"gacha_id": HAKUNO_BANNER, "category": GACHA_UNKNOWN}
        self.assertEqual(counter_category(hakuno, self.data.banner_by_id(HAKUNO_BANNER)), GACHA_PICKUP)
        # nothing new is known about this one: the sync's own answer stands, else the old id rule
        self.assertEqual(counter_category({"gacha_id": 999, "category": GACHA_STORY}, None), GACHA_STORY)
        self.assertEqual(counter_category({"gacha_id": 999}, None), GACHA_UNKNOWN)
        self.assertEqual(counter_category({"gacha_id": 1}, None), GACHA_FRIEND)


class ApTests(unittest.TestCase):
    def setUp(self) -> None:
        self.data = GameData(make_snapshot())

    def test_ap_extrapolation(self) -> None:
        master = {"act_max": 138, "act_recover_at": SERVER_TIME + 300 * 10, "act_carry": 0}
        self.assertEqual(current_ap(master, SERVER_TIME, captured_at=SERVER_TIME), 128)
        self.assertEqual(current_ap(master, SERVER_TIME + 300 * 4, captured_at=SERVER_TIME), 132)
        self.assertEqual(current_ap(master, SERVER_TIME + 300 * 100, captured_at=SERVER_TIME), 138)
        carried = dict(master, act_carry=5)
        self.assertEqual(current_ap(carried, SERVER_TIME + 300 * 100, captured_at=SERVER_TIME), 143)
        # the normalized snapshot master is what the account card passes in
        snapshot = parse_toplogin(toplogin_payload(), self.data)
        self.assertEqual(current_ap(snapshot["master"], SERVER_TIME + 1500, captured_at=snapshot["captured_at"]), 133)
        self.assertEqual(current_ap({}, SERVER_TIME, captured_at=SERVER_TIME), 0)


if __name__ == "__main__":
    unittest.main()
