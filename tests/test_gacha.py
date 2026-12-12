"""Unit tests for gacha record normalization, import parsers and export round trips."""

from __future__ import annotations

import json
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests.framework_stub import ensure_framework_stubs

ensure_framework_stubs()

from core.gacha import (  # noqa: E402
    KIND_EQUIP,
    KIND_OTHER,
    KIND_SERVANT,
    assign_occurrences,
    carries_positions,
    export_json,
    export_payload,
    extract_draw_history_rows,
    extract_draw_log_rows,
    match_banner,
    normalize_record,
    parse_import_payload,
    parse_kind,
    parse_rarity,
    parse_record_lines,
    parse_timestamp,
    record_dedup_key,
    resolve_item,
    summarize_import,
)
from core.gamedata import GameData  # noqa: E402
from tests.fixtures import (  # noqa: E402
    CASTORIA_BANNER,
    FILLER_CE,
    HAKUNO_BANNER,
    OPEN_EARLY,
    make_snapshot,
)

BJT = timezone(timedelta(hours=8))
NOW = int(datetime(2026, 11, 25, 0, 0, tzinfo=BJT).timestamp())
PULL_TS = int(datetime(2026, 11, 24, 21, 30, tzinfo=BJT).timestamp())


def make_data() -> GameData:
    return GameData(make_snapshot())


class TimestampTests(unittest.TestCase):
    def test_epoch_numbers_in_various_units(self) -> None:
        self.assertEqual(parse_timestamp(PULL_TS, now=NOW), (PULL_TS, True))
        self.assertEqual(parse_timestamp(PULL_TS * 1000, now=NOW), (PULL_TS, True))
        self.assertEqual(parse_timestamp(PULL_TS * 1_000_000, now=NOW), (PULL_TS, True))
        self.assertEqual(parse_timestamp(str(PULL_TS * 1000), now=NOW), (PULL_TS, True))
        self.assertEqual(parse_timestamp(0, now=NOW), (NOW, False))

    def test_hand_written_dates_use_beijing_time(self) -> None:
        for text in ("2026-11-24 21:30:00", "2026/11/24 21:30", "2026年11月24日 21:30", "2026-11-24T21:30", "20261124 21:30"):
            with self.subTest(text=text):
                self.assertEqual(parse_timestamp(text, now=NOW), (PULL_TS, True))
        self.assertEqual(parse_timestamp("20261124", now=NOW), (int(datetime(2026, 11, 24, 12, tzinfo=BJT).timestamp()), False))

    def test_day_only_is_marked_inexact(self) -> None:
        stamp, exact = parse_timestamp("2026-11-24", now=NOW)
        self.assertEqual(stamp, int(datetime(2026, 11, 24, 12, tzinfo=BJT).timestamp()))
        self.assertFalse(exact)

    def test_short_date_takes_year_from_now_and_rolls_back(self) -> None:
        self.assertEqual(parse_timestamp("11-24 21:30", now=NOW), (PULL_TS, True))
        future = int(datetime(2026, 1, 5, tzinfo=BJT).timestamp())
        rolled, exact = parse_timestamp("11-24 21:30", now=future)
        self.assertEqual(rolled, int(datetime(2025, 11, 24, 21, 30, tzinfo=BJT).timestamp()))
        self.assertTrue(exact)

    def test_iso_with_zone_and_invalid_values(self) -> None:
        self.assertEqual(parse_timestamp("2026-11-24T13:30:00Z", now=NOW), (PULL_TS, True))
        self.assertEqual(parse_timestamp("2026-11-24T21:30:00+08:00", now=NOW), (PULL_TS, True))
        for bad in ("", None, "abc", True, [], "2026-13-45"):
            with self.subTest(bad=bad):
                self.assertEqual(parse_timestamp(bad, now=NOW, default=7), (7, False))

    def test_custom_zone_offset(self) -> None:
        stamp, _ = parse_timestamp("2026-11-24 21:30", now=NOW, tz_offset=9)
        self.assertEqual(stamp, PULL_TS - 3600)


class ScalarParsingTests(unittest.TestCase):
    def test_parse_rarity(self) -> None:
        cases = {5: 5, "5": 5, "★5": 5, "★★★★★": 5, "5星": 5, "SSR": 5, "sr": 4, "R": 3, "UC": 2, "C": 1, "三星": 3, 3.0: 3}
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(parse_rarity(raw), expected)
        for raw in (None, "", "abc", 7, -1, "caster", True):
            with self.subTest(raw=raw):
                self.assertIsNone(parse_rarity(raw))

    def test_parse_kind(self) -> None:
        self.assertEqual(parse_kind("servant"), KIND_SERVANT)
        self.assertEqual(parse_kind("CE"), KIND_EQUIP)
        self.assertEqual(parse_kind("礼装"), KIND_EQUIP)
        self.assertEqual(parse_kind("英灵"), KIND_SERVANT)
        self.assertEqual(parse_kind(""), "")
        self.assertEqual(parse_kind(None), "")


class ResolveItemTests(unittest.TestCase):
    def setUp(self) -> None:
        self.data = make_data()

    def test_resolve_by_svt_id(self) -> None:
        castoria = resolve_item(self.data, svt_id=504500)
        self.assertTrue(castoria.matched)
        self.assertEqual((castoria.kind, castoria.rarity, castoria.class_name), (KIND_SERVANT, 5, "caster"))
        self.assertTrue(castoria.face.endswith("f_5045000.png"))
        mirror = resolve_item(self.data, svt_id=9400340)
        self.assertEqual((mirror.kind, mirror.name, mirror.rarity), (KIND_EQUIP, "万华镜", 5))
        enemy = resolve_item(self.data, svt_id=9935400)
        self.assertFalse(enemy.matched)
        self.assertEqual(enemy.kind, KIND_OTHER)

    def test_resolve_by_name_with_class(self) -> None:
        lancer = resolve_item(self.data, name="玉藻前〔Lancer〕")
        self.assertEqual(lancer.svt_id, 302400)
        caster = resolve_item(self.data, name="玉藻前", class_name="魔术师")
        self.assertEqual(caster.svt_id, 500300)
        self.assertEqual(resolve_item(self.data, name="库·丘林").matched, False)
        self.assertEqual(resolve_item(self.data, name="吉尔·德·雷").rarity, 3)

    def test_shared_name_resolved_by_open_banner(self) -> None:
        at_banner = resolve_item(self.data, name="阿尔托莉雅·卡斯特", ts=OPEN_EARLY)
        self.assertEqual(at_banner.svt_id, 504500)
        self.assertTrue(at_banner.matched)
        elsewhere = resolve_item(self.data, name="阿尔托莉雅·卡斯特", ts=5)
        self.assertFalse(elsewhere.matched)
        self.assertEqual(elsewhere.kind, KIND_SERVANT)
        self.assertEqual(elsewhere.name, "阿尔托莉雅·卡斯特")

    def test_rarity_hint_and_unknown_items(self) -> None:
        wrong_rarity = resolve_item(self.data, name="阿尔托莉雅·潘德拉贡", rarity=4)
        self.assertFalse(wrong_rarity.matched)
        self.assertEqual(wrong_rarity.rarity, 4)
        unknown = resolve_item(self.data, name="不存在的礼装", rarity=5)
        self.assertEqual((unknown.kind, unknown.rarity, unknown.matched), (KIND_OTHER, 5, False))
        self.assertEqual(resolve_item(self.data, name="万华镜", rarity=5).svt_id, 9400340)
        self.assertEqual(resolve_item(self.data, name="万华镜", kind=KIND_SERVANT).matched, False)
        real_name = resolve_item(self.data, name="卫宫〔Assassin〕", rarity=4)
        self.assertEqual((real_name.matched, real_name.svt_id, real_name.class_name), (True, 609900, "assassin"))


class NormalizeRecordTests(unittest.TestCase):
    def setUp(self) -> None:
        self.data = make_data()

    def test_camel_case_aliases_and_inferred_rarity(self) -> None:
        record = normalize_record(
            {"svtId": 504500, "isNew": True, "createdAt": PULL_TS * 1000}, self.data, now=NOW, banner_id=CASTORIA_BANNER
        )
        self.assertEqual(
            {key: record[key] for key in ("ts", "name", "rarity", "kind", "svt_id", "class_name", "banner_id", "is_new", "time_exact")},
            {"ts": PULL_TS, "name": "阿尔托莉雅·卡斯特〔Caster〕", "rarity": 5, "kind": KIND_SERVANT, "svt_id": 504500, "class_name": "caster", "banner_id": CASTORIA_BANNER, "is_new": True, "time_exact": True},
        )

    def test_missing_name_and_id_is_rejected(self) -> None:
        self.assertIsNone(normalize_record({"rarity": 5}, self.data, now=NOW))
        self.assertIsNone(normalize_record({"name": "  "}, self.data, now=NOW))

    def test_missing_time_defaults_to_now_and_flags_inexact(self) -> None:
        record = normalize_record({"name": "万华镜", "is_new": "1"}, self.data, now=NOW)
        self.assertEqual((record["ts"], record["time_exact"], record["is_new"]), (NOW, False, True))
        self.assertIsNone(normalize_record({"name": "万华镜"}, self.data, now=NOW)["is_new"])

    def test_occurrence_index_distinguishes_identical_pulls(self) -> None:
        base = {"ts": PULL_TS, "name": "万华镜", "rarity": 5, "kind": KIND_EQUIP, "svt_id": 9400340}
        pair = assign_occurrences([dict(base), dict(base)])
        self.assertEqual([record["n"] for record in pair], [0, 1])
        self.assertNotEqual(record_dedup_key(pair[0]), record_dedup_key(pair[1]))
        again = assign_occurrences([dict(base), dict(base)])
        self.assertEqual(
            sorted(record_dedup_key(r) for r in again), sorted(record_dedup_key(r) for r in pair)
        )


class TextImportTests(unittest.TestCase):
    def setUp(self) -> None:
        self.data = make_data()

    def test_repeated_lines_obey_expanded_record_limit(self) -> None:
        with patch("core.gacha.MAX_IMPORT_RECORDS", 3):
            for result in (
                parse_record_lines("万华镜 x10", self.data, now=1),
                parse_import_payload(["万华镜 x2", "万华镜 x10"], self.data, now=1),
            ):
                self.assertEqual(len(result.records), 3)
                self.assertEqual(result.untimed, 3)
                self.assertIn("截断", result.errors[0])

    def test_sticky_time_and_banner_with_counts(self) -> None:
        text = "\n".join(
            [
                "# 今天的水",
                "```",
                "2026-11-24 21:30 @5001",
                "★5 阿尔托莉雅·卡斯特",
                "5星 万华镜",
                "★4 岸波白野 x2",
                "★3 顽强",
                "```",
            ]
        )
        result = parse_record_lines(text, self.data, now=NOW)
        self.assertEqual(result.errors, [])
        self.assertEqual(len(result.records), 5)
        self.assertEqual({record["ts"] for record in result.records}, {PULL_TS})
        self.assertEqual({record["banner_id"] for record in result.records}, {CASTORIA_BANNER})
        self.assertEqual([record["svt_id"] for record in result.records], [504500, 9400340, 2300700, 2300700, 9400010])
        self.assertEqual(result.records[-1]["rarity"], 1)
        self.assertEqual(result.unresolved, 0)
        self.assertEqual(result.untimed, 0)

    def test_new_timestamp_resets_sticky_time(self) -> None:
        result = parse_record_lines(
            "2026-11-24 21:30 ★5 万华镜\n11-25 08:00 ★5 万华镜", self.data, now=NOW
        )
        later = int(datetime(2026, 11, 25, 8, 0, tzinfo=BJT).timestamp())
        self.assertEqual([record["ts"] for record in result.records], [PULL_TS, later])

    def test_untimed_lines_use_import_time(self) -> None:
        result = parse_record_lines("★★★★★「万华镜」\nSSR 顽强", self.data, now=NOW)
        self.assertEqual(len(result.records), 2)
        self.assertEqual(result.untimed, 2)
        self.assertEqual({record["ts"] for record in result.records}, {NOW})
        self.assertFalse(any(record["time_exact"] for record in result.records))
        self.assertEqual(result.records[0]["svt_id"], 9400340)
        self.assertEqual(result.records[1]["svt_id"], 9400010)
        self.assertEqual(result.records[1]["rarity"], 1)

    def test_class_kind_and_new_markers(self) -> None:
        lancer = parse_record_lines("2026-11-24 21:30 ★5 [Lancer] 玉藻前 new", self.data, now=NOW).records[0]
        self.assertEqual((lancer["svt_id"], lancer["is_new"]), (302400, True))
        ce = parse_record_lines("2026-11-24 21:30 礼装 3星 顽强", self.data, now=NOW).records[0]
        self.assertEqual((ce["kind"], ce["svt_id"]), (KIND_EQUIP, 9400010))
        servant = parse_record_lines("2026-11-24 21:30 从者 5星 玉藻前〔Lancer〕", self.data, now=NOW).records[0]
        self.assertEqual(servant["svt_id"], 302400)

    def test_unresolvable_name_is_kept_and_counted(self) -> None:
        result = parse_record_lines("2026-11-24 21:30 ★5 不存在的从者", self.data, now=NOW)
        self.assertEqual(len(result.records), 1)
        self.assertEqual(result.unresolved, 1)
        self.assertEqual(result.records[0]["name"], "不存在的从者")

    def test_empty_input_reports_error(self) -> None:
        result = parse_record_lines("   \n# 只有注释", self.data, now=NOW)
        self.assertEqual(result.records, [])
        self.assertEqual(result.errors, ["没有可解析的记录行。"])


class JsonImportTests(unittest.TestCase):
    def setUp(self) -> None:
        self.data = make_data()

    def test_list_with_alias_keys(self) -> None:
        result = parse_import_payload(
            [
                {"svtId": 504500, "rarity": 5, "isNew": True, "createdAt": PULL_TS * 1000},
                {"itemId": 9400340, "star": 5, "type": "ce", "time": PULL_TS},
            ],
            self.data,
            now=NOW,
        )
        self.assertEqual([record["svt_id"] for record in result.records], [504500, 9400340])
        self.assertEqual(result.errors, [])

    def test_wrapper_keys_and_single_record(self) -> None:
        wrapped = parse_import_payload({"data": [{"name": "万华镜", "ts": PULL_TS}]}, self.data, now=NOW)
        self.assertEqual(len(wrapped.records), 1)
        single = parse_import_payload({"name": "万华镜", "ts": PULL_TS}, self.data, now=NOW)
        self.assertEqual(single.records[0]["svt_id"], 9400340)

    def test_nested_groups_inherit_banner_and_time(self) -> None:
        result = parse_import_payload(
            {
                "records": [
                    {
                        "gachaId": CASTORIA_BANNER,
                        "time": PULL_TS,
                        "items": [{"svtId": 504500, "rarity": 5}, {"name": "万华镜", "bannerId": HAKUNO_BANNER}],
                    }
                ]
            },
            self.data,
            now=NOW,
        )
        self.assertEqual([record["banner_id"] for record in result.records], [CASTORIA_BANNER, HAKUNO_BANNER])
        self.assertEqual({record["ts"] for record in result.records}, {PULL_TS})

    def test_string_entries_are_parsed_as_lines(self) -> None:
        result = parse_import_payload(["2026-11-24 21:30 ★5 万华镜", "  ", "不存在的从者"], self.data, now=NOW)
        self.assertEqual([record["svt_id"] for record in result.records], [9400340, 0])
        self.assertEqual(result.unresolved, 1)

    def test_invalid_entries_are_skipped(self) -> None:
        result = parse_import_payload([{"rarity": 5}, 42, None, {"name": "万华镜"}], self.data, now=NOW)
        self.assertEqual(len(result.records), 1)
        self.assertEqual(result.skipped, 3)
        self.assertEqual(len(result.errors), 3)
        self.assertEqual(parse_import_payload("nope", self.data, now=NOW).errors, ["没有找到抽卡记录。"])
        self.assertEqual(parse_import_payload({"foo": 1}, self.data, now=NOW).errors, ["没有找到抽卡记录。"])

    def test_export_round_trip_keeps_dedup_keys(self) -> None:
        original = parse_record_lines(
            "2026-11-24 21:30 @5001\n★5 阿尔托莉雅·卡斯特\n★5 万华镜 x2\n★3 顽强",
            self.data,
            now=NOW,
        ).records
        account = {"name": "国服主号", "region": "cn", "uid": "123"}
        payload = export_payload(account, original, exported_at=NOW)
        self.assertEqual(payload["format"], "astrbot_plugin_chaldea.gacha")
        self.assertEqual(payload["account"]["uid"], "123")
        again = parse_import_payload(json.loads(export_json(account, original, exported_at=NOW)), self.data, now=NOW + 500)
        self.assertEqual(again.errors, [])
        self.assertEqual(
            sorted(record_dedup_key(r) for r in again.records),
            sorted(record_dedup_key(r) for r in original),
        )
        self.assertEqual(again.untimed, 0)

    def test_export_round_trip_preserves_estimated_timestamps(self) -> None:
        parsed = parse_record_lines("万华镜\n2026-11-23 顽强\n★5 万华镜", self.data, now=NOW)
        again = parse_import_payload(export_payload(None, parsed.records), self.data, now=NOW + 100)
        self.assertEqual(again.untimed, 3)
        self.assertEqual([r["ts"] for r in again.records], [r["ts"] for r in parsed.records])


def draw_log_payload() -> dict:
    """A login / gacha-history response carrying the game's per-pull ``userGachaDrawLog`` table."""
    return {
        "response": [{"nid": "gacha_draw_history", "resCode": "00"}],
        "cache": {
            "serverTime": PULL_TS,
            "replaced": {
                "userGachaDrawLog": [
                    {"gachaId": 9001, "idx": 0, "drawAt": PULL_TS, "svtId": 102200, "rarity": 3},
                    {"gachaId": CASTORIA_BANNER, "idx": 2, "drawAt": PULL_TS, "svtId": 504500, "rarity": 5, "isNew": 1},
                    {"gachaId": CASTORIA_BANNER, "idx": 0, "drawAt": PULL_TS, "svtId": FILLER_CE, "rarity": 3},
                    {"gachaId": CASTORIA_BANNER, "idx": 1, "drawAt": PULL_TS, "svtId": FILLER_CE, "rarity": 3},
                ]
            },
        },
    }


class DrawLogImportTests(unittest.TestCase):
    def setUp(self) -> None:
        self.data = make_data()

    def test_extract_draw_log_rows_sorts_by_time_and_position(self) -> None:
        rows = extract_draw_log_rows(draw_log_payload())
        self.assertEqual([(row["gachaId"], row["idx"]) for row in rows], [(9001, 0), (CASTORIA_BANNER, 0), (CASTORIA_BANNER, 1), (CASTORIA_BANNER, 2)])
        self.assertIsNone(extract_draw_log_rows({"cache": {"replaced": {"userSvt": []}}}))
        self.assertIsNone(extract_draw_log_rows([1, 2]))
        self.assertEqual(len(extract_draw_log_rows({"updated": {"userGachaDrawLog": [{"idx": 3, "drawAt": 5}, "junk"]}})), 1)

    def test_import_draw_log_with_banner_time_and_position(self) -> None:
        result = parse_import_payload(draw_log_payload(), self.data, now=NOW)
        self.assertEqual(result.errors, [])
        self.assertEqual(len(result.records), 3, "friend-point summons are not counted")
        self.assertEqual(result.friend_point, 1)
        self.assertEqual({record["banner_id"] for record in result.records}, {CASTORIA_BANNER})
        # n is each card's position in the summon (idx 0, 1, 2 of the log)
        self.assertEqual([record["n"] for record in result.records], [0, 1, 2])
        self.assertEqual([record["svt_id"] for record in result.records], [FILLER_CE, FILLER_CE, 504500])
        self.assertTrue(all(record["ts"] == PULL_TS and record["time_exact"] for record in result.records))
        self.assertEqual(result.records[2]["is_new"], True)
        self.assertEqual(result.records[2]["source"], "json:drawlog")
        text = summarize_import(result, added=3, total=3)
        self.assertIn("另有 1 条友情点召唤记录未计入", text)

    def test_unknown_item_field_name_is_still_recognised(self) -> None:
        rows = [
            {"gachaId": CASTORIA_BANNER, "idx": 0, "drawAt": PULL_TS, "servantObjectId": 504500, "rarity": 5},
            {"gachaId": CASTORIA_BANNER, "idx": 1, "drawAt": PULL_TS, "someCardRef": FILLER_CE, "userSvtId": 777},
        ]
        result = parse_import_payload({"cache": {"replaced": {"userGachaDrawLog": rows}}}, self.data, now=NOW)
        self.assertEqual([(record["svt_id"], record["rarity"]) for record in result.records], [(504500, 5), (FILLER_CE, 3)])
        self.assertEqual(result.skipped, 0)

    def test_summon_log_without_results_explains_what_to_capture(self) -> None:
        # the game's summon log only records when a summon happened
        payload = {"cache": {"replaced": {"userGachaDrawLog": [
            {"gachaId": CASTORIA_BANNER, "idx": 0, "drawAt": PULL_TS},
            {"gachaId": CASTORIA_BANNER, "idx": 1, "drawAt": PULL_TS},
        ]}}}
        result = parse_import_payload(payload, self.data, now=NOW)
        self.assertEqual((len(result.records), result.skipped), (0, 2))
        self.assertEqual(len(result.errors), 1)
        self.assertIn("没有抽到的内容", result.errors[0])
        self.assertIn("userGachaDrawHistory", result.errors[0])


def draw_history_payload() -> dict:
    """The in-game 召唤履历 as returned by the ``gacha/drawHistory`` request."""
    return {
        "response": [{"nid": "gacha_draw_history", "resCode": "00"}],
        "cache": {
            "serverTime": PULL_TS + 60,
            "replaced": {
                "userGachaDrawHistory": [
                    {"userId": 1, "gachaId": CASTORIA_BANNER, "giftType": 2, "objectId": FILLER_CE, "num": 3, "createdAt": PULL_TS},
                    {"userId": 1, "gachaId": 9001, "giftType": 1, "objectId": 102200, "num": 1, "createdAt": PULL_TS},
                    {"userId": 1, "gachaId": CASTORIA_BANNER, "giftType": 1, "objectId": 504500, "num": 1, "createdAt": PULL_TS},
                ]
            },
        },
    }


class DrawHistoryImportTests(unittest.TestCase):
    def setUp(self) -> None:
        self.data = make_data()

    def test_extract_history_rows(self) -> None:
        self.assertIsNone(extract_draw_history_rows({"cache": {"replaced": {"userGachaDrawLog": []}}}))
        self.assertIsNone(extract_draw_history_rows("x"))
        rows = extract_draw_history_rows(draw_history_payload())
        self.assertEqual([row["objectId"] for row in rows], [FILLER_CE, 102200, 504500])
        unsorted = {"cache": {"updated": {"userGachaDrawHistory": [
            {"objectId": 504500, "createdAt": 20}, {"objectId": FILLER_CE, "createdAt": 10}, "junk",
        ]}}}
        self.assertEqual([row["createdAt"] for row in extract_draw_history_rows(unsorted)], [10, 20])

    def test_rows_expand_into_records_on_their_banner(self) -> None:
        result = parse_import_payload(draw_history_payload(), self.data, now=NOW)
        self.assertEqual(result.errors, [])
        self.assertEqual(len(result.records), 4, "num copies become that many records")
        self.assertEqual({record["banner_id"] for record in result.records}, {CASTORIA_BANNER})
        self.assertEqual([(record["svt_id"], record["n"]) for record in result.records], [(FILLER_CE, 0), (FILLER_CE, 1), (FILLER_CE, 2), (504500, 3)])
        self.assertTrue(all(record["ts"] == PULL_TS and record["time_exact"] for record in result.records))
        self.assertEqual((result.records[3]["name"], result.records[3]["rarity"], result.records[0]["rarity"]), ("阿尔托莉雅·卡斯特〔Caster〕", 5, 3))
        self.assertEqual(result.records[0]["source"], "json:history")
        self.assertEqual(result.friend_point, 1)
        self.assertEqual((result.skipped, result.unresolved), (0, 0))

    def test_bonus_rows_that_are_not_cards_are_skipped_and_copies_are_clamped(self) -> None:
        payload = draw_history_payload()
        payload["cache"]["replaced"]["userGachaDrawHistory"] = [
            {"gachaId": CASTORIA_BANNER, "giftType": 2, "objectId": 6501, "num": 1, "createdAt": PULL_TS},
            {"gachaId": CASTORIA_BANNER, "giftType": 1, "objectId": 504500, "num": 0, "createdAt": PULL_TS},
            {"gachaId": CASTORIA_BANNER, "giftType": 1, "objectId": 100100, "num": "x", "createdAt": PULL_TS},
            {"gachaId": CASTORIA_BANNER, "giftType": 2, "objectId": None, "num": 2, "createdAt": PULL_TS},
            {"gachaId": CASTORIA_BANNER, "giftType": 2, "objectId": FILLER_CE, "num": 10_000, "createdAt": PULL_TS},
        ]
        result = parse_import_payload(payload, self.data, now=NOW)
        self.assertEqual([(record["svt_id"], record["n"]) for record in result.records][:3], [(504500, 0), (100100, 1), (FILLER_CE, 2)])
        self.assertEqual(len([r for r in result.records if r["svt_id"] == FILLER_CE]), 200)
        self.assertEqual(result.errors, [])
        self.assertEqual(result.skipped, 2)

    def test_unknown_object_ids_are_kept_as_unresolved_records(self) -> None:
        # a servant too new for the local game data must not be dropped silently
        payload = {"cache": {"replaced": {"userGachaDrawHistory": [
            {"gachaId": CASTORIA_BANNER, "giftType": 1, "objectId": 5099999, "num": 2, "createdAt": PULL_TS},
        ]}}}
        result = parse_import_payload(payload, self.data, now=NOW)
        self.assertEqual([(record["kind"], record["svt_id"], record["banner_id"]) for record in result.records], [("other", 5099999, CASTORIA_BANNER)] * 2)
        self.assertEqual(result.unresolved, 2)

    def test_history_table_wins_over_the_summon_log_and_round_trips(self) -> None:
        payload = draw_history_payload()
        payload["cache"]["replaced"]["userGachaDrawLog"] = [{"gachaId": CASTORIA_BANNER, "idx": 0, "drawAt": PULL_TS, "svtId": 302400}]
        result = parse_import_payload(payload, self.data, now=NOW)
        self.assertEqual(len(result.records), 4)
        again = parse_import_payload(export_payload(None, result.records), self.data, now=NOW + 5)
        self.assertEqual(sorted(record_dedup_key(r) for r in again.records), sorted(record_dedup_key(r) for r in result.records))


class HelperTests(unittest.TestCase):
    def setUp(self) -> None:
        self.data = make_data()

    def test_match_banner(self) -> None:
        self.assertEqual(match_banner(self.data, "5001"), CASTORIA_BANNER)
        self.assertEqual(match_banner(self.data, "限时 岸波白野推荐召唤"), HAKUNO_BANNER)
        self.assertEqual(match_banner(self.data, "岸波白野"), HAKUNO_BANNER)
        self.assertEqual(match_banner(self.data, ""), 0)
        self.assertEqual(match_banner(self.data, "召唤"), 0)

    def test_summarize_import(self) -> None:
        from core.gacha import ImportResult

        result = ImportResult(records=[{"svt_id": 1}, {"svt_id": 0}], unresolved=1, untimed=1, skipped=1, errors=["第 3 行无法识别"])
        text = summarize_import(result, added=2, total=10)
        self.assertIn("新增 2 条（当前共 10 条）", text)
        self.assertIn("1 条未能匹配", text)
        self.assertIn("1 条缺少精确时间", text)
        self.assertIn("· 第 3 行无法识别", text)
        self.assertIn("没有新增记录", summarize_import(result, added=0, total=10))



class SessionOrderTests(unittest.TestCase):
    """The cards of one summon share a timestamp; ``n`` is what keeps them in draw order."""

    def setUp(self) -> None:
        self.data = make_data()

    @staticmethod
    def row(idx, object_id, created_at=PULL_TS, gacha_id=CASTORIA_BANNER, num=1) -> dict:
        return {
            "userId": 1,
            "gachaId": gacha_id,
            "userGachaHistoryId": 7,
            "idx": idx,
            "giftType": 1,
            "objectId": object_id,
            "num": num,
            "createdAt": created_at,
        }

    def test_history_rows_follow_the_games_idx_inside_one_summon(self) -> None:
        shuffled = {"cache": {"replaced": {"userGachaDrawHistory": [
            self.row(3, 504500), self.row(1, FILLER_CE), "junk", self.row(2, 102200), self.row(0, 9400340),
        ]}}}
        rows = extract_draw_history_rows(shuffled)
        self.assertEqual([row["objectId"] for row in rows], [9400340, FILLER_CE, 102200, 504500])

        # summons stay chronological whatever idx does: restarting per summon or running on
        running = {"cache": {"replaced": {"userGachaDrawHistory": [
            self.row(11, 504500, PULL_TS + 90), self.row(0, 9400340, PULL_TS + 90),
            self.row(5, 102200, PULL_TS + 30), self.row(6, FILLER_CE),
        ]}}}
        self.assertEqual(
            [(row["createdAt"], row["idx"]) for row in extract_draw_history_rows(running)],
            [(PULL_TS, 6), (PULL_TS + 30, 5), (PULL_TS + 90, 0), (PULL_TS + 90, 11)],
        )
        self.assertEqual(
            [row["objectId"] for row in extract_draw_history_rows(draw_history_payload())],
            [FILLER_CE, 102200, 504500],
            "rows without idx keep the order the server sent",
        )

    def test_positions_follow_draw_order_and_copies_stay_in_place(self) -> None:
        payload = {"cache": {"replaced": {"userGachaDrawHistory": [
            self.row(1, 504500),
            self.row(0, FILLER_CE, num=2),
            self.row(2, 102200),
        ]}}}
        payload["cache"]["replaced"]["userGachaDrawHistory"][0]["gachaExtraGiftBonusType"] = 3
        payload["cache"]["replaced"]["userGachaDrawHistory"][2]["idx"] = "12"
        result = parse_import_payload(payload, self.data, now=NOW)
        self.assertEqual(
            [(record["svt_id"], record["n"]) for record in result.records],
            [(FILLER_CE, 0), (FILLER_CE, 1), (504500, 2), (102200, 3)],
        )
        # the game's own row fields travel with the record (not shown anywhere, kept for checks)
        self.assertEqual(
            [record.get("row") for record in result.records],
            [
                {"idx": 0, "session": 7},
                {"idx": 0, "session": 7},
                {"idx": 1, "session": 7, "bonus": 3},
                {"idx": "12", "session": 7},
            ],
        )
        # whatever order the rows arrive in, the cards get the same keys
        payload["cache"]["replaced"]["userGachaDrawHistory"].reverse()
        again = parse_import_payload(payload, self.data, now=NOW)
        self.assertEqual(
            [record_dedup_key(record) for record in again.records],
            [record_dedup_key(record) for record in result.records],
        )

    def test_raw_row_fields_are_kept_only_when_usable(self) -> None:
        rows = [
            {**self.row(0, 504500), "idx": None, "userGachaHistoryId": True, "gachaExtraGiftBonusType": 0},
            {**self.row(1, FILLER_CE), "idx": 1.5, "userGachaHistoryId": "x" * 99},
            {**self.row(2, 102200), "gachaExtraGiftResultType": 2, "userGachaHistoryId": 1795570000123456},
        ]
        result = parse_import_payload({"cache": {"replaced": {"userGachaDrawHistory": rows}}}, self.data, now=NOW)
        # None / bool / float / overlong values are dropped; plain numbers are kept as they came
        self.assertEqual(
            [record.get("row") for record in result.records],
            [{"bonus": 0}, None, {"idx": 2, "session": 1795570000123456, "bonusResult": 2}],
        )
        self.assertEqual([record["svt_id"] for record in result.records], [504500, FILLER_CE, 102200])
        # rows without any of these fields leave no "row" behind at all
        plain = parse_import_payload(draw_history_payload(), self.data, now=NOW)
        self.assertTrue(all("row" not in record for record in plain.records))

    def test_positions_are_numbered_per_summon_and_per_banner(self) -> None:
        base = {"ts": 100, "kind": KIND_EQUIP, "rarity": 3, "svt_id": FILLER_CE, "banner_id": CASTORIA_BANNER}
        first = assign_occurrences([dict(base, svt_id=index) for index in range(11)])
        second = assign_occurrences([dict(base, svt_id=index, ts=130) for index in range(11)])
        other_banner = assign_occurrences([dict(base, svt_id=index, banner_id=HAKUNO_BANNER) for index in range(2)])
        self.assertEqual([record["n"] for record in first], list(range(11)))
        self.assertEqual([record["n"] for record in second], list(range(11)), "positions restart with the next summon")
        self.assertEqual([record["n"] for record in other_banner], [0, 1], "positions are counted per banner")

        # typed lines: the order they are written in
        typed = parse_record_lines("2026-11-24 21:30\n★3 测试礼装 x2\n★1 顽强\n★5 万华镜", self.data, now=NOW)
        self.assertEqual([(record["rarity"], record["n"]) for record in typed.records], [(3, 0), (3, 1), (1, 2), (5, 3)])

    def test_carries_positions_tells_real_order_from_the_legacy_layout(self) -> None:
        # before positions were kept, n only told repeated copies of one item apart
        legacy = [{"ts": 1, "n": 0}, {"ts": 1, "n": 0}, {"ts": 1, "n": 0}, {"ts": 1, "n": 1}]
        self.assertEqual(carries_positions(legacy), set(), "written before positions were kept")

        real = [{"ts": 1, "n": 2}, {"ts": 2, "n": 0}, {"ts": 1, "n": 0}, {"ts": 1, "n": 1}]
        self.assertEqual(carries_positions(real), {id(record) for record in real if record["ts"] == 1}, "0, 1, 2 in any input order")
        self.assertEqual(carries_positions([{"ts": 1, "n": 0}]), set(), "a single summon has no order to protect")
        self.assertEqual(carries_positions([{"ts": 1, "n": 1}, {"ts": 1, "n": 2}]), set(), "part of a multi only")
        self.assertEqual(carries_positions([{"ts": 1, "n": 0}, {"ts": 1, "n": "x"}]), set())
        self.assertEqual(carries_positions([]), set())


if __name__ == "__main__":
    unittest.main()
