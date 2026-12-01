"""Unit tests for restoring the summons older than the in-game history."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests.framework_stub import ensure_framework_stubs

ensure_framework_stubs()

from core.account import GACHA_PICKUP, GACHA_UNKNOWN, parse_toplogin  # noqa: E402
from core.analysis import analyze  # noqa: E402
from core.banner_history import (  # noqa: E402
    BASIS_CARD,
    BASIS_COUNTER,
    BASIS_RATE_UP,
    banner_history,
)
from core.gamedata import GameData, merge_extra_banners, parse_extra_banners  # noqa: E402
from tests.fixtures import CASTORIA_BANNER, DAILY_BANNER, GSSR_BANNER, HAKUNO_BANNER, WEEKLY_BANNER, make_snapshot  # noqa: E402
from tests.test_account import SERVER_TIME, USER_ID, toplogin_payload  # noqa: E402
from tests.test_collection import (  # noqa: E402
    CASTER_FIRST_COPY,
    OFF_BANNER_FIVE,
    UNPLACED_FIVE,
    UNKNOWN_BANNER,
    restored_payload,
    servant_card,
    summons,
)

BERSERKER_BANNER = 6001
TAMAMO_BANNER = 6002
DAY = 86400


class BannerHistoryCase(unittest.TestCase):
    def setUp(self) -> None:
        self.data = GameData(make_snapshot())
        self.snapshot = parse_toplogin(restored_payload(), self.data, now=SERVER_TIME)
        # 30 recorded pulls on the Caster banner, two of them pickup ★5 (504500 at pulls 6 and 20)
        self.result = analyze(summons(30, 6, 20), self.data)

    def history(self, snapshot: dict | None = None, data: GameData | None = None) -> dict:
        return banner_history(self.result["records"], snapshot or self.snapshot, data or self.data)

    def row(self, history: dict, gacha_id: int) -> dict:
        return next(row for row in history["banners"] if row["gacha_id"] == gacha_id)

    def parsed(self, payload: dict, data: GameData | None = None) -> dict:
        return parse_toplogin(payload, data or self.data, now=SERVER_TIME)


class AttributionTests(BannerHistoryCase):
    def test_cards_and_counters_place_every_copy(self) -> None:
        history = self.history()
        # ``five`` counts every copy: three placed in a banner and two that belong to none
        self.assertEqual((history["pulls"], history["five"], history["unattributed"]), (326, 5, 2))
        self.assertEqual((history["usable"], history["stale"]), (True, False))
        # oldest first, friend-point summons left out
        self.assertEqual(
            [row["gacha_id"] for row in history["banners"]],
            [CASTORIA_BANNER, HAKUNO_BANNER, UNKNOWN_BANNER, GSSR_BANNER],
        )
        caster = self.row(history, CASTORIA_BANNER)
        self.assertEqual((caster["summons"], caster["recorded"], caster["pulls"]), (330, 30, 300))
        self.assertEqual(
            [(copy["svt_id"], copy["ts"], copy["up"], copy["basis"]) for copy in caster["five_rows"]],
            [(504500, CASTER_FIRST_COPY, True, BASIS_CARD), (OFF_BANNER_FIVE, 1_515_000, False, BASIS_CARD)],
        )
        self.assertEqual((caster["up_five"], caster["off_five"], caster["local_five"], caster["local_up"]), (1, 1, 2, 2))
        self.assertEqual((caster["five_total"], caster["up_total"], caster["off_total"]), (4, 3, 1))
        bag = self.row(history, GSSR_BANNER)
        self.assertEqual([(copy["svt_id"], copy["up"]) for copy in bag["five_rows"]], [(500300, True)])
        for gacha_id, pulls in ((HAKUNO_BANNER, 10), (UNKNOWN_BANNER, 5)):
            self.assertEqual((self.row(history, gacha_id)["pulls"], self.row(history, gacha_id)["five"]), (pulls, 0))
        # both copies belong to no banner the account still counts: one dated, one not
        self.assertEqual([(copy["svt_id"], copy["ts"]) for copy in history["unplaced"]], [(UNPLACED_FIVE, 900_000), (UNPLACED_FIVE, 0)])
        # nothing is lost and nothing is counted twice
        placed = sum(row["five"] for row in history["banners"])
        self.assertEqual((placed, len(history["unplaced"]), history["five"]), (3, 2, 5))
        self.assertEqual((history["account_pulls"], history["account_five"]), (356, 7))
        self.assertEqual(placed + len(history["unplaced"]), history["account_five"] - self.result["five_servants"])

    def test_exchanged_copies_never_enter_the_rate(self) -> None:
        # 100100: obtained twice per the 图鉴, summoned never
        self.assertEqual(self.row(self.history(), GSSR_BANNER)["up_total"], 1)
        self.assertNotIn(100100, [copy["svt_id"] for copy in self.history()["unplaced"]])

    def test_the_counter_dates_the_last_pickup(self) -> None:
        caster = self.row(self.history(), CASTORIA_BANNER)
        self.assertEqual((caster["last_up_pull"], caster["streak"]), (330 - 7, 7))
        # no counter row: the game dated nothing about this banner
        bag = self.row(self.history(), GSSR_BANNER)
        self.assertEqual((bag["last_up_pull"], bag["streak"]), (None, None))

    def test_essences_and_four_stars_are_lower_bounds_before_the_records(self) -> None:
        caster = self.row(self.history(), CASTORIA_BANNER)
        self.assertEqual((caster["four"], caster["four_exact"], caster["ce_five"], caster["ce_exact"]), (1, False, 1, False))

    def test_what_the_records_cover_is_exact(self) -> None:
        counts = [dict(entry, num=30) if entry["gacha_id"] == CASTORIA_BANNER else entry for entry in self.snapshot["gacha_counts"]]
        caster = self.row(self.history(dict(self.snapshot, gacha_counts=counts)), CASTORIA_BANNER)
        self.assertEqual((caster["pulls"], caster["five"], caster["five_total"]), (0, 0, 2))
        self.assertEqual((caster["four"], caster["four_exact"], caster["ce_five"], caster["ce_exact"]), (0, True, 0, True))

    def test_the_counter_completes_a_copy_whose_time_is_lost(self) -> None:
        # two more pickup ★5 before the records; the first card can only date one copy
        payload = restored_payload()
        next(row for row in payload["cache"]["replaced"]["userSvtCollection"] if row["svtId"] == 504500)["getNum"] = 5
        payload["cache"]["replaced"]["userGachaPickupCollateral"][0]["getNum"] = 5
        caster = self.row(self.history(self.parsed(payload)), CASTORIA_BANNER)
        self.assertEqual(
            [(copy["svt_id"], copy["ts"], copy["basis"]) for copy in caster["five_rows"]],
            [
                (504500, CASTER_FIRST_COPY, BASIS_CARD),
                (OFF_BANNER_FIVE, 1_515_000, BASIS_CARD),
                (504500, 0, BASIS_COUNTER),
                (504500, 0, BASIS_COUNTER),
            ],
        )

    def test_the_counter_never_invents_a_copy(self) -> None:
        payload = restored_payload()
        payload["cache"]["replaced"]["userGachaPickupCollateral"][0]["getNum"] = 9  # the 图鉴 only knows 3
        history = self.history(self.parsed(payload))
        caster = self.row(history, CASTORIA_BANNER)
        self.assertEqual((caster["five"], caster["counter_gap"], history["five"], history["unattributed"]), (2, 6, 5, 2))

    def test_a_first_copy_that_is_on_record_is_not_restored_again(self) -> None:
        # the first card arrived with the 6th recorded pull
        servants = [dict(entry, created_at=1_800_005) if entry["svt_id"] == 504500 else entry for entry in self.snapshot["servants"]]
        caster = self.row(self.history(dict(self.snapshot, servants=servants)), CASTORIA_BANNER)
        self.assertEqual([(copy["svt_id"], copy["ts"], copy["basis"]) for copy in caster["five_rows"]], [(OFF_BANNER_FIVE, 1_515_000, BASIS_CARD), (504500, 0, BASIS_COUNTER)])

    def test_a_banner_summoned_on_two_days(self) -> None:
        # only the first and the last sitting are dated; a card from the day between belongs to neither
        last = 1_500_000 + 3 * DAY
        counts = [
            {
                "gacha_id": CASTORIA_BANNER, "num": 330, "created_at": 1_500_000, "category": "pickup",
                "last_pull_at": last, "pickup_get": 3, "pickup_lose": 7,
            }
        ]
        servants = [
            dict(entry, created_at=1_500_000 + DAY) if entry["svt_id"] == 504500 else dict(entry, created_at=last - 60) if entry["svt_id"] == OFF_BANNER_FIVE else entry
            for entry in self.snapshot["servants"]
        ]
        history = self.history(dict(self.snapshot, gacha_counts=counts, servants=servants))
        caster = self.row(history, CASTORIA_BANNER)
        # the pickup ★5 is still the banner's: its counter says so, and the date is dropped
        self.assertEqual(
            [(copy["svt_id"], copy["ts"], copy["basis"]) for copy in caster["five_rows"]],
            [(OFF_BANNER_FIVE, last - 60, BASIS_CARD), (504500, 0, BASIS_COUNTER)],
        )
        # only this banner is on record in this account: the 福袋's copy belongs to no banner
        self.assertEqual(
            (caster["counter_gap"], [copy["svt_id"] for copy in history["unplaced"]]),
            (0, [500300, UNPLACED_FIVE, UNPLACED_FIVE]),
        )

    def test_a_pickup_counter_claims_a_copy_no_sitting_dates(self) -> None:
        # the card is dated before every counter the account still has: the banner that featured
        # the servant and counts a pickup ★5 is where it came from
        servants = [dict(entry, created_at=900_000) if entry["svt_id"] == 504500 else entry for entry in self.snapshot["servants"]]
        history = self.history(dict(self.snapshot, servants=servants))
        caster = self.row(history, CASTORIA_BANNER)
        self.assertEqual(
            [(copy["svt_id"], copy["ts"], copy["up"]) for copy in caster["five_rows"]],
            [(OFF_BANNER_FIVE, 1_515_000, False), (504500, 0, True)],
        )
        self.assertEqual(
            (caster["counter_gap"], history["unplaced"]),
            (0, [{"svt_id": UNPLACED_FIVE, "ts": 900_000}, {"svt_id": UNPLACED_FIVE, "ts": 0}]),
        )
        # without a counter the same card belongs to no banner, and its date is kept
        no_counter = [{key: value for key, value in entry.items() if key != "pickup_get"} for entry in self.snapshot["gacha_counts"]]
        bare = self.history(dict(self.snapshot, servants=servants, gacha_counts=no_counter))
        self.assertEqual(self.row(bare, CASTORIA_BANNER)["five"], 1)
        self.assertIn((504500, 900_000), [(copy["svt_id"], copy["ts"]) for copy in bare["unplaced"]])

    def test_windows_end_where_the_records_begin(self) -> None:
        # a card dated after the recorded pulls of its banner started was not an earlier summon
        servants = [dict(entry, created_at=1_800_100) if entry["svt_id"] == OFF_BANNER_FIVE else entry for entry in self.snapshot["servants"]]
        history = self.history(dict(self.snapshot, servants=servants))
        self.assertEqual(self.row(history, CASTORIA_BANNER)["five"], 1)
        self.assertIn((OFF_BANNER_FIVE, 1_800_100), [(copy["svt_id"], copy["ts"]) for copy in history["unplaced"]])


class PickupListTests(BannerHistoryCase):
    def data_without_pickup_lists(self, extra: dict | None = None) -> GameData:
        """The fixture's game data with no pickup list left on any banner, plus ``extra``."""
        raw = make_snapshot()
        for banner in raw["gachas"]:
            banner["feat"] = []
        if extra:
            raw["gachas"].append(extra)
        return GameData(raw)

    def test_the_title_names_the_pickup_when_the_game_data_does_not(self) -> None:
        payload = restored_payload()
        replaced = payload["cache"]["replaced"]
        data = self.data_without_pickup_lists({"id": TAMAMO_BANNER, "name": "新年 玉藻前推荐召唤", "type": "stone", "open": 1_300_000, "close": 1_480_000, "feat": []})
        replaced["userGacha"].append({"userId": USER_ID, "gachaId": TAMAMO_BANNER, "num": 20, "createdAt": 1_300_000})
        replaced["userSvt"] = [servant_card(6, 500300, 1, 1_300_100) if row["svtId"] == 500300 else row for row in replaced["userSvt"]]
        history = self.history(self.parsed(payload, data), data)
        # two ★5 share the name 玉藻前; only one came out of this banner
        tamamo = self.row(history, TAMAMO_BANNER)
        self.assertEqual((tamamo["pickup"], tamamo["pickup_inferred"], tamamo["up_five"]), ([500300], True, 1))
        # the Caster banner's title names 阿尔托莉雅·卡斯特 too: her copy is the pickup, 302000 is off-banner
        caster = self.row(history, CASTORIA_BANNER)
        self.assertEqual((caster["pickup"], caster["pickup_inferred"], caster["unknown_five"], caster["off_five"]), ([504500], True, 0, 1))
        self.assertEqual(caster["last_up_pull"], 330 - 7)
        # the 福袋's only ★5 is the one dated on the Tamamo banner
        self.assertEqual(self.row(history, GSSR_BANNER)["five"], 0)

    def test_the_title_tells_same_named_servants_apart_by_class(self) -> None:
        payload = restored_payload()
        replaced = payload["cache"]["replaced"]
        data = self.data_without_pickup_lists(
            {
                "id": BERSERKER_BANNER, "name": "「冠位戴冠战：Berserker」 阿尔托莉雅·卡斯特（狂战士）推荐召唤",
                "type": "stone", "open": 1_350_000, "close": 1_480_000, "feat": [],
            }
        )
        replaced["userGacha"].append({"userId": USER_ID, "gachaId": BERSERKER_BANNER, "num": 60, "createdAt": 1_400_000})
        replaced["userSvt"] = [
            servant_card(1, 504500, 3, 1_400_400) if row["svtId"] == 504500 else servant_card(4, UNPLACED_FIVE, 2, 1_400_500) if row["svtId"] == UNPLACED_FIVE else row
            for row in replaced["userSvt"]
        ]
        history = self.history(self.parsed(payload, data), data)
        berserker = self.row(history, BERSERKER_BANNER)
        self.assertEqual((berserker["pickup"], berserker["pickup_inferred"]), ([UNPLACED_FIVE], True))
        self.assertEqual([(copy["svt_id"], copy["up"]) for copy in berserker["five_rows"]], [(504500, False), (UNPLACED_FIVE, True)])
        # a 福袋's title names nobody: nothing is guessed
        bag = self.row(history, GSSR_BANNER)
        self.assertEqual((bag["pickup"], bag["unknown_five"]), ([], 1))

    def test_the_title_tells_same_named_servants_apart_by_english_class(self) -> None:
        payload = restored_payload()
        replaced = payload["cache"]["replaced"]
        data = self.data_without_pickup_lists(
            {
                "id": BERSERKER_BANNER, "name": "阿尔托莉雅·卡斯特（Berserker）推荐召唤",
                "type": "stone", "open": 1_350_000, "close": 1_480_000, "feat": [],
            }
        )
        replaced["userGacha"].append({"userId": USER_ID, "gachaId": BERSERKER_BANNER, "num": 60, "createdAt": 1_400_000})
        replaced["userSvt"] = [
            servant_card(1, 504500, 3, 1_400_400) if row["svtId"] == 504500 else servant_card(4, UNPLACED_FIVE, 2, 1_400_500) if row["svtId"] == UNPLACED_FIVE else row
            for row in replaced["userSvt"]
        ]
        history = self.history(self.parsed(payload, data), data)
        berserker = self.row(history, BERSERKER_BANNER)
        self.assertEqual((berserker["pickup"], berserker["pickup_inferred"]), ([UNPLACED_FIVE], True))


class SupplementBannerTests(BannerHistoryCase):
    def test_the_pickup_list_of_a_supplement_banner_names_up_and_off(self) -> None:
        payload = restored_payload()
        replaced = payload["cache"]["replaced"]
        # the supplement carries the pickup list, so the title does not have to be read
        tamamo = {"id": TAMAMO_BANNER, "name": "新年-玉藻前", "type": "stone", "open": 1_300_000, "close": 1_480_000, "feat": [500300], "src": "chaldea+mooncell"}
        data = GameData(merge_extra_banners(make_snapshot(), parse_extra_banners([tamamo])))
        replaced["userGacha"].append({"userId": USER_ID, "gachaId": TAMAMO_BANNER, "num": 20, "createdAt": 1_300_000})
        replaced["userSvt"] = [servant_card(6, 500300, 1, 1_300_100) if row["svtId"] == 500300 else row for row in replaced["userSvt"]]
        snapshot = self.parsed(payload, data)
        for entry in snapshot["gacha_counts"]:
            if entry["gacha_id"] == TAMAMO_BANNER:
                entry["category"] = GACHA_UNKNOWN  # what a sync stored before the data knew the banner
        row = self.row(self.history(snapshot, data), TAMAMO_BANNER)
        self.assertEqual((row["pickup"], row["pickup_inferred"], row["up_five"], row["unknown_five"]), ([500300], False, 1, 0))
        self.assertEqual(row["category"], GACHA_PICKUP)

    def filled(self, name: str, fill: dict, data: GameData | None = None) -> tuple[GameData, dict]:
        """``(game data, snapshot)`` with a list-less banner Atlas Academy has, completed by ``fill``."""
        payload = restored_payload()
        replaced = payload["cache"]["replaced"]
        raw = make_snapshot()
        raw["gachas"].append({"id": TAMAMO_BANNER, "name": name, "type": "stone", "open": 1_300_000, "close": 1_480_000, "feat": []})
        data = GameData(merge_extra_banners(raw, [], [fill]))
        replaced["userGacha"].append({"userId": USER_ID, "gachaId": TAMAMO_BANNER, "num": 20, "createdAt": 1_300_000})
        replaced["userSvt"] = [servant_card(6, 500300, 1, 1_300_100) if row["svtId"] == 500300 else row for row in replaced["userSvt"]]
        return data, self.parsed(payload, data)

    def test_a_daily_part_is_shown_by_its_mooncell_title_and_needs_no_list_to_be_a_pickup_banner(self) -> None:
        # a daily part of an event: Mooncell knows the event's title and that it is a pickup banner,
        # not which servant was on rate-up that day
        data, snapshot = self.filled("新年卡池0224", {"id": TAMAMO_BANNER, "pickup": True, "title": "新年2021推荐召唤"})
        row = self.row(self.history(snapshot, data), TAMAMO_BANNER)
        self.assertEqual((row["name"], row["category"]), ("新年2021推荐召唤", GACHA_PICKUP))
        self.assertEqual((row["pickup"], row["unknown_five"]), ([], 1), "nothing is guessed about who was on rate-up")
        self.assertEqual(data.banner_by_id(TAMAMO_BANNER).source, "atlas", "still one of Atlas Academy's banners")

    def test_the_game_own_name_still_names_the_pickup_under_a_mooncell_title(self) -> None:
        data, snapshot = self.filled("新年2021 玉藻前推荐召唤", {"id": TAMAMO_BANNER, "pickup": True, "title": "新年2021推荐召唤"})
        row = self.row(self.history(snapshot, data), TAMAMO_BANNER)
        self.assertEqual((row["name"], row["pickup"], row["pickup_inferred"], row["up_five"]), ("新年2021推荐召唤", [500300], True, 1))


class OlderAccountDataTests(BannerHistoryCase):
    def test_without_get_num_nothing_is_attributed(self) -> None:
        payload = restored_payload()
        for row in payload["cache"]["replaced"]["userSvtCollection"]:
            row.pop("getNum", None)
        history = self.history(self.parsed(payload))
        # 9 ever obtained per the 图鉴, 2 on record: exchanged copies cannot be told apart, so
        # nothing is attributed and all seven count as copies that belong to no banner
        self.assertEqual((history["five"], history["account_five"], history["unattributed"]), (7, 9, 7))
        self.assertEqual(sum(row["five"] for row in history["banners"]), 0)

    def test_without_any_total_the_stretch_cannot_be_drawn(self) -> None:
        payload = restored_payload()
        for row in payload["cache"]["replaced"]["userSvtCollection"]:
            row.pop("getNum", None)
            row["totalGetNum"] = 0
        history = self.history(self.parsed(payload))
        self.assertEqual((history["pulls"], history["five"], history["usable"]), (326, None, False))

    def test_account_data_from_before_the_counters(self) -> None:
        # no last summon time, no pickup counter, no craft essence dates: only card times are left
        snapshot = dict(self.snapshot, version=2)
        snapshot["gacha_counts"] = [
            {key: value for key, value in entry.items() if key not in ("last_pull_at", "pickup_get", "pickup_lose")}
            for entry in self.snapshot["gacha_counts"]
        ]
        snapshot["equips"] = [{key: value for key, value in entry.items() if key != "created_at"} for entry in self.snapshot["equips"]]
        # a card dated within a quarter of an hour of the banner's first summon
        snapshot["servants"] = [dict(entry, created_at=1_500_300) if entry["svt_id"] == 504500 else entry for entry in self.snapshot["servants"]]
        history = self.history(snapshot)
        self.assertTrue(history["stale"])
        caster = self.row(history, CASTORIA_BANNER)
        self.assertEqual([(copy["svt_id"], copy["ts"]) for copy in caster["five_rows"]], [(504500, 1_500_300)])
        # the later card lies outside that quarter of an hour and belongs to no banner any more
        self.assertIn((OFF_BANNER_FIVE, 1_515_000), [(copy["svt_id"], copy["ts"]) for copy in history["unplaced"]])
        self.assertEqual((caster["last_up_pull"], caster["streak"], caster["ce_five"], caster["four"]), (None, None, None, None))
        self.assertEqual((history["pulls"], history["five"], history["unattributed"]), (326, 5, 3))

    def test_a_dated_copy_joins_the_one_banner_that_rated_it_up(self) -> None:
        # earned two hours into a sitting the game did not date: outside every window, but the
        # servant was on rate-up in exactly one banner that was open at that moment
        undated = dict(self.snapshot, version=2)
        undated["gacha_counts"] = [
            {key: value for key, value in entry.items() if key not in ("last_pull_at", "pickup_get", "pickup_lose")}
            for entry in self.snapshot["gacha_counts"]
        ]
        cards = [dict(entry, created_at=1_530_000) if entry["svt_id"] == 504500 else entry for entry in self.snapshot["servants"]]
        history = self.history(dict(undated, servants=cards))
        caster = self.row(history, CASTORIA_BANNER)
        self.assertEqual(
            [(copy["svt_id"], copy["ts"], copy["up"], copy["basis"]) for copy in caster["five_rows"] if copy["svt_id"] == 504500],
            [(504500, 1_530_000, True, BASIS_RATE_UP)],
        )
        self.assertEqual((caster["up_five"], history["five"], history["unattributed"]), (1, 5, 3))
        # dated before any banner opened, it still belongs to none
        early = [dict(entry, created_at=1_400_000) if entry["svt_id"] == 504500 else entry for entry in self.snapshot["servants"]]
        self.assertIn((504500, 1_400_000), [(copy["svt_id"], copy["ts"]) for copy in self.history(dict(undated, servants=early))["unplaced"]])
        # a servant no banner rated up is not placed by its time alone
        self.assertIn((OFF_BANNER_FIVE, 1_515_000), [(copy["svt_id"], copy["ts"]) for copy in history["unplaced"]])

    def test_a_daily_banner_does_not_take_the_game_counter(self) -> None:
        # the game restarts a daily banner's count at 0:00; whether its counter does was not checked
        payload = restored_payload()
        replaced = payload["cache"]["replaced"]
        replaced["userGacha"].append({"userId": USER_ID, "gachaId": DAILY_BANNER, "num": 40, "createdAt": 1_520_000})
        replaced["userGachaPickupCollateral"].append(
            {"userId": USER_ID, "gachaPickupCollateralGroupId": 2, "type": 1, "rarity": 5, "stackLoseNum": 12, "getNum": 0, "createdAt": 1_520_000, "updatedAt": 1_521_000}
        )
        row = self.row(self.history(self.parsed(payload)), DAILY_BANNER)
        self.assertEqual((row["pickup_get"], row["pickup_lose"], row["last_up_pull"], row["streak"]), (0, None, None, None))

    def test_a_banner_that_gave_no_pickup_is_still_counted_by_the_game(self) -> None:
        payload = restored_payload()
        replaced = payload["cache"]["replaced"]
        replaced["userGacha"].append({"userId": USER_ID, "gachaId": WEEKLY_BANNER, "num": 40, "createdAt": 1_520_000})
        replaced["userGachaPickupCollateral"].append(
            {"userId": USER_ID, "gachaPickupCollateralGroupId": 2, "type": 1, "rarity": 5, "stackLoseNum": 40, "getNum": 0, "createdAt": 1_520_000, "updatedAt": 1_521_000}
        )
        row = self.row(self.history(self.parsed(payload)), WEEKLY_BANNER)
        # every one of its 40 summons came after its last pickup ★5, of which there was none
        self.assertEqual((row["streak"], row["last_up_pull"], row["guaranteed"]), (40, None, False))

    def test_a_pickup_at_the_330th_summon_was_the_guaranteed_one(self) -> None:
        payload = restored_payload()
        collateral = payload["cache"]["replaced"]["userGachaPickupCollateral"][0]
        collateral.update(stackLoseNum=0, getNum=1)
        caster = self.row(self.history(self.parsed(payload)), CASTORIA_BANNER)
        self.assertEqual((caster["last_up_pull"], caster["guaranteed"]), (330, True))
        collateral.update(stackLoseNum=7, getNum=1)
        caster = self.row(self.history(self.parsed(payload)), CASTORIA_BANNER)
        self.assertEqual((caster["last_up_pull"], caster["guaranteed"]), (323, False))

    def test_without_a_collection_or_summons(self) -> None:
        self.assertIsNone(banner_history([], None, self.data))
        self.assertIsNone(banner_history(self.result["records"], {}, self.data))
        self.assertIsNone(self.history(parse_toplogin(toplogin_payload(), self.data, now=SERVER_TIME)), "no 图鉴 in the response")
        friends = [entry for entry in self.snapshot["gacha_counts"] if entry["category"] == "friend"]
        self.assertIsNone(self.history(dict(self.snapshot, gacha_counts=friends)))


if __name__ == "__main__":
    unittest.main()
