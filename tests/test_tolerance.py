# -*- coding: utf-8 -*-
"""Unit tests for time/duration format fault tolerance and core engine bug fixes."""
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

import repair_diagnostics as diag
import repair_result_times as core
import repair_suite_sync as suite_sync


class TimestampAndDurationToleranceTests(unittest.TestCase):
    def test_timestamp_variants_parse_and_roundtrip(self):
        cases = [
            # (input_text, expected_dt, shifted_dt, expected_formatted)
            ("2026.11.13 00:46:58", datetime(2026, 11, 13, 0, 46, 58),
             datetime(2026, 11, 13, 0, 47, 10), "2026.11.13 00:47:10"),
            ("2026/11/13  00:46:58", datetime(2026, 11, 13, 0, 46, 58),
             datetime(2026, 11, 13, 0, 47, 10), "2026/11/13  00:47:10"),
            ("2026/11/13 0:46", datetime(2026, 11, 13, 0, 46, 0),
             datetime(2026, 11, 13, 0, 48, 0), "2026/11/13 0:48"),
            ("2026/11/13 0:46", datetime(2026, 11, 13, 0, 46, 0),
             datetime(2026, 11, 13, 0, 48, 15), "2026/11/13 0:48:15"),
            ("2026/11/13 12:46:58 AM", datetime(2026, 11, 13, 0, 46, 58),
             datetime(2026, 11, 13, 13, 5, 10), "2026/11/13 01:05:10 PM"),
            ("2026/11/13 1:05:10 PM", datetime(2026, 11, 13, 13, 5, 10),
             datetime(2026, 11, 13, 0, 5, 10), "2026/11/13 12:05:10 AM"),
            ("2026/11/13 上午 0:10:00", datetime(2026, 11, 13, 0, 10, 0),
             datetime(2026, 11, 13, 12, 15, 0), "2026/11/13 下午 0:15:00"),
            ("2026/11/13 下午 12:30:00", datetime(2026, 11, 13, 12, 30, 0),
             datetime(2026, 11, 13, 13, 30, 0), "2026/11/13 下午 01:30:00"),
            ("2026年11月13日 00:46:58", datetime(2026, 11, 13, 0, 46, 58),
             datetime(2026, 11, 13, 1, 0, 5), "2026年11月13日 01:00:05"),
            ("2026年11月13日 00時46分58秒", datetime(2026, 11, 13, 0, 46, 58),
             datetime(2026, 11, 13, 1, 2, 3), "2026年11月13日 01時02分03秒"),
            ("2026-11-13T00:46:58.1234567Z", datetime(2026, 11, 13, 0, 46, 58, 123457),
             datetime(2026, 11, 13, 0, 47, 0, 500000), "2026-11-13T00:47:00.5000000Z"),
            ("2026-11-13T00:46:58+08:00", datetime(2026, 11, 13, 0, 46, 58),
             datetime(2026, 11, 13, 0, 47, 58), "2026-11-13T00:47:58+08:00"),
            ("２０２６／１１／１３　００：４６：５８", datetime(2026, 11, 13, 0, 46, 58),
             datetime(2026, 11, 13, 0, 47, 0), "2026/11/13 00:47:00"),
        ]
        for raw, expected_dt, shifted_dt, expected_fmt in cases:
            with self.subTest(raw=raw):
                self.assertEqual(core.parse_timestamp(raw), expected_dt)
                self.assertEqual(core.format_timestamp(shifted_dt, raw), expected_fmt)

    def test_midnight_24_and_submicrosecond_rollover(self):
        self.assertEqual(
            core.parse_timestamp("2026/11/13 24:00:00"),
            datetime(2026, 11, 14, 0, 0, 0),
        )
        self.assertEqual(
            core.parse_timestamp("2026-11-13T00:46:59.9999999"),
            datetime(2026, 11, 13, 0, 47, 0, 0),
        )

    def test_duration_variants(self):
        self.assertEqual(core.parse_duration("500ms"), 500_000)
        self.assertEqual(core.parse_duration("1200 msec"), 1_200_000)
        self.assertEqual(core.parse_duration("500毫秒"), 500_000)
        self.assertEqual(core.parse_duration("500ミリ秒"), 500_000)
        self.assertEqual(core.parse_duration("1m 23.5s"), 83_500_000)
        self.assertEqual(core.parse_duration("1h 2m 3s"), 3_723_000_000)
        self.assertEqual(core.parse_duration("1分23.5秒"), 83_500_000)
        self.assertEqual(core.parse_duration("1時間2分3秒"), 3_723_000_000)
        self.assertEqual(core.parse_duration("０：００：１８"), 18_000_000)
        self.assertEqual(core.parse_duration("1.1234567s"), 1_123_457)

    def test_start_end_only_table_without_duration_column(self):
        with tempfile.TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / "summary_no_dur.csv"
            csv_path.write_bytes(
                (
                    "DeviceName,StartTime,CompletedTime\r\n"
                    "Dev1,2026/11/13 12:00:00 AM,2026/11/13 12:00:15 AM\r\n"
                    "Dev1,2026/11/13 11:59:50 PM,2026/11/13 11:59:55 PM\r\n"
                ).encode("utf-8")
            )
            plan = core.build_plan(str(csv_path), core.Options())
            self.assertEqual(plan.errors, [])
            self.assertEqual(len(plan.changed_documents()), 1)
            plan.apply()

            # Re-check should be completely clean with zero events/changes
            recheck = core.build_plan(str(csv_path), core.Options())
            self.assertEqual(recheck.errors, [])
            self.assertEqual(recheck.changed_documents(), [])
            self.assertEqual(recheck.events, [])
            lines = csv_path.read_text(encoding="utf-8").splitlines()
            self.assertEqual(lines[2], "Dev1,2026/11/13 12:00:15 AM,2026/11/13 12:00:20 AM")

    def test_end_to_end_cjk_and_compound_duration_repair(self):
        with tempfile.TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / "cjk_report.csv"
            csv_path.write_bytes(
                (
                    "開始時間,終了時間,実行時間\r\n"
                    "2026年11月13日 00時46分40秒,2026年11月13日 00時47分00秒,20秒\r\n"
                    "2026年11月13日 00時46分50秒,2026年11月13日 00時47分50秒,1分0秒\r\n"
                ).encode("utf-8-sig")
            )
            plan = core.build_plan(str(csv_path), core.Options())
            self.assertEqual(plan.errors, [])
            plan.apply()
            lines = csv_path.read_text(encoding="utf-8-sig").splitlines()
            self.assertEqual(lines[2], "2026年11月13日 00時47分00秒,2026年11月13日 00時48分00秒,1分0秒")
            self.assertEqual(core.build_plan(str(csv_path), core.Options()).changed_documents(), [])


class EngineAndSuiteSyncBugfixTests(unittest.TestCase):
    def test_format_duration_like_rollover_and_comma_decimal(self):
        # 59.6s rounded to integer seconds must carry over to 01:00, never 00:60
        self.assertEqual(suite_sync.format_duration_like(59_600_000, "00:05"), "01:00")
        self.assertEqual(suite_sync.format_duration_like(59_960_000, "00:05.8"), "01:00.0")
        self.assertEqual(suite_sync.format_duration_like(59_960_000, "00:05,8"), "01:00,0")
        self.assertEqual(suite_sync.format_duration_like(3_599_600_000, "0:00:05"), "1:00:00")

    def test_linked_story_row_details_populated_and_verified(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            story_dir = root / "StartList" / "01_Suite"
            story_dir.mkdir(parents=True)
            story_path = story_dir / "01_Story.csv"
            story_path.write_bytes(
                (
                    "Step,Result,StartTime,ExecutionTime\r\n"
                    "1,OK,46:40.0,00:10.0\r\n"
                    "2,OK,46:45.0,00:05.0\r\n"
                ).encode("utf-8-sig")
            )
            summary_path = root / "Summary.csv"
            summary_path.write_bytes(
                (
                    "Result,DeviceName,Scenario,Suite,Story,ExecutionTime,StartTime,CompletedTime,Report\r\n"
                    "OK,Dev1,StartList,01_Suite,01_Story,0:00:10,2026/11/13_00:46:40,2026/11/13_00:46:50,"
                    ".\\Dev1\\StartList\\01_Suite\\01_Story.csv\r\n"
                ).encode("utf-8-sig")
            )

            # Default repair fixes the internal reversal (conflict warning since 10+5 > 10, gaps stay 0s)
            plan = core.build_plan(str(root), core.Options())
            _, _, _, summary = diag.build_diagnostics(plan)
            step2_detail = plan.row_details[(str(story_path.resolve()), 3)]
            self.assertIsNotNone(step2_detail["new_start_dt"])
            self.assertIsNotNone(step2_detail["new_end_dt"])
            self.assertTrue(summary["post_check"]["ok"])

            # Ignoring the internal reversal -> gap stays -5s (matches 10s span), post_check catches it
            ignored_key = (str(story_path.resolve()), 3, "invalid_step_gap")
            plan_ignored = core.build_plan(str(root), core.Options(ignored_breaks=[ignored_key]))
            _, _, _, summary_ignored = diag.build_diagnostics(plan_ignored)
            self.assertFalse(summary_ignored["post_check"]["ok"])
            self.assertEqual(summary_ignored["post_check"]["remaining_reversals"], 1)

    def test_update_summary_story_and_suite_counters(self):
        rows = [
            ["Suite/OK", "1/1", "Story/OK", "1/1", "", ""],
            ["Result", "Suite", "Story", "StartTime", "ExecutionTime", "Report"],
            ["OK", "01_S", "01_A", "2026/11/13_00:00:00", "0:00:10", "01_A.csv"],
            ["スキップ", "01_S", "02_B", "2026/11/13_00:00:10", "0:00:00", "02_B.csv"],
            ["NG", "02_S", "01_C", "2026/11/13_00:00:10", "0:00:05", "01_C.csv"],
        ]
        cols = {"result": 0, "suite": 1, "story": 2, "start": 3, "duration": 4, "report": 5}
        suite_sync._update_summary_story_counter(rows, 1, cols)
        self.assertEqual(rows[0][1], "1/2")
        self.assertEqual(rows[0][3], "1/3")

    def test_huge_duration_overflow_skips_row_instead_of_crashing(self):
        with tempfile.TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / "overflow.csv"
            csv_path.write_bytes(
                (
                    "StartTime,CompletedTime,ExecutionTime\r\n"
                    "2026/11/13_00:00:00,2026/11/13_00:00:10,9999999999999\r\n"
                    "2026/11/13_00:00:10,2026/11/13_00:00:20,10\r\n"
                ).encode("utf-8")
            )
            plan = core.build_plan(str(csv_path), core.Options())
            self.assertEqual(plan.errors, [])
            self.assertIn("row_skipped", [w["code"] for w in plan.warnings()])

    def test_multiple_name_mismatches_in_same_summary_do_not_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sdir = root / "result" / "Scen" / "01_Suite"
            sdir.mkdir(parents=True)
            for fn in ("01_RealA.csv", "02_RealB.csv"):
                (sdir / fn).write_bytes(
                    b"Step,Result,StartTime,ExecutionTime\r\n1,OK,10:00.0,00:05.0\r\n"
                )
            summary_path = root / "Summary.csv"
            summary_path.write_bytes(
                (
                    "Result,DeviceName,Scenario,Suite,Story,ExecutionTime,StartTime,CompletedTime,Report\r\n"
                    "OK,Dev,Scen,01_Suite,01_OldA,0:00:05,2026/11/13_00:10:00,2026/11/13_00:10:05,.\\Dev\\Scen\\01_Suite\\01_OldA.csv\r\n"
                    "OK,Dev,Scen,01_Suite,02_OldB,0:00:05,2026/11/13_00:10:05,2026/11/13_00:10:10,.\\Dev\\Scen\\01_Suite\\02_OldB.csv\r\n"
                ).encode("utf-8")
            )
            plan = core.build_plan(str(root), core.Options())
            sa = suite_sync.analyze_suites(plan)
            mms = sa["suites"][0]["name_mismatches"]
            self.assertEqual(len(mms), 2)
            updated, backups = suite_sync.resolve_name_mismatches(plan, mms, mode="update_summary")
            self.assertEqual(len(updated), 1)
            self.assertEqual(len(backups), 1)
            text = summary_path.read_text(encoding="utf-8")
            self.assertIn("01_RealA", text)
            self.assertIn("02_RealB", text)
            self.assertNotIn("01_OldA", text)
            self.assertNotIn("02_OldB", text)

            # External edit after scan must be rejected instead of silently overwritten
            summary_path.write_text(text + "\n", encoding="utf-8")
            with self.assertRaises(core.RepairError):
                suite_sync.resolve_name_mismatches(plan, mms, mode="update_summary")

    def test_restore_backup_recreates_missing_parent_dir(self):
        import shutil
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sub = root / "StartList" / "01_Suite"
            sub.mkdir(parents=True)
            story = sub / "01_A.csv"
            story.write_bytes(b"Step,Result,StartTime,ExecutionTime\r\n1,OK,10:00.0,00:05.0\r\n")
            plan = core.build_plan(str(root), core.Options(time_only=True))
            qdir, moved = suite_sync.quarantine_orphan_files(plan, [story])
            self.assertEqual(len(moved), 1)
            # Remove the now-empty parent directory to simulate deleted subfolder
            shutil.rmtree(str(root / "StartList"))
            restored = core.restore_backup(qdir, target_root=root)
            self.assertEqual(len(restored), 1)
            self.assertTrue(story.is_file())


if __name__ == "__main__":
    unittest.main()
