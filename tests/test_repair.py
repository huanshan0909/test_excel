# -*- coding: utf-8 -*-
"""Scenario tests for repair_result_times.py. Run: python -m unittest discover -s tests -v

Most tests damage a copy of the sample report in a known way and require the tool to restore the
original bytes exactly, so a pass means the times are right and nothing else was touched.
"""
import importlib.util
import re
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location("repair_result_times", str(PROJECT / "repair_result_times.py"))
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)

STAMP = re.compile(r"\d{4}/\d\d/\d\d_\d\d:\d\d:\d\d")
FORMAT = "%Y/%m/%d_%H:%M:%S"
HEADER_ROWS = 8


def shift_stamps(line, seconds):
    return STAMP.sub(lambda m: (datetime.strptime(m.group(), FORMAT)
                                + timedelta(seconds=seconds)).strftime(FORMAT), line)


def shift_clock(text, seconds):
    minute, rest = text.split(":")
    tenths = (int(minute) * 600 + round(float(rest) * 10) + seconds * 10) % 36000
    return "%02d:%02d.%d" % (tenths // 600, tenths // 10 % 60, tenths % 10)


def shift_story(path, seconds, first_step=1):
    lines = path.read_bytes().decode("utf-8-sig").split("\r\n")
    for number in range(first_step, len(lines) - 1):
        cells = lines[number].split(",")
        cells[2] = shift_clock(cells[2], seconds)
        lines[number] = ",".join(cells)
    path.write_bytes(("\ufeff" + "\r\n".join(lines)).encode("utf-8"))


def snapshot(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*"))
            if p.is_file() and ".time_repair_backups" not in p.parts}


class RepairCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / "report"
        self.root.mkdir()
        summary_src = PROJECT / "Summary.csv"
        if not summary_src.is_file():
            summary_src = PROJECT / "tests" / "fixtures" / "Summary.csv"
        shutil.copy2(str(summary_src), str(self.root / "Summary.csv"))
        shutil.copytree(str(PROJECT / "result"), str(self.root / "result"),
                        ignore=shutil.ignore_patterns(".*"))
        self.original = snapshot(self.root)
        self.summary = self.root / "Summary.csv"

    def tearDown(self):
        self.temp.cleanup()

    def summary_lines(self):
        return self.summary.read_bytes().decode("utf-8-sig").split("\r\n")

    def write_summary(self, lines):
        self.summary.write_bytes(("\ufeff" + "\r\n".join(lines)).encode("utf-8"))

    def story_path(self, line):
        cells = line.split(",")
        return self.root / "result" / cells[3] / cells[4] / (cells[5] + ".csv")

    def seamless_row(self, after=30):
        """A data row that starts in the same second in which the previous row ends."""
        lines = self.summary_lines()
        for number in range(HEADER_ROWS + after, len(lines) - 1):
            if lines[number].split(",")[7] == lines[number - 1].split(",")[8]:
                return number
        raise AssertionError("no seamless row")

    def plan(self, target=None, **options):
        return tool.build_plan(str(target or self.root), tool.Options(**options))

    def assert_restored(self, plan):
        self.assertEqual(plan.errors, [])
        plan.apply()
        self.assertEqual(plan.status, "applied")
        now = snapshot(self.root)
        different = [name for name in self.original if now.get(name) != self.original[name]]
        self.assertEqual(different, [])
        again = self.plan()
        self.assertEqual(again.changed_documents(), [])


class HealthyData(RepairCase):
    def test_report_folder_needs_no_change(self):
        plan = self.plan()
        self.assertEqual((plan.errors, plan.warnings(), plan.changed_documents()), ([], [], []))
        self.assertEqual((plan.summary_rows, len(plan.story_owners), plan.story_rows), (248, 248, 1202))

    def test_result_subfolder_finds_sibling_summary(self):
        plan = self.plan(self.root / "result")
        self.assertEqual((plan.errors, plan.warnings(), plan.changed_documents()), ([], [], []))
        self.assertEqual(len(plan.story_owners), 248)

    def test_exact_mode_makes_every_row_add_up(self):
        plan = self.plan(exact=True)
        plan.apply()
        for line in self.summary_lines()[HEADER_ROWS:-1]:
            cells = line.split(",")
            h, m, s = map(int, cells[6].split(":"))
            spent = datetime.strptime(cells[8], FORMAT) - datetime.strptime(cells[7], FORMAT)
            self.assertEqual(spent.total_seconds(), h * 3600 + m * 60 + s)
        self.assertEqual(self.plan(exact=True).changed_documents(), [])


class DamagedTimes(RepairCase):
    def damage_from(self, number, seconds, stories=True, summary=True):
        lines = self.summary_lines()
        for index in range(number, len(lines) - 1):
            if stories:
                shift_story(self.story_path(lines[index]), seconds)
            if summary:
                lines[index] = shift_stamps(lines[index], seconds)
        self.write_summary(lines)

    def test_time_runs_backwards(self):
        self.damage_from(self.seamless_row(), -3600)
        self.assert_restored(self.plan())

    def test_long_pause_between_stories(self):
        self.damage_from(self.seamless_row(100), 5400)
        self.assert_restored(self.plan())

    def test_two_faults_in_one_report(self):
        first = self.seamless_row(20)
        self.damage_from(first, 900)
        self.damage_from(self.seamless_row(first - HEADER_ROWS + 40), -7200)
        self.assert_restored(self.plan())

    def test_summary_moved_but_steps_left_behind(self):
        self.damage_from(self.seamless_row(), 1234, stories=False)
        self.assert_restored(self.plan())

    def test_one_story_out_of_step_with_summary(self):
        shift_story(self.story_path(self.summary_lines()[HEADER_ROWS + 60]), 125)
        self.assert_restored(self.plan())

    def test_stall_inside_a_story(self):
        shift_story(self.story_path(self.summary_lines()[HEADER_ROWS + 70]), 300, first_step=3)
        self.assert_restored(self.plan())

    def test_reversal_inside_a_story(self):
        shift_story(self.story_path(self.summary_lines()[HEADER_ROWS + 70]), -40, first_step=3)
        self.assert_restored(self.plan())

    def test_wrong_completed_time(self):
        lines = self.summary_lines()
        cells = lines[HEADER_ROWS + 5].split(",")
        cells[8] = shift_stamps(cells[8], 777)
        lines[HEADER_ROWS + 5] = ",".join(cells)
        self.write_summary(lines)
        self.assert_restored(self.plan())

    def test_unreadable_start_time_continues_the_chain(self):
        number = self.seamless_row()
        lines = self.summary_lines()
        cells = lines[number].split(",")
        cells[7] = "N/A"
        lines[number] = ",".join(cells)
        self.write_summary(lines)
        self.assert_restored(self.plan())

    def test_report_crossing_midnight(self):
        lines = self.summary_lines()
        for index in range(HEADER_ROWS, len(lines) - 1):
            lines[index] = shift_stamps(lines[index], 22 * 3600)
        self.write_summary(lines)
        self.original = snapshot(self.root)
        self.assertEqual(self.plan().changed_documents(), [])
        self.damage_from(self.seamless_row(60), -1800)
        self.assert_restored(self.plan())


class OtherLayouts(RepairCase):
    def test_other_extensions_flat_folder_and_renamed_summary(self):
        flat = Path(self.temp.name) / "flat"
        flat.mkdir()
        lines = self.summary_lines()
        for line in lines[HEADER_ROWS:-1]:
            cells = line.split(",")
            shutil.copy2(str(self.story_path(line)), str(flat / "{0}__{1}.txt".format(cells[4], cells[5])))
        number = self.seamless_row()
        for index in range(number, len(lines) - 1):
            lines[index] = shift_stamps(lines[index], -600)
        (flat / "overview.dat").write_bytes(("\ufeff" + "\r\n".join(lines)).encode("utf-8"))
        (flat / "notes.txt").write_text("not a table", encoding="utf-8")
        plan = self.plan(flat)
        self.assertEqual((plan.errors, plan.warnings()), ([], []))
        self.assertEqual(len(plan.story_owners), 248)
        plan.apply()
        self.assertEqual((flat / "overview.dat").read_bytes(), self.original["Summary.csv"])
        for line in lines[HEADER_ROWS:-1]:
            cells = line.split(",")
            name = "result/{0}/{1}/{2}.csv".format(cells[3], cells[4], cells[5])
            self.assertEqual((flat / "{0}__{1}.txt".format(cells[4], cells[5])).read_bytes(), self.original[name])

    def test_shift_jis_semicolons_and_reordered_columns(self):
        lines = self.summary_lines()
        number = self.seamless_row()
        expected = {}
        for index, line in enumerate(lines[HEADER_ROWS - 1:-1], HEADER_ROWS - 1):
            cells = line.split(",")
            reordered = ";".join([cells[9], cells[8], cells[7]] + cells[:7])
            expected[index] = reordered
            if index >= number:
                reordered = shift_stamps(reordered, 4000)
            lines[index] = reordered
        self.summary.write_bytes("\r\n".join(lines).encode("cp932"))
        story = self.story_path(self.summary_lines_from(expected, number))
        story.write_bytes(story.read_bytes().decode("utf-8-sig").encode("cp932"))
        plan = self.plan()
        self.assertEqual((plan.errors, plan.warnings()), ([], []))
        plan.apply()
        after = self.summary.read_bytes().decode("cp932").split("\r\n")
        for index, line in expected.items():
            self.assertEqual(after[index], line)
        self.assertEqual(plan.documents[story].encoding, "cp932")

    def summary_lines_from(self, expected, number):
        cells = expected[number].split(";")
        return ",".join(cells[3:] + [cells[2], cells[1], cells[0]])

    def test_single_file_with_full_timestamps(self):
        table = Path(self.temp.name) / "run.log"
        table.write_text(
            "run 17\n"
            "Step\tStart\tEnd\tDuration\n"
            "1\t2026-11-13 10:00:00.250\t2026-11-13 10:00:05.250\t5\n"
            "2\t2026-11-13 09:00:00.000\t2026-11-13 09:00:02.500\t2.5\n"
            "3\t2026-11-13 09:00:03.000\t2026-11-13 09:10:00.000\t1.5s\n"
            "total\t\t\t\n", encoding="utf-8")
        plan = self.plan(table)
        self.assertEqual(plan.errors, [])
        plan.apply()
        self.assertEqual(table.read_text(encoding="utf-8").splitlines()[2:5], [
            "1\t2026-11-13 10:00:00.250\t2026-11-13 10:00:05.250\t5",
            "2\t2026-11-13 10:00:05.250\t2026-11-13 10:00:07.750\t2.5",
            "3\t2026-11-13 10:00:08.250\t2026-11-13 10:00:09.750\t1.5s",
        ])

    def test_time_only_treats_each_table_alone(self):
        story = self.story_path(self.summary_lines()[HEADER_ROWS + 70])
        shift_story(story, 300, first_step=3)
        plan = self.plan(time_only=True)
        self.assertEqual([d.path for d in plan.changed_documents()], [story])
        self.assert_restored(plan)


class Problems(RepairCase):
    def test_missing_and_empty_stories_do_not_stop_the_rest(self):
        lines = self.summary_lines()
        number = self.seamless_row()
        missing, empty = self.story_path(lines[number + 3]), self.story_path(lines[number + 5])
        missing.unlink()
        empty.write_bytes(empty.read_bytes().split(b"\r\n")[0] + b"\r\n")
        expected = self.summary.read_bytes()
        for index in range(number, len(lines) - 1):
            shift_story(self.story_path(lines[index]), -3600) if self.story_path(lines[index]).exists() and self.story_path(lines[index]) != empty else None
            lines[index] = shift_stamps(lines[index], -3600)
        self.write_summary(lines)
        plan = self.plan()
        self.assertEqual(plan.errors, [])
        self.assertEqual(sorted(w["code"] for w in plan.warnings()), ["story_empty", "story_unlinked"])
        plan.apply()
        self.assertEqual(self.summary.read_bytes(), expected)
        strict = self.plan(strict=True)
        self.assertEqual(strict.changed_documents(), [])

    def test_strict_refuses_to_write_with_warnings(self):
        self.story_path(self.summary_lines()[HEADER_ROWS + 3]).unlink()
        self.damage = self.seamless_row()
        lines = self.summary_lines()
        lines[self.damage] = shift_stamps(lines[self.damage], 999)
        self.write_summary(lines)
        before = snapshot(self.root)
        plan = self.plan(strict=True)
        with self.assertRaises(tool.RepairError):
            plan.apply()
        self.assertEqual(snapshot(self.root), before)

    def test_steps_longer_than_summary_duration_are_reported_not_squeezed(self):
        line = self.summary_lines()[HEADER_ROWS + 40]
        story = self.story_path(line)
        text = story.read_bytes().decode("utf-8-sig").split("\r\n")
        cells = text[1].split(",")
        cells[3] = "01:30.0"
        text[1] = ",".join(cells)
        story.write_bytes(("\ufeff" + "\r\n".join(text)).encode("utf-8"))
        plan = self.plan()
        self.assertEqual(plan.errors, [])
        self.assertIn("story_span_conflict", [w["code"] for w in plan.warnings()])
        plan.apply()
        self.assertEqual(self.summary_lines()[HEADER_ROWS + 40].split(",")[6], line.split(",")[6])
        after = story.read_bytes().decode("utf-8-sig").split("\r\n")
        self.assertEqual([row.split(",")[3] for row in after[1:-1]],
                         [row.split(",")[3] for row in text[1:-1]])
        self.assertEqual(self.plan().changed_documents(), [])

    def test_steps_shorter_than_summary_duration_get_even_waits(self):
        line = self.summary_lines()[HEADER_ROWS + 40]
        story = self.story_path(line)
        text = story.read_bytes().decode("utf-8-sig").split("\r\n")
        number = next(n for n in range(1, len(text) - 2) if text[n].split(",")[3] > "00:03")
        cells = text[number].split(",")
        minute, second = cells[3].split(":")
        cells[3] = "%s:%04.1f" % (minute, float(second) - 1.2)
        text[number] = ",".join(cells)
        story.write_bytes(("﻿" + "\r\n".join(text)).encode("utf-8"))
        shift_story(story, -1, first_step=number + 1)
        damaged = story.read_bytes().decode("utf-8-sig").split("\r\n")
        plan = self.plan()
        self.assertEqual((plan.errors, plan.warnings()), ([], []))
        self.assertIn("story_wait_reconciled", [e["code"] for e in plan.events])
        plan.apply()
        after = story.read_bytes().decode("utf-8-sig").split("\r\n")
        self.assertEqual([row.split(",")[3] for row in after[1:-1]],
                         [row.split(",")[3] for row in damaged[1:-1]])
        self.assertEqual(after[1].split(",")[2], damaged[1].split(",")[2])
        self.assertEqual(self.summary.read_bytes(), self.original["Summary.csv"])
        self.assertEqual(self.plan().changed_documents(), [])

    def test_workbooks_and_binary_files_are_reported_or_ignored(self):
        (self.root / "result" / "Summary.xlsx").write_bytes(b"PK\x03\x04" + b"\x00" * 64)
        (self.root / "result" / "shot.png").write_bytes(b"\x89PNG\r\n\x1a\n" + bytes(range(256)))
        plan = self.plan()
        self.assertEqual(plan.errors, [])
        self.assertEqual([w["code"] for w in plan.warnings()], ["workbook_skipped"])
        self.assertEqual(plan.changed_documents(), [])

    def test_backup_restores_the_damaged_input(self):
        number = self.seamless_row()
        lines = self.summary_lines()
        for index in range(number, len(lines) - 1):
            shift_story(self.story_path(lines[index]), 2000)
            lines[index] = shift_stamps(lines[index], 2000)
        self.write_summary(lines)
        damaged = snapshot(self.root)
        plan = self.plan()
        plan.apply()
        for document in plan.changed_documents():
            relative = document.path.relative_to(self.root)
            self.assertEqual((plan.backup_path / relative).read_bytes(), damaged[relative.as_posix()])
        self.assertTrue((plan.backup_path / "repair_report.json").is_file())


if __name__ == "__main__":
    unittest.main()
