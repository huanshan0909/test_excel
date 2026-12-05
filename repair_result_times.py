#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Repair Summary/Story CSV timestamps using only the Python 3.7+ standard library.

ExecutionTime values are never changed. Run without --apply to inspect a plan.
"""

import argparse
import codecs
import csv
import difflib
import io
import json
import os
import posixpath
import re
import shutil
import sys
import tempfile
import unicodedata
import uuid
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path


# ==============================================================================
# 用户配置区 (User Configuration)
# ------------------------------------------------------------------------------
# 您可以直接在此修改路径和参数，然后直接运行本脚本（如 python repair_result_times.py）。
# 同时也支持命令行传参（命令行传入的参数会覆盖此处的默认值）。
# ==============================================================================

# 1. 待修正的 result 文件夹路径（支持绝对路径或相对路径）
#    例如: r"D:\Project\test_excel\result" 或 "result"
TARGET_DIR = Path(__file__).resolve().parent / "result"

# 2. 是否正式应用修改并写入文件：
#    False: 预览模式（Dry Run），仅扫描和打印计划，不改动任何原始 CSV 文件（推荐先预览）
#    True : 正式模式，执行前会自动全量备份，并将修改写入 CSV 文件
APPLY_CHANGES = False

# 3. 详细 JSON 报告保存路径（设为 None 或 "" 则不生成独立 JSON 报告）
#    例如: r"D:\Project\test_excel\repair_report.json"
REPORT_PATH = None

# 4. 允许的最大正常步骤/用例等待间隔（秒），默认 30 秒
MAX_GAP_SECONDS = 30

# 5. 异常间隔（时间倒序或超时等待）替换为多少秒，默认 0 秒
REPLACEMENT_GAP_SECONDS = 0

# 6. 时间链接续模式：
#    "device": 按设备分别独立串联时间线（推荐，适用于多设备并行测试）
#    "all"   : 将 Summary 中所有用例串为一条全局时间线
CHAIN_BY = "device"

# 7. 指定 CSV 编码（如 "utf-8"、"gb18030"、"cp932" 等；设为 None 则自动检测编码）
ENCODING = None

# 8. 是否打印详细的每个时间单元格变更明细
VERBOSE = False

# 9. True: 结束时间一律 = 开始时间 + 执行耗时
#    False（默认）: 汇总按整秒截断时，允许结束时间比“开始 + 耗时”多 1 个单位，与真实导出一致
EXACT_EQUATION = False

# 10. True: 只要出现警告（找不到明细、耗时冲突等）就不写入任何文件
STRICT = False

# ==============================================================================


SECOND_US = 1000000
DAY_US = 86400 * SECOND_US
BACKUP_DIR = ".time_repair_backups"
WORKBOOK_SUFFIXES = {".xlsx", ".xlsm", ".xlsb", ".xls", ".ods"}
BINARY_SUFFIXES = {
    ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".ico", ".webp", ".tif", ".tiff",
    ".mp4", ".avi", ".mov", ".mkv", ".wmv", ".wav", ".mp3", ".ogg",
    ".zip", ".7z", ".rar", ".gz", ".tar", ".pdf", ".doc", ".docx", ".ppt", ".pptx",
    ".exe", ".dll", ".pdb", ".pyc", ".pyo", ".so", ".dylib",
}
EMPTY_VALUES = {"", "-", "--", "n/a", "na", "none", "null"}
SKIP_VALUES = {"skip", "skipped", "スキップ", "跳过", "跳過"}
TOTAL_ROW_LABELS = {
    "total", "summary", "avg", "average", "min", "max",
    "合计", "总计", "汇总", "统计", "平均", "総計", "合計",
}
AMPM_PATTERN = r"AM|PM|上午|下午|午前|午後"
TIMESTAMP_RE = re.compile(
    r"^(?P<year>\d{4})(?P<sep>[/\-.])(?P<month>\d{1,2})"
    r"(?P=sep)(?P<day>\d{1,2})(?P<join>[_T]|\s+)"
    r"(?:(?P<pre_ampm>" + AMPM_PATTERN + r")(?P<pre_space>\s*))?"
    r"(?P<hour>\d{1,2}):(?P<minute>\d{1,2})"
    r"(?::(?P<second>\d{1,2})(?P<fraction>[.,]\d{1,9})?)?"
    r"(?:(?P<post_space>\s*)(?P<post_ampm>" + AMPM_PATTERN + r"))?"
    r"(?P<tz>Z|[+-]\d{2}:?\d{2})?$",
    re.IGNORECASE,
)
CJK_TIMESTAMP_RE = re.compile(
    r"^(?P<year>\d{4})年(?P<month>\d{1,2})月(?P<day>\d{1,2})日(?P<join>\s*)"
    r"(?:(?P<pre_ampm>" + AMPM_PATTERN + r")(?P<pre_space>\s*))?"
    r"(?:"
    r"(?P<hour>\d{1,2}):(?P<minute>\d{1,2})(?::(?P<second>\d{1,2})(?P<fraction>[.,]\d{1,9})?)?"
    r"|"
    r"(?P<cjk_hour>\d{1,2})(?P<hour_unit>[时時])(?P<cjk_minute>\d{1,2})分"
    r"(?:(?P<cjk_second>\d{1,2})(?P<cjk_fraction>[.,]\d{1,9})?秒)?"
    r")"
    r"(?:(?P<post_space>\s*)(?P<post_ampm>" + AMPM_PATTERN + r"))?$",
    re.IGNORECASE,
)
SHORT_TIME_RE = re.compile(
    r"^(?:(?P<hour>\d{1,2}):)?(?P<minute>\d{1,2}):(?P<second>\d{1,2})"
    r"(?P<fraction>[.,]\d{1,9})?$"
)
DURATION_TOKEN_RE = re.compile(
    r"(\d+(?:[.,]\d+)?)\s*(milliseconds?|msecs?|ms|毫秒|ミリ秒|seconds?|secs?|s|秒|"
    r"minutes?|mins?|m|分钟|分鐘|分|hours?|hrs?|h|小时|小時|時間|时|時|days?|d|天|日)",
    re.IGNORECASE,
)
ALIASES = {
    "start": ("StartTime", "Start", "StartedAt", "BeginTime", "开始时间", "开始", "起始时间",
              "開始時間", "開始時刻", "開始日時"),
    "end": (
        "CompletedTime", "CompleteTime", "CompletionTime", "EndTime",
        "FinishTime", "FinishedAt", "End", "结束时间", "結束時間", "完成时间", "完成時間",
        "終了時間", "終了時刻", "終了日時", "完了時間",
    ),
    "duration": (
        "ExecutionTime", "ExecuteTime", "Duration", "执行时间",
        "執行時間", "実行時間", "执行耗时", "耗时", "用时", "Elapsed", "ElapsedTime",
        "所要時間", "経過時間",
    ),
    "device": ("DeviceName", "Device", "设备名称", "设备名", "デバイス名"),
    "scenario": ("Scenario", "场景", "シナリオ"),
    "suite": ("Suite", "测试套件", "スイート"),
    "story": ("Story", "测试用例", "ストーリー"),
    "report": ("Report", "ReportPath", "报告", "报告路径"),
    "result": ("Result", "执行结果", "実行結果", "執行結果"),
    "step": ("Step", "StepNo", "StepNumber", "步骤编号", "步骤", "步骤号", "ステップ番号", "ステップ"),
}


class RepairError(Exception):
    """A data or I/O problem that must be reported instead of guessed."""


def normal_header(value):
    # Full-width letters, spacing, separators and a trailing unit such as "(s)" do not matter.
    value = unicodedata.normalize("NFKC", value.lstrip("\ufeff"))
    value = re.sub(r"[(\[][^)\]]{0,12}[)\]]\s*$", "", value)
    return re.sub(r"[\s_\-./:]+", "", value).casefold()


HEADER_ROLES = {
    normal_header(alias): role
    for role, aliases in ALIASES.items()
    for alias in aliases
}


def columns_for(row):
    columns, duplicates = {}, set()
    for index, value in enumerate(row):
        role = HEADER_ROLES.get(normal_header(value))
        if role is not None:
            if role in columns:
                duplicates.add(role)
            else:
                columns[role] = index
    return columns, duplicates


def find_header(rows):
    for index, row in enumerate(rows):
        columns, duplicates = columns_for(row)
        if {"start", "duration"}.issubset(columns) or {"start", "end"}.issubset(columns):
            kind = "summary" if "end" in columns and "step" not in columns else "story"
            return kind, index, columns, duplicates
    return "other", None, {}, set()


def _normalize_time_text(text):
    return unicodedata.normalize("NFKC", str(text).strip())


def _fraction_to_us(fraction):
    if not fraction:
        return 0
    digits = fraction[1:]
    value = Decimal("0." + digits) * SECOND_US
    return int(value.to_integral_value(rounding=ROUND_HALF_UP))


def _match_full_timestamp(text):
    clean = _normalize_time_text(text)
    match = TIMESTAMP_RE.fullmatch(clean)
    if match:
        fields = match.groupdict()
        if fields["pre_ampm"] and fields["post_ampm"]:
            return None, None
        return "std", fields
    cjk_match = CJK_TIMESTAMP_RE.fullmatch(clean)
    if cjk_match:
        fields = cjk_match.groupdict()
        if fields["pre_ampm"] and fields["post_ampm"]:
            return None, None
        return "cjk", fields
    return None, None


def is_full_timestamp(text):
    return _match_full_timestamp(text)[0] is not None


def is_short_time(text):
    return SHORT_TIME_RE.fullmatch(_normalize_time_text(text)) is not None


def _ampm_pair(token):
    lower = token.casefold()
    if lower in ("am", "pm"):
        return ("AM", "PM") if token.isupper() else ("am", "pm")
    if token in ("上午", "下午"):
        return ("上午", "下午")
    if token in ("午前", "午後"):
        return ("午前", "午後")
    return ("AM", "PM")


def _apply_ampm(hour, ampm_token):
    if not ampm_token:
        return hour
    is_pm = ampm_token.casefold() in ("pm", "下午", "午後")
    if is_pm:
        return hour + 12 if hour < 12 else hour
    return 0 if hour == 12 else hour


def seconds_to_us(text):
    try:
        value = Decimal(_normalize_time_text(text).replace(",", "."))
        if not value.is_finite() or value < 0:
            raise RepairError("时间必须是有限的非负数：{0!r}".format(text))
        microseconds = (value * SECOND_US).to_integral_value(rounding=ROUND_HALF_UP)
        return int(microseconds)
    except (InvalidOperation, ValueError, OverflowError):
        raise RepairError("无法识别秒数：{0!r}".format(text))


def _parse_compound_duration(value):
    matches = list(DURATION_TOKEN_RE.finditer(value))
    if not matches:
        return None
    cursor = 0
    for match in matches:
        gap = value[cursor:match.start()]
        if re.sub(r"[\s,]+", "", gap):
            return None
        cursor = match.end()
    if re.sub(r"[\s,]+", "", value[cursor:]):
        return None
    total_us = Decimal(0)
    for match in matches:
        num = Decimal(match.group(1).replace(",", "."))
        unit = match.group(2).casefold()
        if unit in ("ms", "msec", "msecs", "millisecond", "milliseconds", "毫秒", "ミリ秒"):
            scale = Decimal(1000)
        elif unit in ("s", "sec", "secs", "second", "seconds", "秒"):
            scale = Decimal(SECOND_US)
        elif unit in ("m", "min", "mins", "minute", "minutes", "分", "分钟", "分鐘"):
            scale = Decimal(60 * SECOND_US)
        elif unit in ("h", "hr", "hrs", "hour", "hours", "时", "時", "小时", "小時", "時間"):
            scale = Decimal(3600 * SECOND_US)
        else:
            scale = Decimal(DAY_US)
        total_us += num * scale
    return int(total_us.to_integral_value(rounding=ROUND_HALF_UP))


def parse_duration(text, skipped=False):
    value = _normalize_time_text(text)
    if value.casefold() in EMPTY_VALUES:
        if skipped:
            return 0
        raise RepairError("执行耗时为空或缺失：{0!r}".format(text))
    days = 0
    day_match = re.fullmatch(r"(\d+)\s+days?,?\s+(.+)", value, re.IGNORECASE)
    if day_match:
        days, value = int(day_match.group(1)), day_match.group(2)
    else:
        compound = _parse_compound_duration(value)
        if compound is not None:
            return compound
    value = re.sub(r"\s*(?:s|sec|secs|seconds|秒)$", "", value, flags=re.IGNORECASE)
    parts = value.split(":")
    if len(parts) == 1 and days == 0:
        return seconds_to_us(value)
    if len(parts) not in (2, 3):
        raise RepairError("无法识别执行耗时：{0!r}".format(text))
    if not all(re.fullmatch(r"\d+", item) for item in parts[:-1]):
        raise RepairError("无法识别执行耗时：{0!r}".format(text))
    last_us = seconds_to_us(parts[-1])
    if last_us >= 60 * SECOND_US:
        raise RepairError("执行耗时的秒数必须小于 60：{0!r}".format(text))
    if len(parts) == 2:
        total = int(parts[0]) * 60 * SECOND_US + last_us
    else:
        if int(parts[1]) >= 60:
            raise RepairError("执行耗时的分钟必须小于 60：{0!r}".format(text))
        total = (int(parts[0]) * 3600 + int(parts[1]) * 60) * SECOND_US + last_us
    return days * DAY_US + total


def us_text(value):
    sign = "-" if value < 0 else ""
    whole, fraction = divmod(abs(value), SECOND_US)
    suffix = "." + str(fraction).zfill(6).rstrip("0") if fraction else ""
    return sign + str(whole) + suffix


def delta_us(value):
    return value.days * DAY_US + value.seconds * SECOND_US + value.microseconds


def add_us(value, duration):
    try:
        return value + timedelta(microseconds=duration)
    except OverflowError:
        raise RepairError("执行耗时使日期超出了 Python 支持的范围")


def parse_timestamp(text, date_hint=None):
    kind, fields = _match_full_timestamp(text)
    if kind is not None:
        is_cjk_time = kind == "cjk" and fields.get("cjk_hour") is not None
        hour_str = fields["cjk_hour"] if is_cjk_time else fields["hour"]
        minute_str = fields["cjk_minute"] if is_cjk_time else fields["minute"]
        second_str = fields["cjk_second"] if is_cjk_time else fields["second"]
        fraction = fields["cjk_fraction"] if is_cjk_time else fields["fraction"]
        ampm = fields["pre_ampm"] or fields["post_ampm"]
        hour = _apply_ampm(int(hour_str), ampm)
        minute = int(minute_str)
        second = int(second_str) if second_str is not None else 0
        microsecond = _fraction_to_us(fraction)
        try:
            if hour == 24 and minute == 0 and second == 0 and microsecond == 0 and not ampm:
                return datetime(int(fields["year"]), int(fields["month"]), int(fields["day"])) + timedelta(days=1)
            base = datetime(int(fields["year"]), int(fields["month"]), int(fields["day"]), hour, minute, second)
            return add_us(base, microsecond) if microsecond else base
        except ValueError as exc:
            raise RepairError("无效的日期时间 {0!r}：{1}".format(text, exc))

    text_clean = _normalize_time_text(text)
    short_match = SHORT_TIME_RE.fullmatch(text_clean)
    if short_match and date_hint is not None:
        fields = short_match.groupdict()
        microsecond = _fraction_to_us(fields["fraction"])
        has_hour = fields["hour"] is not None
        hour = int(fields["hour"]) if has_hour else date_hint.hour
        minute = int(fields["minute"])
        second = int(fields["second"])
        try:
            if has_hour and hour == 24 and minute == 0 and second == 0 and microsecond == 0:
                clock = date_hint.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
            else:
                clock = date_hint.replace(hour=hour, minute=minute, second=second, microsecond=0)
                if microsecond:
                    clock = add_us(clock, microsecond)
            period = DAY_US if has_hour else 3600 * SECOND_US
            offset = delta_us(clock - date_hint)
            if offset > period // 2:
                return add_us(clock, -period)
            if offset < -period // 2:
                return add_us(clock, period)
            return clock
        except ValueError as exc:
            raise RepairError("无效的时间 {0!r}：{1}".format(text, exc))

    raise RepairError(
        "无法识别日期时间：{0!r}；应类似 2026/11/13_00:46:58 或 49:13.6".format(text)
    )


def _format_fraction(microsecond, old_fraction):
    needed = len(str(microsecond).zfill(6).rstrip("0")) if microsecond else 0
    precision = max(len(old_fraction) - 1 if old_fraction else 0, needed)
    if not precision:
        return ""
    sep = old_fraction[0] if old_fraction else "."
    return sep + str(microsecond).zfill(6).ljust(precision, "0")[:precision]


def format_timestamp(value, template, fallback="2026/01/01_00:00:00"):
    leading = template[:len(template) - len(template.lstrip())]
    trailing = template[len(template.rstrip()):]
    clean_template = _normalize_time_text(template)
    short_match = SHORT_TIME_RE.fullmatch(clean_template)
    if short_match:
        fields = short_match.groupdict()
        if fields["hour"] is not None:
            result = "{0}:{1}:{2}".format(
                str(value.hour).zfill(len(fields["hour"])),
                str(value.minute).zfill(len(fields["minute"])),
                str(value.second).zfill(len(fields["second"])),
            )
        else:
            result = "{0}:{1}".format(
                str(value.minute).zfill(len(fields["minute"])),
                str(value.second).zfill(len(fields["second"])),
            )
        result += _format_fraction(value.microsecond, fields["fraction"])
        return leading + result + trailing

    kind, fields = _match_full_timestamp(template)
    if kind is None:
        kind, fields = _match_full_timestamp(fallback)
    if kind is None:
        raise RepairError("没有可用于输出的完整日期时间格式")

    is_cjk_time = kind == "cjk" and fields.get("cjk_hour") is not None
    hour_tpl = fields["cjk_hour"] if is_cjk_time else fields["hour"]
    minute_tpl = fields["cjk_minute"] if is_cjk_time else fields["minute"]
    second_tpl = fields["cjk_second"] if is_cjk_time else fields["second"]
    old_fraction = fields["cjk_fraction"] if is_cjk_time else fields["fraction"]
    ampm_token = fields["pre_ampm"] or fields["post_ampm"]

    display_hour = value.hour
    rendered_ampm = ""
    if ampm_token:
        am_lbl, pm_lbl = _ampm_pair(ampm_token)
        rendered_ampm = pm_lbl if value.hour >= 12 else am_lbl
        if int(hour_tpl) == 0:
            display_hour = value.hour % 12
        else:
            display_hour = value.hour % 12 or 12

    if kind == "cjk":
        date_part = "{0}年{1}月{2}日".format(
            str(value.year).zfill(len(fields["year"])),
            str(value.month).zfill(len(fields["month"])),
            str(value.day).zfill(len(fields["day"])),
        )
    else:
        date_part = "{0}{1}{2}{1}{3}".format(
            str(value.year).zfill(len(fields["year"])),
            fields["sep"],
            str(value.month).zfill(len(fields["month"])),
            str(value.day).zfill(len(fields["day"])),
        )

    include_seconds = second_tpl is not None or value.second != 0 or value.microsecond != 0
    sec_width = len(second_tpl) if second_tpl is not None else 2
    frac_text = _format_fraction(value.microsecond, old_fraction)
    if is_cjk_time:
        time_part = "{0}{1}{2}分".format(
            str(display_hour).zfill(len(hour_tpl)),
            fields["hour_unit"],
            str(value.minute).zfill(len(minute_tpl)),
        )
        if include_seconds:
            time_part += "{0}{1}秒".format(str(value.second).zfill(sec_width), frac_text)
    else:
        time_part = "{0}:{1}".format(
            str(display_hour).zfill(len(hour_tpl)),
            str(value.minute).zfill(len(minute_tpl)),
        )
        if include_seconds:
            time_part += ":{0}{1}".format(str(value.second).zfill(sec_width), frac_text)

    if fields["pre_ampm"]:
        time_part = rendered_ampm + (fields["pre_space"] or "") + time_part
    elif fields["post_ampm"]:
        time_part = time_part + (fields["post_space"] or "") + rendered_ampm
    tz = fields.get("tz") or ""
    result = date_part + (fields["join"] or "") + time_part + tz
    return leading + result + trailing


def record_spans(text, delimiter):
    """Locate raw fields so non-time CSV bytes, quoting and newlines stay intact."""
    records, fields = [], []
    field_start = record_start = position = 0
    quoted, prefix_spaces = False, True
    while position < len(text):
        character = text[position]
        if quoted:
            if character == '"':
                if position + 1 < len(text) and text[position + 1] == '"':
                    position += 2
                    continue
                quoted = False
        elif character == '"' and prefix_spaces:
            quoted = True
            prefix_spaces = False
        elif character == delimiter:
            fields.append((field_start, position))
            field_start = position + 1
            prefix_spaces = True
        elif character in "\r\n":
            if position != record_start:
                fields.append((field_start, position))
            records.append(fields)
            if character == "\r" and position + 1 < len(text) and text[position + 1] == "\n":
                position += 1
            record_start = field_start = position + 1
            fields, prefix_spaces = [], True
        elif character != " ":
            prefix_spaces = False
        position += 1
    if record_start < len(text):
        fields.append((field_start, len(text)))
        records.append(fields)
    return records


def encoding_candidates(raw, override):
    bom = b""
    detected = None
    for prefix, encoding in (
        (codecs.BOM_UTF8, "utf-8"),
        (codecs.BOM_UTF16_LE, "utf-16-le"),
        (codecs.BOM_UTF16_BE, "utf-16-be"),
    ):
        if raw.startswith(prefix):
            bom, detected = prefix, encoding
            break
    if override:
        try:
            name = codecs.lookup(override).name
        except LookupError:
            raise RepairError("未知编码：{0}".format(override))
        if name == "utf-8-sig":
            name = "utf-8"
        if name == "utf-16" and detected in ("utf-16-le", "utf-16-be"):
            name = detected
        if detected and name != detected:
            raise RepairError("指定编码 {0} 与文件 BOM 的 {1} 不一致".format(name, detected))
        return [(name, bom)]
    if detected:
        return [(detected, bom)]
    # latin-1 maps every byte, so an unknown legacy encoding still round-trips byte for byte.
    encodings = ["utf-8", "gb18030", "cp932", "latin-1"]
    if raw and raw.count(b"\x00") > len(raw) // 5:
        encodings = ["utf-16-le", "utf-16-be"] + encodings
    return [(encoding, b"") for encoding in encodings]


class CsvDocument:
    def __init__(self, path, raw, encoding, bom, text, delimiter, rows, header):
        self.path, self.original_bytes = path, raw
        self.encoding, self.bom, self.text, self.delimiter = encoding, bom, text, delimiter
        self.rows = rows
        self.kind, self.header_row, self.columns, duplicates = header
        if duplicates:
            raise RepairError("表头中存在重复的关键列：{0}".format(", ".join(sorted(duplicates))))
        self.spans = record_spans(text, delimiter)
        if len(self.spans) != len(rows) or any(
            len(spans) != len(row) for spans, row in zip(self.spans, rows)
        ):
            raise RepairError("CSV 结构无法可靠解析；未修改文件")
        self.changes = {}

    def value(self, row, role):
        column = self.columns.get(role)
        return self.rows[row][column] if column is not None and column < len(self.rows[row]) else ""

    def data_rows(self):
        if self.header_row is None:
            return
        for index in range(self.header_row + 1, len(self.rows)):
            if any(value.strip() for value in self.rows[index]):
                yield index

    def set_time(self, row, role, value):
        column = self.columns.get(role)
        if column is None:
            return
        if column >= len(self.rows[row]):
            raise RepairError("第 {0} 行缺少 {1} 列".format(row + 1, role))
        if value != self.rows[row][column]:
            self.changes[(row, column)] = value

    def output_bytes(self):
        replacements = []
        for (row, column), value in self.changes.items():
            start, end = self.spans[row][column]
            old_raw = self.text[start:end]
            prefix = old_raw[:len(old_raw) - len(old_raw.lstrip(" "))]
            if old_raw.lstrip(" ").startswith('"'):
                new_raw = prefix + '"' + value.replace('"', '""') + '"'
            else:
                output = io.StringIO(newline="")
                csv.writer(output, delimiter=self.delimiter, lineterminator="").writerow([value])
                new_raw = prefix + output.getvalue()
            replacements.append((start, end, new_raw))
        if not replacements:
            return self.original_bytes
        chunks, position = [], 0
        for start, end, value in sorted(replacements):
            chunks.extend((self.text[position:start], value))
            position = end
        chunks.append(self.text[position:])
        return self.bom + "".join(chunks).encode(self.encoding)


def looks_like_table(path, encoding):
    if path.suffix.casefold() in BINARY_SUFFIXES:
        return False
    # Look for field names with bounded memory, including after a long metadata section.
    with path.open("rb") as stream:
        prefix = stream.read(65536)
        if not prefix or prefix.startswith((b"PK\x03\x04", b"\xd0\xcf\x11\xe0", b"%PDF", b"\x89PNG")):
            return False
        for codec, bom in encoding_candidates(prefix, encoding):
            stream.seek(len(bom))
            decoder = codecs.getincrementaldecoder(codec)()
            found_roles = set()
            tail = ""
            try:
                for block in iter(lambda: stream.read(65536), b""):
                    sample = decoder.decode(block)
                    if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", sample):
                        break
                    compact = tail + normal_header(sample)
                    for role in ("start", "duration", "end"):
                        if role not in found_roles and any(
                            normal_header(alias) in compact for alias in ALIASES[role]
                        ):
                            found_roles.add(role)
                    if "start" in found_roles and ("duration" in found_roles or "end" in found_roles):
                        return True
                    tail = compact[-32:]
            except UnicodeError:
                continue
    return False


def load_csv(path, encoding=None):
    raw = path.read_bytes()
    best = None
    problem = None
    for preference, (codec, bom) in enumerate(encoding_candidates(raw, encoding)):
        try:
            text = raw[len(bom):].decode(codec)
            if text.encode(codec) != raw[len(bom):] or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", text):
                continue
        except UnicodeError:
            continue
        for delimiter in (",", "\t", ";", "|"):
            rows = []
            try:
                rows.extend(csv.reader(io.StringIO(text, newline=""), delimiter=delimiter,
                                       quotechar='"', skipinitialspace=True, strict=True))
            except csv.Error as exc:
                if find_header(rows)[0] != "other":
                    problem = str(exc)
                continue
            header = find_header(rows)
            if header[0] == "other":
                continue
            score = (len(header[2]), -preference)
            if best is None or score > best[0]:
                best = (score, codec, bom, text, delimiter, rows, header)
    if best is not None:
        return CsvDocument(path, raw, *best[1:])
    if problem:
        raise RepairError("发现时间表头，后续记录无法解析：" + problem)
    return None


def within_root(path, root):
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def normalized_path(text):
    return posixpath.normpath(text.strip().replace("\\", "/")).casefold()


class _ScopedIndex:
    def __init__(self, root, csv_paths):
        self.root = root
        self.paths = csv_paths
        self.relative = {}
        self.absolute = {}
        for path in csv_paths:
            self.relative.setdefault(normalized_path(path.relative_to(root).as_posix()), []).append(path)
            self.absolute.setdefault(normalized_path(path.as_posix()), []).append(path)

    def suffix_matches(self, suffix):
        suffix = normalized_path(suffix)
        return [
            path for relative, paths in self.relative.items()
            if relative == suffix or relative.endswith("/" + suffix)
            for path in paths
        ]

    def resolve_story(self, summary, row):
        report = summary.value(row, "report").strip()
        candidates = []
        if report:
            normalized = normalized_path(report)
            candidates.extend(self.absolute.get(normalized, []))
            absolute = normalized.startswith("/") or bool(re.match(r"^[a-z]:/", normalized))
            if not absolute:
                relative_parent = summary.path.parent.relative_to(self.root).as_posix()
                local = posixpath.normpath(posixpath.join(relative_parent, normalized))
                if local == ".." or local.startswith("../"):
                    raise RepairError("Report 路径超出了 result 目录：{0}".format(report))
                candidates.extend(self.relative.get(local, []))
                candidates.extend(self.relative.get(normalized, []))
            if not candidates:
                # Exported Report values start with the logical device, not the disk folder.
                device = normalized_path(summary.value(row, "device")) + "/"
                if normalized.startswith(device):
                    candidates.extend(self.suffix_matches(normalized[len(device):]))
            if not candidates:
                # A moved result folder may still contain its old absolute Report paths.
                candidates.extend([
                    path for relative, paths in self.relative.items()
                    if normalized.endswith("/" + relative) or normalized == relative
                    for path in paths
                ])
        if not candidates:
            story = summary.value(row, "story").strip()
            suite = summary.value(row, "suite").strip()
            scenario = summary.value(row, "scenario").strip()
            device = summary.value(row, "device").strip()
            hint = posixpath.basename(normalized_path(report)) if report else normalized_path(story)
            names = {hint, posixpath.splitext(hint)[0]}
            if story:
                names.add(normalized_path(story))
            # Prefer the most specific matching folder. A tie remains a conflict.
            matches = [p for p in self.paths if p.name.casefold() in names or p.stem.casefold() in names]
            parents = []
            if report:
                report_parts = normalized_path(report).split("/")[:-1]
                parents.extend("/".join(report_parts[i:]) for i in range(len(report_parts)))
            parents.extend("/".join(parts) for parts in ([device, scenario, suite], [scenario, suite], [suite])
                           if all(parts))
            for parent in parents:
                suffix = "/" + normalized_path(parent)
                scoped = [p for p in matches if ("/" + normalized_path(
                    p.parent.relative_to(self.root).as_posix())).endswith(suffix)]
                if scoped:
                    matches = scoped
                    break
            if not matches and story:
                # Flattened exports such as "01_Suite__02_Story.txt": the name ends with the story.
                key = normalized_path(story)
                matches = [p for p in self.paths if p.stem.casefold().endswith(key)]
                scoped = [p for p in matches if suite and normalized_path(suite) in normalized_path(
                    p.relative_to(self.root).as_posix())]
                matches = scoped or matches
            candidates.extend(matches)
        candidates = sorted(set(candidates), key=lambda path: str(path).casefold())
        if not candidates:
            raise RepairError("找不到对应的明细文件：{0}".format(report or summary.value(row, "story")))
        if len(candidates) != 1:
            raise RepairError("明细文件关联不唯一：{0}".format(
                ", ".join(str(path.relative_to(self.root)) for path in candidates)
            ))
        path = candidates[0]
        if not within_root(path, self.root):
            raise RepairError("Story CSV 实际位置超出了 result 目录：{0}".format(path))
        return path

    def fuzzy_candidates(self, summary, row, limit=3):
        report = summary.value(row, "report").strip()
        story = summary.value(row, "story").strip()
        suite = summary.value(row, "suite").strip()
        target_name = posixpath.basename(normalized_path(report)) if report else normalized_path(story)
        target_stem = posixpath.splitext(target_name)[0]
        pool = self.paths
        if suite:
            suite_key = normalized_path(suite)
            suite_pool = [p for p in self.paths if suite_key in normalized_path(p.parent.relative_to(self.root).as_posix())]
            if suite_pool:
                pool = suite_pool
        stems = {}
        for path in pool:
            stems.setdefault(path.stem.casefold(), []).append(path)
        close = difflib.get_close_matches(target_stem, list(stems.keys()), n=limit, cutoff=0.45)
        results = []
        for stem in close:
            for path in stems[stem]:
                results.append(str(path.relative_to(self.root)))
                if len(results) >= limit:
                    return results
        if suite and not results:
            results = [str(path.relative_to(self.root)) for path in pool[:limit]]
        return results


class ResultIndex:
    def __init__(self, root, csv_paths, summary_dirs=None):
        self.root = root
        self.paths = csv_paths
        self.summary_dirs = sorted(
            {Path(directory).resolve() for directory in (summary_dirs or ())},
            key=lambda directory: len(directory.parts),
            reverse=True,
        )
        scoped_buckets = {directory: [] for directory in self.summary_dirs}
        unowned = []
        for path in csv_paths:
            owner = None
            for directory in self.summary_dirs:
                if within_root(path, directory):
                    owner = directory
                    break
            if owner is not None:
                scoped_buckets[owner].append(path)
            else:
                unowned.append(path)
        self.scoped = {
            directory: _ScopedIndex(root, bucket)
            for directory, bucket in scoped_buckets.items() if bucket
        }
        self.unowned = _ScopedIndex(root, unowned)
        self.fallback = _ScopedIndex(root, csv_paths)

    def _scope_for(self, summary):
        if len(self.summary_dirs) <= 1:
            return self.fallback
        owner_dir = summary.path.parent.resolve()
        if owner_dir in self.scoped:
            return self.scoped[owner_dir]
        if self.unowned.paths:
            return self.unowned
        return self.fallback

    def resolve_story(self, summary, row):
        return self._scope_for(summary).resolve_story(summary, row)

    def fuzzy_candidates(self, summary, row, limit=3):
        return self._scope_for(summary).fuzzy_candidates(summary, row, limit=limit)


def fraction_digits(text):
    clean = _normalize_time_text(text)
    match = re.search(
        r"[.,](\d{1,9})(?:\s*(?:" + AMPM_PATTERN + r"))?(?:Z|[+-]\d{2}:?\d{2})?(?:秒)?$",
        clean,
        re.IGNORECASE,
    )
    return min(len(match.group(1)), 6) if match else 0


def unit_us(texts):
    """Smallest time step a column can express, e.g. 100000 for values like 49:13.6."""
    return 10 ** (6 - max([fraction_digits(text) for text in texts] or [0]))


def floor_time(value, unit):
    midnight = value.replace(hour=0, minute=0, second=0, microsecond=0)
    offset = delta_us(value - midnight)
    return add_us(midnight, offset - offset % unit)


def render_time(value, *templates):
    """Write a time in the notation of the first usable template cell."""
    for template in templates:
        if template and (is_full_timestamp(template) or is_short_time(template)):
            return format_timestamp(value, template)
    return value.strftime("%Y/%m/%d_%H:%M:%S")


class Options:
    def __init__(self, max_gap=30, replacement_gap=0, encoding=None, chain_by="device",
                 time_only=False, exact=False, strict=False,
                 ignore_long_gaps=False, ignored_breaks=None):
        self.max_gap_us = seconds_to_us(max_gap)
        self.replacement_gap_us = seconds_to_us(replacement_gap)
        if self.replacement_gap_us > self.max_gap_us:
            raise RepairError("replacement-gap 不能超过 max-gap")
        if chain_by not in ("device", "all"):
            raise RepairError("chain-by 只能是 device 或 all")
        self.encoding, self.chain_by = encoding, chain_by
        self.time_only = time_only
        # exact: CompletedTime is always StartTime + ExecutionTime, with no rounding allowance.
        # strict: any warning blocks --apply.
        self.exact, self.strict = exact, strict
        self.ignore_long_gaps = bool(ignore_long_gaps)
        self.ignored_breaks = set(ignored_breaks or ())


def detect_date_jump_days(gap_us):
    """Return signed day offset when a gap looks like a whole-day clock/date jump."""
    if abs(gap_us) < DAY_US - 120 * SECOND_US:
        return 0
    remainder = abs(gap_us) % DAY_US
    if remainder <= 120 * SECOND_US or DAY_US - remainder <= 120 * SECOND_US:
        days = int(round(gap_us / DAY_US))
        return days if days != 0 else 0
    return 0


class RepairPlan:
    def __init__(self, root, options, data_root=None, single_file=None, scan_root=None):
        self.root, self.options = root, options
        self.single_file = single_file
        self.data_root = data_root if data_root is not None else root
        self.scan_root = self.data_root if scan_root is None else scan_root
        self.sibling_summary = root / "Summary.csv" if self.data_root != root else None
        self.documents, self.used_paths = {}, set()
        self.events, self.errors, self.csv_paths = [], [], []
        self.ignored_events, self.row_details = [], {}
        self.file_count = self.summary_rows = self.story_rows = 0
        self.summary_paths, self.story_owners = [], {}
        self.status, self.backup_path = "preview", None

    def event(self, code, path, row, message, level="info", **details):
        item = {"code": code, "level": level, "file": str(path),
                "row": row + 1 if row is not None else None, "message": message}
        item.update(details)
        self.events.append(item)

    def warn(self, code, path, row, message, **details):
        """A problem handled with a documented fallback; it never stops other rows."""
        self.event(code, path, row, message, level="warning", **details)

    def warnings(self):
        return [item for item in self.events if item["level"] == "warning"]

    def error(self, path, row, message):
        self.errors.append({"file": str(path), "row": row + 1 if row is not None else None,
                            "message": message})

    def input_paths(self):
        if self.single_file is not None:
            yield self.single_file
            return
        if self.sibling_summary is not None and self.scan_root != self.root:
            yield self.sibling_summary
        def walk_error(exc):
            self.error(Path(exc.filename or str(self.root)), None, "无法检查目录：{0}".format(exc))
        for directory, directories, filenames in os.walk(str(self.scan_root), onerror=walk_error):
            directories[:] = sorted(name for name in directories if not name.startswith(".")
                                    and not (Path(directory) / name).is_symlink())
            for filename in sorted(filenames):
                if not filename.startswith((".", "~$")):
                    yield Path(directory) / filename

    def scan(self):
        for path in self.input_paths():
            self.file_count += 1
            required = path == self.single_file or path == self.sibling_summary
            try:
                if path.is_symlink() or not self.in_report(path):
                    raise RepairError("不能处理链接或报告目录外的文件")
                if path.suffix.casefold() in WORKBOOK_SUFFIXES:
                    message = "Excel 工作簿是二进制格式，本工具不改写；请另存为 CSV 或文本后再处理"
                    if required:
                        self.error(path, None, message)
                    else:
                        self.warn("workbook_skipped", path, None, message)
                    continue
                document = load_csv(path, self.options.encoding) if looks_like_table(path, self.options.encoding) else None
                if document is None:
                    if required:
                        self.error(path, None, "未识别到含开始时间和执行耗时的分隔文本表头")
                    continue
                self.documents[path] = document
                self.csv_paths.append(path)
                if document.kind == "summary":
                    self.summary_paths.append(path)
            except RepairError as exc:
                if required:
                    self.error(path, None, str(exc))
                else:
                    self.warn("unreadable_table", path, None, "{0}；已跳过此文件".format(exc))
            except OSError as exc:
                self.error(path, None, str(exc))
        if not self.documents and not self.errors:
            if self.file_count == 0:
                self.error(self.data_root, None, "所选目录为空，未找到任何文件")
            else:
                self.error(
                    self.data_root,
                    None,
                    "已扫描 {0} 个文件，未识别到含时间表头（开始时间 + 耗时/结束时间）的 CSV 或文本表格".format(
                        self.file_count
                    ),
                )
        details = [path for path, doc in self.documents.items()
                   if doc.kind == "story" or not {"report", "story"}.intersection(doc.columns)]
        linked_summary_dirs = {
            path.parent.resolve()
            for path in self.summary_paths
            if {"report", "story"}.intersection(self.documents[path].columns)
        }
        self.index = ResultIndex(self.root, details, summary_dirs=linked_summary_dirs)

    def repaired_gap(self, gap, path, row, level, jitter=0):
        """Keep a normal wait. A reversal beyond display rounding or an over-long wait is replaced."""
        if gap < -jitter or gap > self.options.max_gap_us:
            code = "invalid_" + level + "_gap"
            days = detect_date_jump_days(gap)
            break_key = (str(path.resolve()), row + 1, code)
            is_ignored = (
                (gap > self.options.max_gap_us and self.options.ignore_long_gaps)
                or break_key in self.options.ignored_breaks
            )
            if is_ignored:
                self.ignored_events.append({
                    "code": code,
                    "level": "info",
                    "ignored": True,
                    "file": str(path),
                    "row": row + 1,
                    "old_gap_seconds": us_text(gap),
                    "new_gap_seconds": us_text(gap),
                    "date_jump_days": days,
                    "message": "{0}；间隔 {1} 秒（已按设置保留不改）".format(
                        "时间倒序" if gap < 0 else "等待过长", us_text(gap)
                    ),
                })
                return gap
            replacement = self.options.replacement_gap_us
            jump_hint = "（疑似日期跳变 {0:+d} 天）".format(days) if days else ""
            self.event(
                code, path, row,
                "{0}{1}；间隔由 {2} 秒修正为 {3} 秒".format(
                    "时间倒序" if gap < 0 else "等待过长", jump_hint, us_text(gap), us_text(replacement)
                ), old_gap_seconds=us_text(gap), new_gap_seconds=us_text(replacement),
                date_jump_days=days,
            )
            return replacement
        return gap

    def read_rows(self, document, hint=None):
        """Parse rows leniently: an unusable cell becomes None instead of stopping the run."""
        rows = list(document.data_rows())
        if hint is None:
            # Clock-only values need a date for arithmetic; it never reaches the output.
            hint = datetime(2000, 1, 2, 12)
            for row in rows:
                dated = [document.value(row, role) for role in ("start", "end")
                         if is_full_timestamp(document.value(row, role))]
                try:
                    if dated:
                        hint = parse_timestamp(dated[0])
                        break
                except RepairError:
                    pass
        records = []
        for row in rows:
            record = {
                "row": row, "start": None, "end": None, "duration": None,
                "start_text": document.value(row, "start"), "end_text": document.value(row, "end"),
                "duration_text": document.value(row, "duration"),
                "skipped": document.value(row, "result").strip().casefold() in SKIP_VALUES,
            }
            record["blank_duration"] = record["duration_text"].strip().casefold() in EMPTY_VALUES
            if not record["blank_duration"]:
                try:
                    record["duration"] = parse_duration(record["duration_text"])
                except RepairError:
                    pass
            try:
                record["start"] = parse_timestamp(record["start_text"], hint)
                try:
                    hint = add_us(record["start"], record["duration"] or 0)
                except RepairError:
                    hint = record["start"]
            except RepairError:
                pass
            if "end" in document.columns:
                try:
                    record["end"] = parse_timestamp(record["end_text"], hint)
                    if record["start"] is None:
                        hint = record["end"]
                except RepairError:
                    pass
            if record["start"] is None and record["end"] is None:
                raw_cells = [cell.strip().casefold() for cell in document.rows[row]]
                is_footer = (
                    any(cell in TOTAL_ROW_LABELS for cell in raw_cells)
                    or (
                        document.kind == "summary"
                        and not document.value(row, "story").strip()
                        and not document.value(row, "report").strip()
                        and not document.value(row, "suite").strip()
                        and record["start_text"].strip().casefold() in EMPTY_VALUES
                        and record["end_text"].strip().casefold() in EMPTY_VALUES
                    )
                )
                if is_footer:
                    if not record["blank_duration"]:
                        self.event("footer_row_ignored", document.path, row, "识别为汇总/统计尾行，保持原样")
                    continue
                if record["duration"] is None:
                    texts = (record["start_text"], record["end_text"], record["duration_text"])
                    if any(text.strip().casefold() not in EMPTY_VALUES for text in texts):
                        self.warn("row_ignored", document.path, row, "该行的时间和耗时都无法识别，保持原样")
                    continue
            records.append(record)
        return records

    def find_story(self, document, record, hint):
        """Return (detail document, usable steps) for a summary row, or None with a warning."""
        row = record["row"]
        try:
            path = self.index.resolve_story(document, row)
            if path in self.story_owners:
                owner = self.story_owners[path]
                raise RepairError("同一明细已被 {0} 第 {1} 行引用".format(owner[0], owner[1] + 1))
        except RepairError as exc:
            candidates = self.index.fuzzy_candidates(document, row) if "找不到对应的明细文件" in str(exc) else []
            self.warn("story_unlinked", document.path, row, "{0}；本行只修正汇总时间".format(exc),
                      candidates=candidates)
            return None
        self.story_owners[path] = (document.path, row)
        self.used_paths.add(path)
        detail = self.documents[path]
        steps = []
        for step in self.read_rows(detail, hint):
            if step["start"] is None:
                self.warn("step_ignored", path, step["row"], "步骤开始时间无法识别，保持原样")
                continue
            if step["duration"] is None:
                if not (step["blank_duration"] and step["skipped"]):
                    self.event("step_duration_zero", path, step["row"],
                               "步骤耗时为空或无法识别，按 0 秒参与计算，单元格不变")
                step["duration"] = 0
            steps.append(step)
        if not steps:
            self.warn("story_empty", path, None, "明细没有可用步骤；对应汇总行只修正汇总时间")
            return None
        self.story_rows += len(steps)
        return detail, steps

    def reconcile(self, detail, steps, gaps, duration, slack, unit):
        """Adjust waits between steps, never durations, so the steps fit the summary duration."""
        work = sum(step["duration"] for step in steps)
        span = work + sum(gaps)
        if duration - unit <= span <= duration + slack:
            return gaps, True
        adjusted = list(gaps)
        if span < duration:
            need = duration - span
            room = [max(self.options.max_gap_us - gap, 0) for gap in adjusted]
            if sum(room) < need:
                self.warn("story_span_conflict", detail.path, None,
                          "步骤合计 {0} 秒，汇总耗时 {1} 秒；{2} 个步骤间隔（每个最多 {3} 秒）放不下差额，"
                          "步骤间隔保持不变".format(us_text(span), us_text(duration), len(gaps),
                                             us_text(self.options.max_gap_us)))
                return gaps, False
            # Spread the missing wait evenly so that no single step looks stalled.
            while need > 0:
                open_gaps = [index for index, free in enumerate(room) if free > 0]
                share = max(unit, need // len(open_gaps) // unit * unit)
                for index in reversed(open_gaps):
                    change = min(share, room[index], need)
                    adjusted[index] += change
                    room[index] -= change
                    need -= change
                    if need == 0:
                        break
        else:
            target = duration + (slack - unit if slack > unit else 0)
            excess = span - target
            if work > target or excess > sum(gap for gap in adjusted if gap > 0):
                self.warn("story_span_conflict", detail.path, None,
                          "步骤耗时合计 {0} 秒，超过汇总耗时 {1} 秒；耗时不可更改，步骤间隔保持不变".format(
                              us_text(work), us_text(duration)))
                return gaps, False
            for index in range(len(adjusted) - 1, -1, -1):
                change = min(excess, max(adjusted[index], 0))
                adjusted[index] -= change
                excess -= change
        self.event("story_wait_reconciled", detail.path, None,
                   "步骤间隔合计由 {0} 秒调整为 {1} 秒，以对齐汇总耗时 {2} 秒".format(
                       us_text(sum(gaps)), us_text(sum(adjusted)), us_text(duration)))
        return adjusted, True

    def write_story(self, detail, steps, gaps, base):
        current = base
        step_times = []
        for index, step in enumerate(steps):
            if index:
                current = add_us(current, gaps[index - 1])
            step_start = current
            detail.set_time(step["row"], "start", render_time(step_start, step["start_text"]))
            end = add_us(step_start, step["duration"])
            if "end" in detail.columns:
                if step["end"] is not None:
                    new_end = add_us(step["end"], delta_us(step_start - step["start"]))
                else:
                    new_end = end
                detail.set_time(step["row"], "end",
                                render_time(new_end, step["end_text"], step["start_text"]))
                step_times.append((step_start, new_end))
            else:
                step_times.append((step_start, end))
            current = end
        return current, step_times

    def plan_table(self, document, link=False):
        """Plan one table. With link=True each row also moves its step detail file."""
        self.used_paths.add(document.path)
        records = self.read_rows(document)
        has_end = "end" in document.columns
        unit = unit_us([text for record in records
                        for text in (record["start_text"], record["end_text"])])
        duration_unit = unit_us([record["duration_text"] for record in records])
        # A whole-second summary truncates both ends, so End - Start may exceed the duration by one unit.
        slack = max(unit, duration_unit)
        row_tolerance = 0 if self.options.exact else slack
        jitter = 0 if has_end else slack
        level = document.kind
        previous = {}
        for record in records:
            row = record["row"]
            if document.kind == "summary":
                self.summary_rows += 1
            else:
                self.story_rows += 1
            chain = document.value(row, "device").strip().casefold() if self.options.chain_by == "device" else ""
            prior = previous.get(chain)
            old_start, old_end, duration = record["start"], record["end"], record["duration"]

            story = None
            if link:
                hint = old_start or old_end or (prior["new_end"] if prior else None)
                story = self.find_story(document, record, hint)
            story_span = None
            if story:
                story_unit = unit_us([step["start_text"] for step in story[1]])
                gaps = [
                    self.repaired_gap(delta_us(step["start"] - add_us(before["start"], before["duration"])),
                                      story[0].path, step["row"], "step", story_unit)
                    for before, step in zip(story[1], story[1][1:])
                ]
                story_span = sum(step["duration"] for step in story[1]) + sum(gaps)

            # ExecutionTime is never written. When unreadable it is only inferred for arithmetic.
            has_duration_col = "duration" in document.columns
            if duration is None:
                if has_end and old_start is not None and old_end is not None and old_end >= old_start:
                    duration = delta_us(old_end - old_start)
                elif story_span is not None:
                    duration = story_span - story_span % slack
                elif record["blank_duration"] and not has_end:
                    duration = 0
                else:
                    self.warn("row_skipped", document.path, row, "执行耗时无法识别且无法推算，本行保持原样")
                    continue
                if has_duration_col and not (record["blank_duration"] and record["skipped"]):
                    self.event("duration_inferred", document.path, row,
                               "执行耗时为空或无法识别，按 {0} 秒参与计算，单元格不变".format(us_text(duration)))

            start_known = old_start is not None
            if not start_known:
                if prior is not None:
                    self.event("invalid_start", document.path, row, "开始时间无效，按上一条结束时间接续")
                elif old_end is not None:
                    old_start = add_us(old_end, -duration)
                    self.event("invalid_start", document.path, row, "开始时间无效，按结束时间减执行耗时推算")
                elif story and is_full_timestamp(story[1][0]["start_text"]):
                    old_start = floor_time(story[1][0]["start"], unit)
                    self.event("invalid_start", document.path, row, "开始时间无效，按明细首个步骤推算")
                else:
                    self.warn("row_skipped", document.path, row, "首条记录的开始时间无效，无法确定时间链起点，本行保持原样")
                    continue

            consistent = (has_end and start_known and old_end is not None
                          and 0 <= delta_us(old_end - old_start) - duration <= row_tolerance)
            if prior is None:
                new_start = old_start
            else:
                gap = self.options.replacement_gap_us
                if start_known and prior["old_end"] is not None:
                    gap = self.repaired_gap(delta_us(old_start - prior["old_end"]), document.path, row, level, jitter)
                new_start = add_us(prior["new_end"], gap)

            story_end = None
            story_step_times = []
            fitted = True
            if story:
                detail, steps = story
                first = steps[0]["start"]
                if start_known and -story_unit <= delta_us(first - old_start) < unit + story_unit:
                    base = add_us(first, delta_us(new_start - old_start))
                else:
                    base = add_us(new_start, delta_us(first - floor_time(first, unit)))
                    self.event("story_realigned", detail.path, steps[0]["row"],
                               "明细首个步骤 {0} 与汇总开始时间不一致，整体平移对齐".format(
                                   steps[0]["start_text"].strip()))
                if prior is not None and prior["story_end"] is not None:
                    overlap = delta_us(prior["story_end"] - base)
                    if overlap > story_unit:
                        # The previous detail ends inside the first second of this row; start one unit later.
                        bump = -(-overlap // unit) * unit
                        new_start, base = add_us(new_start, bump), add_us(base, bump)
                gaps, fitted = self.reconcile(detail, steps, gaps, duration, slack, story_unit)
                story_end, story_step_times = self.write_story(detail, steps, gaps, base)

            shifted = add_us(old_end, delta_us(new_start - old_start)) if consistent else None
            try:
                if self.options.exact:
                    new_end = add_us(new_start, duration)
                elif story_end is not None:
                    truncated = floor_time(story_end, unit)
                    # The summary end is the detail end cut (or rounded) to the summary precision.
                    if (shifted is not None and -(unit + story_unit)
                            < delta_us(shifted - story_end) <= unit // 2 + story_unit):
                        new_end = shifted
                    elif 0 <= delta_us(truncated - new_start) - duration <= row_tolerance:
                        new_end = truncated
                        if consistent:
                            self.event("summary_end_realigned", document.path, row,
                                       "汇总结束时间与明细最后一步的结束时间不一致，按明细对齐")
                    else:
                        new_end = shifted if shifted is not None else add_us(new_start, duration)
                        if fitted:
                            self.warn("story_span_conflict", story[0].path, None,
                                      "明细结束时间与汇总结束时间无法在耗时不变的前提下对齐")
                else:
                    new_end = shifted if shifted is not None else add_us(new_start, duration)
            except RepairError as exc:
                self.warn("row_skipped", document.path, row, "{0}，本行保持原样".format(exc))
                continue
            if has_end and not consistent and old_end is not None and start_known:
                self.event("summary_duration_mismatch", document.path, row,
                           "结束时间减开始时间不等于执行耗时，按开始时间和执行耗时重算结束时间")

            fallback = prior["template"] if prior else record["end_text"]
            start_text = render_time(new_start, record["start_text"], fallback)
            end_text = render_time(new_end, record["end_text"], start_text) if has_end else ""
            document.set_time(row, "start", start_text)
            if has_end:
                document.set_time(row, "end", end_text)

            story_info = {}
            if story:
                detail, steps = story
                story_info = {
                    "story_path": str(detail.path),
                    "story_steps_count": len(steps),
                    "story_first_old": steps[0]["start_text"].strip(),
                    "story_last_old": (steps[-1]["end_text"] or steps[-1]["start_text"]).strip(),
                    "story_work_us": sum(step["duration"] for step in steps),
                    "story_new_end": story_end.strftime("%Y/%m/%d_%H:%M:%S.%f").rstrip("0").rstrip(".") if story_end else "",
                }
                for s_idx, step in enumerate(steps):
                    s_row = step["row"]
                    s_start_new = detail.changes.get((s_row, detail.columns["start"]), step["start_text"])
                    s_end_col = detail.columns.get("end")
                    s_end_new = detail.changes.get((s_row, s_end_col), step["end_text"]) if s_end_col is not None else ""
                    s_prev = steps[s_idx - 1] if s_idx > 0 else None
                    s_new_start, s_new_end = story_step_times[s_idx] if s_idx < len(story_step_times) else (None, None)
                    self.row_details[(str(detail.path), s_row + 1)] = {
                        "kind": "story",
                        "chain": chain,
                        "step": detail.value(s_row, "step").strip() or str(s_idx + 1),
                        "result": detail.value(s_row, "result").strip(),
                        "suite": document.value(row, "suite").strip(),
                        "story": document.value(row, "story").strip(),
                        "device": document.value(row, "device").strip(),
                        "old_start_text": step["start_text"].strip(),
                        "old_end_text": step["end_text"].strip(),
                        "duration_text": step["duration_text"].strip(),
                        "new_start_text": s_start_new.strip(),
                        "new_end_text": s_end_new.strip(),
                        "old_start_dt": step["start"],
                        "old_end_dt": step["end"],
                        "new_start_dt": s_new_start,
                        "new_end_dt": s_new_end,
                        "prev_row": s_prev["row"] + 1 if s_prev else None,
                        "prev_old_end_text": (s_prev["end_text"] or s_prev["start_text"]).strip() if s_prev else "",
                        "summary_path": str(document.path),
                        "summary_row": row + 1,
                    }

            self.row_details[(str(document.path), row + 1)] = {
                "kind": document.kind,
                "chain": chain,
                "device": document.value(row, "device").strip(),
                "scenario": document.value(row, "scenario").strip(),
                "suite": document.value(row, "suite").strip(),
                "story": document.value(row, "story").strip(),
                "result": document.value(row, "result").strip(),
                "report": document.value(row, "report").strip(),
                "old_start_text": record["start_text"].strip(),
                "old_end_text": record["end_text"].strip(),
                "duration_text": record["duration_text"].strip(),
                "new_start_text": start_text.strip(),
                "new_end_text": end_text.strip(),
                "old_start_dt": old_start,
                "old_end_dt": old_end,
                "new_start_dt": new_start,
                "new_end_dt": new_end,
                "duration_us": duration,
                "prev_row": prior["row"] + 1 if prior else None,
                "prev_old_end_text": prior["old_end_text"] if prior else "",
                "prev_new_end_text": prior["new_end_text"] if prior else "",
                **story_info,
            }

            previous[chain] = {
                "row": row,
                # An unreliable end is replaced by the repaired row length for the next gap.
                "old_end": (old_end if consistent else add_us(old_start, delta_us(new_end - new_start)))
                           if start_known else None,
                "old_end_text": (record["end_text"].strip() or record["start_text"].strip()),
                "new_end_text": end_text.strip() or start_text.strip(),
                "new_end": new_end, "story_end": story_end, "template": start_text,
            }

    def build(self):
        self.scan()
        independent = self.options.time_only or self.single_file is not None
        linked_paths = [path for path in self.summary_paths if not independent
                        and {"report", "story"}.intersection(self.documents[path].columns)]
        for path in linked_paths:
            document = self.documents[path]
            if next(document.data_rows(), None) is None:
                self.warn("empty_table", path, None, "汇总表没有记录")
            self.plan_table(document, link=True)
        for path, document in self.documents.items():
            if path in self.used_paths:
                continue
            if linked_paths and document.kind == "story":
                self.event("unreferenced_table", path, None, "未被汇总引用，保持原样（可用 --time-only 单独修正）")
            else:
                self.plan_table(document)
        if self.errors:
            self.status = "conflict"
        return self

    def changed_documents(self):
        return sorted(
            (document for document in self.documents.values() if document.changes),
            key=lambda document: str(document.path).casefold(),
        )

    def report(self):
        changes = []
        for document in self.changed_documents():
            for (row, column), value in sorted(document.changes.items()):
                changes.append({
                    "file": str(document.path), "row": row + 1,
                    "column": document.rows[document.header_row][column],
                    "old": document.rows[row][column], "new": value,
                })
        return {
            "status": self.status,
            "can_apply": not self.errors and not (self.options.strict and self.warnings()),
            "result_path": str(self.single_file or self.data_root), "backup_path": str(self.backup_path) if self.backup_path else None,
            "policy": {
                "execution_time": "unchanged", "first_start": "unchanged",
                "max_gap_seconds": us_text(self.options.max_gap_us),
                "replacement_gap_seconds": us_text(self.options.replacement_gap_us),
                "chain_by": self.options.chain_by,
                "time_only": self.options.time_only or self.single_file is not None,
                "story_alignment": "within_summary_duration_precision_when_linked",
                "exact": self.options.exact, "strict": self.options.strict,
            },
            "inventory": {
                "files": self.file_count, "csv_files": len(self.csv_paths),
                "summary_files": [str(path) for path in self.summary_paths if path not in self.story_owners],
                "empty_tables": [str(p) for p, doc in self.documents.items() if next(doc.data_rows(), None) is None],
                "summary_rows": self.summary_rows, "story_files": sum(doc.kind == "story" or p in self.story_owners for p, doc in self.documents.items()),
                "story_rows": self.story_rows,
                "csv_details": [
                    {"file": str(path), "kind": document.kind, "encoding": document.encoding,
                     "bom": bool(document.bom), "delimiter": document.delimiter,
                     "rows": len(document.rows)}
                    for path, document in sorted(self.documents.items(), key=lambda item: str(item[0]).casefold())
                ],
            },
            "changed_files": [str(document.path) for document in self.changed_documents()],
            "changes": changes, "events": self.events, "warnings": self.warnings(),
            "errors": self.errors,
        }

    def in_report(self, path):
        if path == self.sibling_summary:
            return not path.is_symlink() and within_root(path, self.root)
        return within_root(self.scan_root, self.root) and within_root(path, self.scan_root)

    def verify_sources(self):
        for path in sorted(self.used_paths, key=lambda item: str(item).casefold()):
            if path in self.documents:
                if not self.in_report(path):
                    raise RepairError("文件实际位置发生变化：{0}".format(path))
                if path.read_bytes() != self.documents[path].original_bytes:
                    raise RepairError("检查后文件被其他程序修改，请重新运行：{0}".format(path))

    def check_file_locks(self):
        """Return list of changed file paths that appear locked by another process."""
        locked = []
        for document in self.changed_documents():
            try:
                with document.path.open("r+b"):
                    pass
            except OSError:
                locked.append(document.path)
        return locked

    def apply(self):
        if self.errors:
            raise RepairError("存在无法处理的错误，未写入任何文件")
        if self.options.strict and self.warnings():
            raise RepairError("严格模式下存在警告，未写入任何文件")
        documents = self.changed_documents()
        if not documents:
            self.status = "unchanged"
            return
        locked = self.check_file_locks()
        if locked:
            raise RepairError("以下文件正被其他程序（如 Excel）占用或设置了只读属性，请关闭或取消只读后再试：\n" + "\n".join(str(p) for p in locked[:10]))
        self.verify_sources()
        backup = self.data_root / BACKUP_DIR / (
            datetime.now().strftime("%Y%m%d_%H%M%S_") + uuid.uuid4().hex[:8]
        )
        backup.mkdir(parents=True, exist_ok=False)
        self.backup_path = backup
        staged, replaced = {}, []
        try:
            for document in documents:
                destination = backup / document.path.relative_to(self.root)
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(str(document.path), str(destination))
                if destination.read_bytes() != document.original_bytes:
                    raise RepairError("备份期间文件发生变化：{0}".format(document.path))
                staged[document.path] = stage_bytes(document.path, document.output_bytes())
            self.verify_sources()
            self.status = "prepared"
            write_json(backup / "repair_report.json", self.report())
            for document in documents:
                os.replace(str(staged[document.path]), str(document.path))
                replaced.append(document.path)
            for document in documents:
                if document.path.read_bytes() != document.output_bytes():
                    raise RepairError("写入后校验失败：{0}".format(document.path))
            self.status = "applied"
            write_json(backup / "repair_report.json", self.report())
        except BaseException as exc:
            failures = []
            for path in reversed(replaced):
                temporary = None
                try:
                    original = backup / path.relative_to(self.root)
                    temporary = stage_bytes(path, original.read_bytes())
                    os.replace(str(temporary), str(path))
                except Exception as restore_exc:
                    failures.append("{0}: {1}".format(path, restore_exc))
                finally:
                    if temporary is not None and temporary.exists():
                        temporary.unlink()
            self.status = "rollback_failed" if failures else "rolled_back"
            self.error(self.root, None, "写入失败：{0}".format(exc))
            try:
                write_json(backup / "repair_report.json", self.report())
            except Exception:
                pass
            if failures:
                raise RepairError("写入失败，部分文件回滚失败。备份：{0}；{1}".format(
                    backup, "; ".join(failures)
                ))
            raise RepairError("写入失败，已回滚本次替换。备份：{0}；原因：{1}".format(backup, exc))
        finally:
            for path in staged.values():
                if path.exists():
                    path.unlink()


def stage_bytes(path, data):
    descriptor, temporary = tempfile.mkstemp(
        prefix=".time-repair-", suffix=".tmp", dir=str(path.parent)
    )
    staged = Path(temporary)
    try:
        with os.fdopen(descriptor, "wb") as output:
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        if path.exists():
            shutil.copystat(str(path), str(staged))
        return staged
    except Exception:
        if staged.exists():
            staged.unlink()
        raise


def write_json(path, report):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = (json.dumps(report, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    staged = stage_bytes(path, data)
    try:
        os.replace(str(staged), str(path))
    finally:
        if staged.exists():
            staged.unlink()


def print_report(plan, verbose=False):
    report = plan.report()
    inventory = report["inventory"]
    print("扫描 {0} 个文件、{1} 个时间表格；Summary {2} 条，Story {3} 个 / {4} 个步骤。".format(
        inventory["files"], inventory["csv_files"], inventory["summary_rows"],
        inventory["story_files"], inventory["story_rows"],
    ))
    if inventory["empty_tables"]:
        print("其中 {0} 个表格只有表头。".format(len(inventory["empty_tables"])))
    print("计划修改 {0} 个文件、{1} 个时间单元格；ExecutionTime 全部保持不变。".format(
        len(report["changed_files"]), len(report["changes"])
    ))
    for problem in report["errors"]:
        location = problem["file"] + (" 第 {0} 行".format(problem["row"]) if problem["row"] else "")
        print("错误：{0}：{1}".format(location, problem["message"]))
    counts = {}
    for event in report["events"]:
        key = (event["level"], event["code"])
        counts[key] = counts.get(key, 0) + 1
    for (level, code), count in sorted(counts.items(), key=lambda item: (item[0][0] != "warning", item[0][1])):
        print("{0} {1}：{2} 处".format("警告" if level == "warning" else "修正", code, count))
    warnings = report["warnings"] if verbose else report["warnings"][:15]
    for event in warnings:
        location = event["file"] + (" 第 {0} 行".format(event["row"]) if event["row"] else "")
        print("警告：{0}：{1}".format(location, event["message"]))
    notes = [event for event in report["events"] if event["level"] != "warning"]
    for event in notes if verbose else notes[:10]:
        location = event["file"] + (" 第 {0} 行".format(event["row"]) if event["row"] else "")
        print("修正：{0}：{1}".format(location, event["message"]))
    changes = report["changes"] if verbose else report["changes"][:12]
    for change in changes:
        print("{0} 第 {1} 行 {2}: {3} -> {4}".format(
            change["file"], change["row"], change["column"], change["old"], change["new"]
        ))
    if not verbose and (len(report["warnings"]) > 15 or len(notes) > 10 or len(report["changes"]) > 12):
        print("其余记录可用 --verbose 查看，或用 --report 保存完整 JSON。")


def list_backups(target_path):
    """Discover backup snapshots under target_path or its result/ parent."""
    root = Path(target_path).expanduser().resolve()
    if root.is_file():
        root = root.parent
    candidates = [root / BACKUP_DIR, root / "result" / BACKUP_DIR]
    backups = []
    seen = set()
    for base in candidates:
        if not base.is_dir():
            continue
        for entry in sorted(base.iterdir(), key=lambda p: p.name, reverse=True):
            if not entry.is_dir() or entry in seen:
                continue
            seen.add(entry)
            report_file = entry / "repair_report.json"
            info = {"path": entry, "name": entry.name, "report": None, "files": []}
            if report_file.is_file():
                try:
                    info["report"] = json.loads(report_file.read_text(encoding="utf-8"))
                except Exception:
                    pass
            info["files"] = [
                p for p in entry.rglob("*")
                if p.is_file() and p.name != "repair_report.json"
            ]
            if info["files"]:
                backups.append(info)
    return backups


def restore_backup(backup_dir, target_root=None):
    """Restore backed-up files from backup_dir back to their original report locations."""
    backup_path = Path(backup_dir).resolve()
    if not backup_path.is_dir():
        raise RepairError("备份目录不存在：{0}".format(backup_path))
    report_file = backup_path / "repair_report.json"
    restore_root = Path(target_root).resolve() if target_root else None
    if report_file.is_file():
        try:
            meta = json.loads(report_file.read_text(encoding="utf-8"))
            changed = [Path(p) for p in meta.get("changed_files", [])]
            if changed and restore_root is None:
                # Infer common root from backup relative structure
                first_rel = None
                for f in backup_path.rglob("*"):
                    if f.is_file() and f.name != "repair_report.json":
                        first_rel = f.relative_to(backup_path)
                        break
                if first_rel is not None:
                    for orig in changed:
                        if orig.as_posix().casefold().endswith(first_rel.as_posix().casefold()):
                            restore_root = Path(str(orig)[:len(str(orig)) - len(str(first_rel))]).resolve()
                            break
        except Exception:
            pass
    if restore_root is None:
        # Backup sits at <data_root>/.time_repair_backups/<timestamp>
        restore_root = backup_path.parent.parent
        if restore_root.name.casefold() == "result" and not (restore_root / "Summary.csv").is_file() and (restore_root.parent / "Summary.csv").is_file():
            restore_root = restore_root.parent

    files = [p for p in backup_path.rglob("*") if p.is_file() and p.name != "repair_report.json"]
    if not files:
        raise RepairError("备份目录中没有可恢复的文件：{0}".format(backup_path))

    # Pre-validate paths and locks so restore never fails halfway through.
    plan_pairs = []
    locked = []
    for src in files:
        rel = src.relative_to(backup_path)
        dst = restore_root / rel
        if not within_root(dst, restore_root):
            raise RepairError("备份恢复路径异常：{0}".format(dst))
        if dst.exists():
            try:
                with dst.open("r+b"):
                    pass
            except OSError:
                locked.append(dst)
        plan_pairs.append((src, dst))
    if locked:
        raise RepairError(
            "以下目标文件正被其他程序（如 Excel）占用或为只读属性，无法还原：\n"
            + "\n".join(str(p) for p in locked[:10])
        )

    restored = []
    for src, dst in plan_pairs:
        dst.parent.mkdir(parents=True, exist_ok=True)
        data = src.read_bytes()
        staged = stage_bytes(dst, data)
        try:
            os.replace(str(staged), str(dst))
        finally:
            if staged.exists():
                staged.unlink()
        if dst.read_bytes() != data:
            raise RepairError("恢复校验失败：{0}".format(dst))
        restored.append(dst)
    return restored


def build_plan(result_path, options=None, allow_parent_summary=True):
    root = Path(result_path).expanduser().resolve()
    if Path(result_path).expanduser().is_symlink():
        raise RepairError("请选择实际报告文件或目录")
    if root.is_file():
        return RepairPlan(root.parent, options or Options(), single_file=root).build()
    if not root.is_dir():
        raise RepairError("报告路径不存在：{0}".format(root))
    # The exported Summary.csv is beside result/. Older exports keep it inside.
    options = options or Options()
    if (root / "Summary.csv").is_file() and (root / "result").is_dir():
        return RepairPlan(root, options, root / "result", scan_root=root).build()
    if (allow_parent_summary and root.name.casefold() == "result"
            and not (root / "Summary.csv").exists() and (root.parent / "Summary.csv").is_file()):
        return RepairPlan(root.parent, options, root).build()
    return RepairPlan(root, options).build()


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="检查并同步修正汇总表与步骤明细表的时间，执行耗时保持不变；仅需 Python 3.7+ 标准库。",
        epilog="可在脚本顶部配置 TARGET_DIR 和 APPLY_CHANGES 直接运行，也可通过命令行指定参数。",
    )
    parser.add_argument("result", nargs="?", default=None,
                        help="报告目录或单个分隔文本表格，按表头识别")
    parser.add_argument("--time-only", action="store_true", help="独立修正每张表的时间，不要求汇总关联明细")
    parser.add_argument("--exact", action="store_true",
                        help="结束时间一律等于开始时间加执行耗时，不保留整秒截断产生的 1 个单位差")
    parser.add_argument("--strict", action="store_true", help="只要有警告就不写入任何文件")
    parser.add_argument("--apply", action="store_true", default=None,
                        help="检查通过后备份并写入修正（缺省时使用脚本顶部的 APPLY_CHANGES）")
    parser.add_argument("--preview", action="store_true", default=False,
                        help="强制仅预览模式，不写入任何修改")
    parser.add_argument("--max-gap", default=None,
                        help="允许的最大等待秒数（缺省时使用脚本顶部的 MAX_GAP_SECONDS）")
    parser.add_argument("--replacement-gap", default=None,
                        help="异常间隔替换为多少秒（缺省时使用脚本顶部的 REPLACEMENT_GAP_SECONDS）")
    parser.add_argument("--chain-by", choices=("device", "all"), default=None,
                        help="按设备分别接续，或把所有设备视为一条时间链；缺省时使用 CHAIN_BY")
    parser.add_argument("--encoding", default=None,
                        help="强制 CSV 编码，例如 utf-8、gb18030、cp932（缺省时使用 ENCODING）")
    parser.add_argument("--report", default=None,
                        help="完整检查/变更报告的 .json 路径（缺省时使用 REPORT_PATH）")
    parser.add_argument("--verbose", action="store_true", default=False,
                        help="输出所有检查和变更记录（缺省时使用 VERBOSE）")
    arguments = parser.parse_args(argv)

    target_dir = arguments.result or TARGET_DIR
    if not target_dir:
        print("错误：未指定 result 目录！请在脚本顶部的 TARGET_DIR 中填写路径，或在命令行传入路径。", file=sys.stderr)
        return 1

    if arguments.preview:
        apply_flag = False
    elif arguments.apply is not None:
        apply_flag = True
    else:
        apply_flag = bool(APPLY_CHANGES)

    max_gap = arguments.max_gap if arguments.max_gap is not None else MAX_GAP_SECONDS
    replacement_gap = arguments.replacement_gap if arguments.replacement_gap is not None else REPLACEMENT_GAP_SECONDS
    chain_by = arguments.chain_by if arguments.chain_by is not None else CHAIN_BY
    encoding = arguments.encoding if arguments.encoding is not None else ENCODING
    report_arg = arguments.report if arguments.report is not None else REPORT_PATH
    verbose = arguments.verbose or VERBOSE

    plan = None
    try:
        options = Options(max_gap, replacement_gap, encoding, chain_by, arguments.time_only,
                          arguments.exact or EXACT_EQUATION, arguments.strict or STRICT)
        report_path = Path(report_arg).expanduser().resolve() if report_arg else None
        if report_path is not None and report_path.suffix.casefold() != ".json":
            raise RepairError("--report 必须使用 .json 路径，避免覆盖原始 CSV")
        plan = build_plan(target_dir, options)
        if report_path is not None and (report_path in plan.documents or report_path == plan.single_file):
            raise RepairError("JSON 报告路径与输入表格重合")
        print_report(plan, verbose)
        if plan.errors or (options.strict and plan.warnings()):
            if report_path is not None:
                write_json(report_path, plan.report())
            print("存在{0}，未修改任何文件。".format("错误" if plan.errors else "警告（严格模式）"))
            return 2
        if apply_flag:
            plan.apply()
            if plan.backup_path:
                print("已完成修改，原文件及变更报告备份在：{0}".format(plan.backup_path))
                if plan.warnings():
                    print("有 {0} 处警告已按上面列出的方式处理，请核对。".format(len(plan.warnings())))
            else:
                print("所有时间已经一致，无需修改。")
        else:
            print("当前为预览，未修改任何原始 CSV。将脚本顶部 APPLY_CHANGES 改为 True 或加 --apply 可备份后写入。")
        if report_path is not None:
            write_json(report_path, plan.report())
            print("完整报告：{0}".format(report_path))
        return 0
    except (RepairError, OSError) as exc:
        print("错误：{0}".format(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
