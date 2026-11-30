# -*- coding: utf-8 -*-
"""Comprehensive tests for Suite sequence analysis, bidirectional sync, and decluttered GUI."""

import sys
import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from unittest import mock

PROJECT = Path(__file__).resolve().parent.parent
if str(PROJECT) not in sys.path:
    sys.path.insert(0, str(PROJECT))

import repair_diagnostics as diag
import repair_gui
import repair_result_times as core
import repair_suite_sync as suite_sync

SUMMARY_HEADER = "Result,DeviceName,Scenario,Suite,Story,ExecutionTime,StartTime,CompletedTime,Report\r\n"
STORY_HEADER = "Step,Result,StartTime,ExecutionTime,Command,Description\r\n"


def write_bom(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(("\ufeff" + text).encode("utf-8"))


def make_run(root, details_folder="StartList", rows=None, extra_header=""):
    rows = rows or [
        ("OK", "Win1", details_folder, "01_Suite", "01_StoryA", "0:00:10", "2026/11/13_00:10:00", "2026/11/13_00:10:10",
         [("1", "OK", "10:00.1", "00:05.0", "Click", "StepA1"), ("2", "OK", "10:05.1", "00:04.9", "Check", "StepA2")]),
        ("OK", "Win1", details_folder, "01_Suite", "02_StoryB", "0:00:08", "2026/11/13_00:10:10", "2026/11/13_00:10:19",
         [("1", "OK", "10:10.5", "00:08.0", "Click", "StepB1")]),
        ("OK", "Win1", details_folder, "01_Suite", "03_StoryC", "0:00:06", "2026/11/13_00:10:19", "2026/11/13_00:10:25",
         [("1", "OK", "10:19.2", "00:06.1", "Done", "StepC1")]),
    ]
    lines = ([extra_header] if extra_header else []) + [SUMMARY_HEADER]
    for res, dev, scen, suite, story, dur, st, ed, steps in rows:
        rel_rep = ".\\{0}\\{1}\\{2}\\{3}.csv".format(dev, scen, suite, story)
        lines.append("{0},{1},{2},{3},{4},{5},{6},{7},{8}\r\n".format(
            res, dev, scen, suite, story, dur, st, ed, rel_rep
        ))
        if steps is not None:
            s_lines = [STORY_HEADER]
            for st_no, st_res, st_time, st_dur, cmd, desc in steps:
                s_lines.append("{0},{1},{2},{3},{4},{5}\r\n".format(st_no, st_res, st_time, st_dur, cmd, desc))
            write_bom(root / scen / suite / (story + ".csv"), "".join(s_lines))
    sum_path = root / "Summary.csv"
    write_bom(sum_path, "".join(lines))
    return sum_path


class SuiteSyncEngineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_generate_missing_csv_for_continuous_suite_and_recheck_clean(self):
        run = self.root / "ContRun"
        make_run(run)
        missing_csv = run / "StartList" / "01_Suite" / "02_StoryB.csv"
        missing_csv.unlink()

        plan = core.build_plan(str(run), core.Options())
        _, items, _, summary = diag.build_diagnostics(plan)
        sa = summary["suite_analysis"]
        ss_sum = summary["suite_summary"]

        self.assertEqual(ss_sum["safe_missing_csvs"], 1)
        self.assertEqual(ss_sum["discontinuous_missing_csvs"], 0)
        unlinked_item = next(it for it in items if it["code"] == "story_unlinked")
        self.assertEqual(unlinked_item["deviation"], "缺失(可生成)")

        created = suite_sync.generate_missing_story_csvs(plan, sa["suites"][0]["missing_csvs"])
        self.assertEqual(len(created), 1)
        self.assertTrue(missing_csv.is_file())

        # Re-checking after generation must pass cleanly with zero warnings or edits.
        plan2 = core.build_plan(str(run), core.Options())
        self.assertEqual(plan2.errors, [])
        self.assertEqual(plan2.warnings(), [])
        self.assertEqual(plan2.changed_documents(), [])

    def test_discontinuous_summary_flags_gap_without_marking_safe(self):
        run = self.root / "BrokenSummary"
        rows = [
            ("OK", "Win1", "StartList", "01_Suite", "01_StoryA", "0:00:10", "2026/11/13_00:10:00", "2026/11/13_00:10:10", None),
            ("OK", "Win1", "StartList", "01_Suite", "02_StoryB", "0:00:08", "2026/11/13_00:10:10", "2026/11/13_00:10:18", None),
            # 03 is missing in Summary too!
            ("OK", "Win1", "StartList", "01_Suite", "04_StoryD", "0:00:06", "2026/11/13_00:10:18", "2026/11/13_00:10:24",
             [("1", "OK", "10:18.0", "00:06.0", "Done", "StepD1")]),
        ]
        make_run(run, rows=rows)

        plan = core.build_plan(str(run), core.Options())
        _, items, _, summary = diag.build_diagnostics(plan)
        ss_sum = summary["suite_summary"]
        s_info = summary["suite_analysis"]["suites"][0]

        self.assertFalse(s_info["summary_continuous"])
        self.assertEqual(s_info["summary_missing_nums"], [3])
        self.assertEqual(ss_sum["safe_missing_csvs"], 0)
        self.assertEqual(ss_sum["discontinuous_missing_csvs"], 2)
        self.assertIn("Summary断号需确认", s_info["status"])
        self.assertTrue(any(it["deviation"] == "缺失+断号" for it in items))

    def test_multi_folder_infers_missing_suite_folder_inside_owning_subfolder(self):
        batch = self.root / "Batch"
        rows_a = [
            ("OK", "Win1", "StartList", "01_SuiteA", "01_A1", "0:00:10", "2026/11/13_00:10:00", "2026/11/13_00:10:10",
             [("1", "OK", "10:00.0", "00:10.0", "Click", "A1")]),
            ("OK", "Win1", "StartList", "02_SuiteB", "01_B1", "0:00:05", "2026/11/13_00:10:10", "2026/11/13_00:10:15",
             None),
        ]
        make_run(batch / "No.A", rows=rows_a)
        make_run(batch / "No.B")

        plan = core.build_plan(str(batch), core.Options())
        sa = suite_sync.analyze_suites(plan)
        suite_b = next(s for s in sa["suites"] if s["suite"] == "02_SuiteB")
        expected_target = (batch / "No.A" / "StartList" / "02_SuiteB" / "01_B1.csv").resolve()
        self.assertEqual(suite_b["missing_csvs"][0]["target_path"].resolve(), expected_target)

    def test_backfill_summary_from_continuous_disk_including_middle_and_tail(self):
        run = self.root / "MissingSummaryRows"
        rows = [
            ("OK", "Win1", "StartList", "01_Suite", "01_StoryA", "0:00:10", "2026/11/13_00:10:00", "2026/11/13_00:10:10",
             [("1", "OK", "10:00.0", "00:10.0", "Click", "A")]),
            ("OK", "Win1", "StartList", "01_Suite", "02_StoryB", "0:00:08", "2026/11/13_00:10:10", "2026/11/13_00:10:18",
             [("1", "OK", "10:10.0", "00:08.0", "Click", "B")]),
            ("OK", "Win1", "StartList", "01_Suite", "03_StoryC", "0:00:06", "2026/11/13_00:10:18", "2026/11/13_00:10:24",
             [("1", "OK", "10:18.0", "00:06.0", "Click", "C")]),
            ("OK", "Win1", "StartList", "01_Suite", "04_StoryD", "0:00:05", "2026/11/13_00:10:24", "2026/11/13_00:10:29",
             [("1", "OK", "10:24.0", "00:05.0", "Click", "D")]),
        ]
        sum_path = make_run(run, rows=rows, extra_header="Suite/OK,1/1,Story/OK,4/4,,,,,,\r\n")
        # Keep only 01 and 03 in Summary (drop middle 02 and tail 04), leaving all 4 CSVs on disk + Total footer.
        raw_lines = sum_path.read_bytes().decode("utf-8-sig").split("\r\n")
        kept = [l for l in raw_lines if "02_StoryB" not in l and "04_StoryD" not in l and l != ""]
        kept[0] = "Suite/OK,1/1,Story/OK,2/2,,,,,,"
        kept.append("Total,,,,,0:00:29,,,")
        write_bom(sum_path, "\r\n".join(kept) + "\r\n")

        plan = core.build_plan(str(run), core.Options())
        _, items, _, summary = diag.build_diagnostics(plan)
        sa = summary["suite_analysis"]
        ss_sum = summary["suite_summary"]

        self.assertTrue(sa["suites"][0]["disk_continuous"])
        self.assertEqual(ss_sum["backfill_orphans"], 2)
        self.assertEqual(ss_sum["extra_orphans"], 0)
        self.assertTrue(any(it["code"] == "unreferenced_table" and it["level"] == "notice" and it["level_label"] == "提示" for it in items))

        orphans = [o for o in sa["suites"][0]["orphan_stories"] if o["fills_summary_gap"]]
        inserted, backups = suite_sync.insert_summary_rows_from_orphans(plan, orphans)
        self.assertEqual(inserted, 2)
        self.assertEqual(len(backups), 1)

        text_after = sum_path.read_bytes().decode("utf-8-sig")
        self.assertIn("Story/OK,4/4", text_after)
        self.assertLess(text_after.index("04_StoryD"), text_after.index("Total"))

        plan2 = core.build_plan(str(run), core.Options())
        self.assertEqual(plan2.errors, [])
        self.assertEqual(plan2.warnings(), [])
        self.assertEqual(plan2.changed_documents(), [])

    def test_name_mismatch_both_modes_and_quarantine(self):
        run = self.root / "MismatchAndExtra"
        sum_path = make_run(run)
        disk_old = run / "StartList" / "01_Suite" / "02_StoryB.csv"
        disk_renamed = run / "StartList" / "01_Suite" / "02_StoryB_Renamed.csv"
        disk_old.rename(disk_renamed)
        extra_csv = run / "StartList" / "01_Suite" / "99_Extra.csv"
        write_bom(extra_csv, STORY_HEADER + "1,OK,10:30.0,00:02.0,Wait,extra\r\n")

        # Test Mode 1: rename CSV back to match Summary
        plan = core.build_plan(str(run), core.Options())
        sa = suite_sync.analyze_suites(plan)
        mm = sa["suites"][0]["name_mismatches"]
        self.assertEqual(len(mm), 1)
        suite_sync.resolve_name_mismatch(plan, mm[0], mode="rename_csv")
        self.assertTrue(disk_old.is_file())
        self.assertFalse(disk_renamed.is_file())

        # Rename again and test Mode 2: update Summary to match disk CSV + quarantine 99_Extra.csv
        disk_old.rename(disk_renamed)
        plan2 = core.build_plan(str(run), core.Options())
        sa2 = suite_sync.analyze_suites(plan2)
        suite_sync.resolve_name_mismatch(plan2, sa2["suites"][0]["name_mismatches"][0], mode="update_summary")
        self.assertIn("02_StoryB_Renamed", sum_path.read_bytes().decode("utf-8-sig"))

        q_paths = [o["path"] for o in sa2["suites"][0]["orphan_stories"] if not o["fills_summary_gap"]]
        self.assertEqual(len(q_paths), 1)
        q_dir, moved = suite_sync.quarantine_orphan_files(plan2, q_paths)
        self.assertEqual(len(moved), 1)
        self.assertFalse(extra_csv.exists())
        self.assertTrue((q_dir / "StartList" / "01_Suite" / "99_Extra.csv").is_file())

        plan3 = core.build_plan(str(run), core.Options())
        self.assertEqual((plan3.errors, plan3.warnings(), plan3.changed_documents()), ([], [], []))


class SuiteSyncGuiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_gui_suite_tab_sync_and_compact_context_text(self):
        run = self.root / "GuiSyncRun"
        rows = [
            ("OK", "Win1", "StartList", "01_Suite", "01_StoryA", "0:00:10", "2026/11/13_00:10:00", "2026/11/13_00:10:10",
             [("1", "OK", "10:00.0", "00:10.0", "Click", "A")]),
            ("OK", "Win1", "StartList", "01_Suite", "02_StoryB", "0:00:08", "2026/11/14_00:10:11", "2026/11/13_00:10:19",
             None),
        ]
        make_run(run, rows=rows)

        try:
            tk_root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest("Tk display unavailable: {0}".format(exc))
        tk_root.withdraw()
        try:
            app = repair_gui.TimeRepairApp(tk_root)
            plan = core.build_plan(str(run), core.Options())
            rep, items, grouped, summary = diag.build_diagnostics(plan)
            app._on_check_done(plan, rep, items, grouped, summary, str(run))

            # Verify simplified field-by-field before -> after format in context inspector
            jump_item = next(it for it in items if it["code"] == "invalid_summary_gap")
            txt = repair_gui.format_context_text(jump_item)
            self.assertIn("开始：2026/11/14_00:10:11  →  ", txt)
            self.assertIn("结束：2026/11/13_00:10:19  →  ", txt)
            self.assertNotIn("时间上下文对照", txt)

            # Verify Suite Sync tab state & button enablement
            self.assertIn("1 异常", app.bottom_tabs.tab(1, "text"))
            self.assertEqual(str(app.gen_missing_btn.cget("state")), "normal")
            self.assertEqual(str(app.backfill_btn.cget("state")), "disabled")

            # Verify generate missing CSV handler triggers and creates file without error
            with mock.patch.object(repair_gui.messagebox, "askyesno", return_value=True), \
                 mock.patch.object(repair_gui.messagebox, "showinfo"), \
                 mock.patch.object(app, "on_check"):
                app.on_generate_missing_csvs()
            self.assertTrue((run / "StartList" / "01_Suite" / "02_StoryB.csv").is_file())

            # Toggle advanced options & jump to Suite tab cleanly
            app.on_toggle_advanced()
            self.assertTrue(app._advanced_visible)
            app.on_jump_to_suite_tab()
            self.assertEqual(app.bottom_tabs.index(app.bottom_tabs.select()), 1)

            # Now test GUI handlers for backfill + name mismatch + quarantine
            run2 = self.root / "GuiBackfillAndMismatch"
            sum_path2 = make_run(run2, rows=[
                ("OK", "Win1", "StartList", "01_Suite", "01_StoryA", "0:00:10", "2026/11/13_00:10:00", "2026/11/13_00:10:10",
                 [("1", "OK", "10:00.0", "00:10.0", "Click", "A")]),
                ("OK", "Win1", "StartList", "01_Suite", "02_StoryB", "0:00:08", "2026/11/13_00:10:10", "2026/11/13_00:10:18",
                 [("1", "OK", "10:10.0", "00:08.0", "Click", "B")]),
                ("OK", "Win1", "StartList", "01_Suite", "03_StoryC", "0:00:06", "2026/11/13_00:10:18", "2026/11/13_00:10:24",
                 [("1", "OK", "10:18.0", "00:06.0", "Click", "C")]),
            ])
            raw2 = sum_path2.read_bytes().decode("utf-8-sig").split("\r\n")
            write_bom(sum_path2, "\r\n".join([l for l in raw2 if "02_StoryB" not in l and l]) + "\r\n")
            (run2 / "StartList" / "01_Suite" / "03_StoryC.csv").rename(
                run2 / "StartList" / "01_Suite" / "03_RenamedC.csv"
            )
            extra = run2 / "StartList" / "99_Orphan.csv"
            write_bom(extra, STORY_HEADER + "1,OK,10:30.0,00:02.0,Wait,x\r\n")

            plan2 = core.build_plan(str(run2), core.Options())
            rep2, items2, gr2, sum2 = diag.build_diagnostics(plan2)
            app._on_check_done(plan2, rep2, items2, gr2, sum2, str(run2))
            self.assertEqual(str(app.backfill_btn.cget("state")), "normal")
            self.assertEqual(str(app.fix_name_btn.cget("state")), "normal")
            self.assertEqual(str(app.quarantine_btn.cget("state")), "normal")

            with mock.patch.object(repair_gui.messagebox, "askyesno", return_value=True), \
                 mock.patch.object(repair_gui.messagebox, "askyesnocancel", return_value=True), \
                 mock.patch.object(repair_gui.messagebox, "showinfo"), \
                 mock.patch.object(app, "on_check"):
                app.on_backfill_summary_rows()
                # Reload plan after Summary row insertion before resolving name mismatch
                plan3 = core.build_plan(str(run2), core.Options())
                rep3, items3, gr3, sum3 = diag.build_diagnostics(plan3)
                app._on_check_done(plan3, rep3, items3, gr3, sum3, str(run2))
                app.on_fix_name_mismatches()
                app.on_quarantine_orphans()

            self.assertFalse(extra.exists())
            final_plan = core.build_plan(str(run2), core.Options())
            self.assertEqual((final_plan.errors, final_plan.warnings(), final_plan.changed_documents()), ([], [], []))
        finally:
            tk_root.destroy()


if __name__ == "__main__":
    unittest.main()
