# -*- coding: utf-8 -*-
"""Self-contained tests for multi-folder scoping, diagnostics, selective repair, backup restore, and GUI."""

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
import repair_gui_dialogs as dialogs
import repair_result_times as core

SUMMARY_HEADER = "Result,DeviceName,Scenario,Suite,Story,ExecutionTime,StartTime,CompletedTime,Report\r\n"
STORY_HEADER = "Step,Result,StartTime,ExecutionTime,Command\r\n"


def write_utf8_bom(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(("\ufeff" + text).encode("utf-8"))


def create_sample_run(run_dir, details_folder="Data", rows=None):
    """Create a complete synthetic report run with Summary.csv and internal Story CSVs."""
    rows = rows or [
        ("OK", "Win1", "Scen1", "01_Suite", "01_StoryA", "0:00:10", "2026/11/13_00:10:00", "2026/11/13_00:10:10",
         [("1", "OK", "10:00.1", "00:05.0", "Click"), ("2", "OK", "10:05.1", "00:04.9", "Check")]),
        ("OK", "Win1", "Scen1", "01_Suite", "02_StoryB", "0:00:08", "2026/11/13_00:10:10", "2026/11/13_00:10:18",
         [("1", "OK", "10:10.0", "00:08.0", "Click")]),
        ("OK", "Win1", "Scen1", "01_Suite", "03_StoryC", "0:00:06", "2026/11/13_00:10:18", "2026/11/13_00:10:24",
         [("1", "OK", "10:18.2", "00:06.1", "Done")]),
    ]
    summary_lines = [SUMMARY_HEADER]
    for res, dev, scen, suite, story, dur, st, ed, steps in rows:
        rel_report = ".\\{0}\\{1}\\{2}\\{3}.csv".format(dev, scen, suite, story)
        summary_lines.append(
            "{0},{1},{2},{3},{4},{5},{6},{7},{8}\r\n".format(
                res, dev, scen, suite, story, dur, st, ed, rel_report
            )
        )
        if steps is not None:
            s_lines = [STORY_HEADER]
            for st_no, st_res, st_time, st_dur, cmd in steps:
                s_lines.append("{0},{1},{2},{3},{4}\r\n".format(st_no, st_res, st_time, st_dur, cmd))
            write_utf8_bom(run_dir / details_folder / scen / suite / (story + ".csv"), "".join(s_lines))
    write_utf8_bom(run_dir / "Summary.csv", "".join(summary_lines))
    return run_dir / "Summary.csv"


class EngineAndDiagnosticsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_multiple_named_folders_no_cross_contamination(self):
        batch = self.root / "Batch"
        create_sample_run(batch / "No.A", details_folder="FolderA")
        create_sample_run(batch / "No.B", details_folder="FolderB")

        plan = core.build_plan(str(batch), core.Options())
        self.assertEqual(plan.errors, [])
        self.assertEqual(plan.warnings(), [])
        self.assertEqual(plan.changed_documents(), [])
        self.assertEqual(len(plan.summary_paths), 2)
        self.assertEqual(len(plan.story_owners), 6)

        # Removing one Story from No.A must report missing in No.A instead of stealing No.B's file.
        missing = batch / "No.A" / "FolderA" / "Scen1" / "01_Suite" / "02_StoryB.csv"
        missing.unlink()
        plan2 = core.build_plan(str(batch), core.Options())
        warnings = [w for w in plan2.warnings() if w["code"] == "story_unlinked"]
        self.assertEqual(len(warnings), 1)
        self.assertEqual(Path(warnings[0]["file"]), batch / "No.A" / "Summary.csv")
        self.assertTrue(warnings[0].get("candidates"))

    def test_footer_total_row_is_not_overwritten(self):
        run = self.root / "RunFooter"
        summary = create_sample_run(run)
        text = summary.read_bytes().decode("utf-8-sig") + "Total,,,,,0:00:24,,,\r\n"
        write_utf8_bom(summary, text)

        plan = core.build_plan(str(run), core.Options())
        self.assertEqual(plan.errors, [])
        self.assertEqual(plan.changed_documents(), [])
        self.assertIn("footer_row_ignored", [e["code"] for e in plan.events])

    def test_selective_long_wait_date_jump_and_backup_restore(self):
        run = self.root / "MixedFaults"
        rows = [
            ("OK", "Win1", "Scen1", "01_Suite", "01_StoryA", "0:00:10", "2026/11/13_00:10:00", "2026/11/13_00:10:10",
             [("1", "OK", "10:00.1", "00:10.1", "Click")]),
            # 42s pause (>30s default max_gap)
            ("OK", "Win1", "Scen1", "01_Suite", "02_StoryB", "0:00:08", "2026/11/13_00:10:52", "2026/11/13_00:11:00",
             [("1", "OK", "10:52.1", "00:08.1", "Click")]),
            # -1 day date jump (-86400s)
            ("OK", "Win1", "Scen1", "01_Suite", "03_StoryC", "0:00:06", "2026/11/12_00:11:00", "2026/11/12_00:11:06",
             [("1", "OK", "11:00.1", "00:06.1", "Done")]),
        ]
        summary = create_sample_run(run, rows=rows)
        original_summary_bytes = summary.read_bytes()

        # Default policy catches both 42s wait and -86400s date jump.
        plan = core.build_plan(str(run), core.Options())
        report, items, grouped, info = diag.build_diagnostics(plan)
        self.assertEqual(info["group_counts"][diag.GROUP_LONG_WAIT], 1)
        self.assertEqual(info["group_counts"][diag.GROUP_REVERSAL_JUMP], 1)
        self.assertEqual(info["long_wait_stats"]["min"], 42.0)

        jump_item = next(it for it in items if it["group"] == diag.GROUP_REVERSAL_JUMP)
        self.assertIn("-1天", jump_item["deviation"])
        context_txt = repair_gui.format_context_text(jump_item)
        self.assertIn("2026/11/12_00:11:00", context_txt)

        # Ignore long waits: 42s pause stays at 00:10:52, while 2026/11/12 reversal is fixed to 2026/11/13_00:11:00.
        plan_rev_only = core.build_plan(str(run), core.Options(ignore_long_gaps=True))
        _, items2, grouped2, info2 = diag.build_diagnostics(plan_rev_only)
        self.assertEqual(info2["ignored_count"], 1)
        self.assertTrue(info2["post_check"]["ok"])

        # Export HTML and CSV reports cleanly
        html_out = self.root / "report.html"
        csv_out = self.root / "report.csv"
        diag.export_html_report(html_out, plan_rev_only.report(), items2, grouped2, info2)
        diag.export_csv_report(csv_out, items2)
        self.assertIn("MixedFaults", html_out.read_text(encoding="utf-8"))
        self.assertTrue(csv_out.read_bytes().startswith(b"\xef\xbb\xbf"))

        # Apply and verify one-click backup restore brings back exact original bytes.
        plan_rev_only.apply()
        repaired_text = summary.read_bytes().decode("utf-8-sig")
        self.assertIn("2026/11/13_00:10:52", repaired_text)
        self.assertIn("2026/11/13_00:11:00", repaired_text)
        self.assertNotIn("2026/11/12", repaired_text)

        backups = core.list_backups(run)
        self.assertEqual(len(backups), 1)
        restored = core.restore_backup(backups[0]["path"])
        self.assertTrue(len(restored) >= 1)
        self.assertEqual(summary.read_bytes(), original_summary_bytes)


class WorkbenchGuiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_workbench_filtering_context_preview_and_result_boundary(self):
        report_dir = self.root / "Report"
        rows = [
            ("OK", "Win1", "Scen1", "01_Suite", "01_StoryA", "0:00:10", "2026/11/13_00:10:00", "2026/11/13_00:10:10",
             [("1", "OK", "10:00.1", "00:10.1", "Click")]),
            ("OK", "Win1", "Scen1", "01_Suite", "02_Missing", "0:00:08", "2026/11/13_00:10:05", "2026/11/13_00:10:13",
             None),
        ]
        create_sample_run(report_dir, details_folder="result", rows=rows)

        try:
            tk_root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest("Tk display unavailable: {0}".format(exc))
        tk_root.withdraw()
        try:
            app = repair_gui.TimeRepairApp(tk_root)
            plan = core.build_plan(str(report_dir), core.Options())
            rep, items, grouped, summary = diag.build_diagnostics(plan)
            app._on_check_done(plan, rep, items, grouped, summary, str(report_dir))

            self.assertGreaterEqual(len(app.all_items), 2)
            self.assertEqual(str(app.repair_btn.cget("state")), "normal")
            self.assertIn("Summary.csv", app.summary_source_var.get())

            # Filter by mismatch group
            app.on_select_group(diag.GROUP_MISMATCH)
            self.assertTrue(all(it["group"] == diag.GROUP_MISMATCH for it in app.filtered_items))

            # Search filter
            app.on_select_group("all")
            app.search_var.set("02_Missing")
            self.assertGreaterEqual(len(app.filtered_items), 1)

            # Row preview dialog renders cleanly and closes
            preview = dialogs.CsvRowPreviewDialog(tk_root, report_dir / "Summary.csv", highlight_row=3)
            self.assertEqual(len(preview.tree.selection()), 1)
            preview.destroy()

            # Declining parent Summary when selecting result/ strictly stays inside result/
            result_only = report_dir / "result"
            with mock.patch.object(repair_gui.messagebox, "askyesnocancel", return_value=False) as prompt:
                choice = app._resolve_parent_summary_choice(str(result_only), core.Options())
            self.assertIs(choice, False)
            prompt.assert_called_once()

            strict_plan = core.build_plan(str(result_only), core.Options(), allow_parent_summary=False)
            self.assertEqual(strict_plan.summary_rows, 0)
            rep2, items2, grouped2, summary2 = diag.build_diagnostics(strict_plan, missing_summary_notice=True)
            app._on_check_done(strict_plan, rep2, items2, grouped2, summary2, str(result_only))
            self.assertIn("未找到外部 Summary", app.status_banner_var.get())
        finally:
            tk_root.destroy()


if __name__ == "__main__":
    unittest.main()
