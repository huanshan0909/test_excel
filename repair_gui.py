#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Interactive diagnostic workbench GUI for inspecting and repairing CSV timestamps."""

import ctypes
import json
import queue
import sys
import threading
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText

import repair_diagnostics as diag
import repair_gui_dialogs as dialogs
import repair_result_times as core
import repair_suite_sync as suite_sync

APP_TITLE = "测试报告时间检查与修复工具"
PREFS_PATH = Path.home() / ".time_repair_gui.json"
MAX_RECENT = 8


def _safe_exists(path_str):
    if not path_str:
        return False
    try:
        return Path(path_str).expanduser().exists()
    except (OSError, ValueError):
        return False


def _safe_is_file(path_str):
    if not path_str:
        return False
    try:
        return Path(path_str).expanduser().is_file()
    except (OSError, ValueError):
        return False


def _safe_is_dir(path_str):
    if not path_str:
        return False
    try:
        return Path(path_str).expanduser().is_dir()
    except (OSError, ValueError):
        return False


def app_base_dir():
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def default_target_dir():
    base = app_base_dir()
    if (base / "Summary.csv").is_file() or (base / "result").is_dir():
        return str(base)
    return ""


def load_preferences():
    try:
        if PREFS_PATH.is_file():
            return json.loads(PREFS_PATH.read_text(encoding="utf-8"))
    except Exception:
        pass
    return {}


def save_preferences(data):
    try:
        PREFS_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def enable_windows_dpi_awareness():
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass


def format_context_text(item):
    """Render concise diagnostic details with field-by-field before -> after time diffs."""
    lines = []
    row_text = "第 {0} 行".format(item["row"]) if item["row"] is not None else "整表"
    lines.append("[{0}] {1}".format(item["level_label"], item["title"]))
    lines.append("{0}（{1}）  |  {2}".format(item["rel_file"], row_text, item["suite_story"]))
    lines.append("")
    lines.append(item["message"])

    prev_d, curr_d, _ = item["neighbors"]
    if curr_d:
        old_s = curr_d.get("old_start_text") or "-"
        old_e = curr_d.get("old_end_text") or "-"
        new_s = curr_d.get("new_start_text") or "-"
        new_e = curr_d.get("new_end_text") or "-"
        dur = curr_d.get("duration_text") or "-"
        has_change = (old_s != new_s) or (old_e != new_e)

        lines.append("")
        if has_change:
            lines.append("── 时间变化 ──")
            lines.append("开始：{0}".format("{0}  →  {1}".format(old_s, new_s) if old_s != new_s else "{0}（不变）".format(old_s)))
            lines.append("结束：{0}".format("{0}  →  {1}".format(old_e, new_e) if old_e != new_e else "{0}（不变）".format(old_e)))
            lines.append("耗时：{0}（不变）".format(dur))
        else:
            lines.append("时间：{0} ～ {1}（耗时 {2}）".format(old_s, old_e, dur))

        if prev_d:
            prev_new_e = prev_d.get("new_end_text") or prev_d.get("new_start_text") or "-"
            prev_old_e = prev_d.get("old_end_text") or prev_d.get("old_start_text") or "-"
            if prev_old_e != prev_new_e:
                lines.append("上行结束：{0}  →  {1}".format(prev_old_e, prev_new_e))
            else:
                lines.append("上行结束：{0}".format(prev_new_e))

    if curr_d and curr_d.get("story_path"):
        lines.append("")
        lines.append("明细CSV：{0}（{1} 步，原首步 {2}）".format(
            Path(curr_d["story_path"]).name,
            curr_d.get("story_steps_count", 0),
            curr_d.get("story_first_old") or "-",
        ))

    if item.get("candidates"):
        lines.append("")
        lines.append("相近候选：" + "、".join(item["candidates"][:4]))

    if item["explanation"] and item["explanation"] != item["message"]:
        lines.append("")
        lines.append("建议：{0}".format(item["explanation"]))

    if item["cascade_count"] > 1:
        lines.append("牵连范围：后续 {0} 行随之平移".format(item["cascade_count"]))

    return "\n".join(lines)


class TimeRepairApp:
    """Interactive three-pane workbench for checking, inspecting, and repairing reports."""

    def __init__(self, root):
        self.root = root
        self.root.title(APP_TITLE)
        try:
            dpi_scale = max(1.0, float(self.root.winfo_fpixels("1i")) / 96.0)
        except Exception:
            dpi_scale = 1.0
        screen_w = max(800, self.root.winfo_screenwidth())
        screen_h = max(600, self.root.winfo_screenheight())
        win_w = min(int(1280 * dpi_scale), screen_w - 60)
        win_h = min(int(820 * dpi_scale), screen_h - 80)
        min_w = min(int(1040 * dpi_scale), screen_w - 80)
        min_h = min(int(660 * dpi_scale), screen_h - 100)
        self.root.geometry("{0}x{1}".format(win_w, win_h))
        self.root.minsize(min_w, min_h)

        self.prefs = load_preferences()
        raw_recent = self.prefs.get("recent_folders")
        self.recent_folders = [str(p) for p in raw_recent if isinstance(p, str) and p.strip()] if isinstance(raw_recent, list) else []
        self.plan = None
        self.last_report = None
        self.all_items = []
        self.filtered_items = []
        self.grouped_changes = []
        self.last_summary = None
        self.suite_analysis_data = None
        self.last_allow_parent = False
        self.last_backup_dir = None
        self.ignored_breaks = set()
        self.busy = False
        self._closed = False
        self._ui_queue = queue.Queue()
        self._poll_after_id = None
        self._suspend_invalidation = False
        self._advanced_visible = False
        self._sort_reverse = {}

        saved_target = self.prefs.get("last_target") if isinstance(self.prefs.get("last_target"), str) else ""
        initial_target = saved_target or default_target_dir()
        saved_chain = str(self.prefs.get("chain_by", core.CHAIN_BY))
        if saved_chain not in ("device", "all"):
            saved_chain = core.CHAIN_BY
        self.folder_var = tk.StringVar(value=initial_target)
        self.max_gap_var = tk.StringVar(value=str(self.prefs.get("max_gap", core.MAX_GAP_SECONDS)))
        self.replacement_gap_var = tk.StringVar(
            value=str(self.prefs.get("replacement_gap", core.REPLACEMENT_GAP_SECONDS))
        )
        self.chain_by_var = tk.StringVar(value=saved_chain)
        self.ignore_long_gaps_var = tk.BooleanVar(value=bool(self.prefs.get("ignore_long_gaps", False)))
        self.time_only_var = tk.BooleanVar(value=bool(self.prefs.get("time_only", False)))
        self.exact_var = tk.BooleanVar(value=bool(self.prefs.get("exact", core.EXACT_EQUATION)))
        self.strict_var = tk.BooleanVar(value=bool(self.prefs.get("strict", core.STRICT)))

        self.filter_group_var = tk.StringVar(value="all")
        self.only_repairable_var = tk.BooleanVar(value=False)
        self.search_var = tk.StringVar(value="")

        self.status_banner_var = tk.StringVar(value="请选择报告目录或 CSV 文件，点击“开始检查”。")
        self.summary_source_var = tk.StringVar(value="")
        self.smart_hint_var = tk.StringVar(value="")
        self.footer_var = tk.StringVar(value="就绪")

        self.filter_buttons = {}
        self.filter_btn_labels = {
            "all": "全部",
            diag.GROUP_ERROR: "错误",
            diag.GROUP_REVERSAL_JUMP: "倒序/跳变",
            diag.GROUP_LONG_WAIT: "长等待",
            diag.GROUP_MISMATCH: "明细不对应",
            diag.GROUP_OTHER: "其他",
        }

        self._configure_style()
        self._build_ui()
        self._bind_watchers()
        self._update_buttons()
        self.root.bind("<Destroy>", self._on_root_destroy, add="+")
        self._schedule_ui_poll()

    def _on_root_destroy(self, event=None):
        if event is None or event.widget is self.root:
            self._closed = True
            if self._poll_after_id is not None:
                try:
                    self.root.after_cancel(self._poll_after_id)
                except Exception:
                    pass
                self._poll_after_id = None

    def _schedule_ui_poll(self):
        if self._closed:
            return
        try:
            self._poll_after_id = self.root.after(30, self._poll_ui_queue)
        except tk.TclError:
            self._closed = True

    def process_ui_queue(self):
        """Drain any pending worker thread results safely on the Tk main thread."""
        processed = 0
        while not self._closed:
            try:
                kind, payload = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            processed += 1
            try:
                if kind == "check_done":
                    self._on_check_done(*payload)
                elif kind == "check_failed":
                    self._on_check_failed(payload)
                elif kind == "repair_done":
                    self._on_repair_done(*payload)
                elif kind == "repair_failed":
                    self._on_repair_failed(payload)
                elif kind == "unified_repair_done":
                    self._on_unified_repair_done(*payload)
            except Exception as exc:
                self._set_busy(False, "界面更新异常")
                self.status_banner_var.set("界面更新失败：{0}".format(exc))
                self.banner_label.configure(foreground="#B00020")
                self._log("界面更新异常：{0}".format(exc))
                messagebox.showerror(APP_TITLE, "界面更新过程中出现异常：\n{0}".format(exc))
        return processed

    def _poll_ui_queue(self):
        self._poll_after_id = None
        if self._closed:
            return
        self.process_ui_queue()
        self._schedule_ui_poll()

    def _configure_style(self):
        style = ttk.Style(self.root)
        for theme in ("vista", "xpnative", "clam"):
            if theme in style.theme_names():
                style.theme_use(theme)
                break
        style.configure("Banner.TLabel", font=("Microsoft YaHei UI", 10, "bold"))
        style.configure("ActiveFilter.TButton", font=("Microsoft YaHei UI", 9, "bold"))
        style.configure("Muted.TLabel", foreground="#555555")

    def _build_ui(self):
        outer = ttk.Frame(self.root, padding=(10, 8))
        outer.pack(fill=tk.BOTH, expand=True)

        # 1. Clean Top Header: Path + Primary Actions + Core Strategy
        top_bar = ttk.Frame(outer)
        top_bar.pack(fill=tk.X, pady=(0, 6))

        path_row = ttk.Frame(top_bar)
        path_row.pack(fill=tk.X, pady=(0, 6))
        ttk.Label(path_row, text="报告目录：").pack(side=tk.LEFT)
        self.folder_combo = ttk.Combobox(path_row, textvariable=self.folder_var, values=self.recent_folders)
        self.folder_combo.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(4, 6))
        self.folder_combo.bind("<Return>", lambda _e: self.on_check())
        self.browse_dir_btn = ttk.Button(path_row, text="文件夹...", width=9, command=self.on_browse_dir)
        self.browse_dir_btn.pack(side=tk.LEFT, padx=(0, 4))
        self.browse_file_btn = ttk.Button(path_row, text="单文件...", width=9, command=self.on_browse_file)
        self.browse_file_btn.pack(side=tk.LEFT, padx=(0, 10))

        self.check_btn = ttk.Button(path_row, text="开始检查", command=self.on_check)
        self.check_btn.pack(side=tk.LEFT, padx=(0, 5))
        self.repair_btn = ttk.Button(path_row, text="执行修复", command=self.on_repair)
        self.repair_btn.pack(side=tk.LEFT, padx=(0, 5))
        self.backup_mgr_btn = ttk.Button(path_row, text="备份/还原", command=self.on_backup_manager)
        self.backup_mgr_btn.pack(side=tk.LEFT, padx=(0, 5))
        self.export_btn = ttk.Button(path_row, text="导出报告", command=self.on_export_report)
        self.export_btn.pack(side=tk.LEFT)

        opt_row = ttk.Frame(top_bar)
        opt_row.pack(fill=tk.X)
        ttk.Label(opt_row, text="最大间隔(秒)：").pack(side=tk.LEFT)
        max_gap_entry = ttk.Entry(opt_row, textvariable=self.max_gap_var, width=6)
        max_gap_entry.pack(side=tk.LEFT, padx=(2, 10))
        max_gap_entry.bind("<Return>", lambda _e: self.on_check())
        ttk.Label(opt_row, text="替换间隔(秒)：").pack(side=tk.LEFT)
        rep_gap_entry = ttk.Entry(opt_row, textvariable=self.replacement_gap_var, width=6)
        rep_gap_entry.pack(side=tk.LEFT, padx=(2, 12))
        rep_gap_entry.bind("<Return>", lambda _e: self.on_check())
        ttk.Checkbutton(
            opt_row, text="仅修倒序/错位（保留长等待）", variable=self.ignore_long_gaps_var
        ).pack(side=tk.LEFT, padx=(0, 10))
        self.adv_toggle_btn = ttk.Button(opt_row, text="高级选项 ▾", command=self.on_toggle_advanced)
        self.adv_toggle_btn.pack(side=tk.LEFT)

        self.adv_frame = ttk.Frame(top_bar, padding=(0, 4, 0, 0))
        ttk.Label(self.adv_frame, text="时间链：").pack(side=tk.LEFT)
        ttk.Combobox(
            self.adv_frame, textvariable=self.chain_by_var, values=("device", "all"), state="readonly", width=8
        ).pack(side=tk.LEFT, padx=(2, 12))
        ttk.Checkbutton(self.adv_frame, text="仅单表检查", variable=self.time_only_var).pack(side=tk.LEFT, padx=(0, 10))
        ttk.Checkbutton(self.adv_frame, text="严格等式(--exact)", variable=self.exact_var).pack(side=tk.LEFT, padx=(0, 10))
        ttk.Checkbutton(self.adv_frame, text="有警告不写入(--strict)", variable=self.strict_var).pack(side=tk.LEFT)

        ttk.Separator(outer, orient=tk.HORIZONTAL).pack(fill=tk.X, pady=(4, 6))

        # 2. Compact Status Strip + Filters
        status_block = ttk.Frame(outer)
        status_block.pack(fill=tk.X, pady=(0, 6))

        banner_row = ttk.Frame(status_block)
        banner_row.pack(fill=tk.X)
        self.banner_label = ttk.Label(
            banner_row, textvariable=self.status_banner_var, style="Banner.TLabel", wraplength=820
        )
        self.banner_label.pack(side=tk.LEFT, anchor=tk.W)
        ttk.Label(banner_row, textvariable=self.summary_source_var, style="Muted.TLabel").pack(
            side=tk.RIGHT, anchor=tk.E
        )

        self.hint_bar = ttk.Frame(status_block)
        self.hint_label = ttk.Label(self.hint_bar, textvariable=self.smart_hint_var, foreground="#8A5300")
        self.hint_label.pack(side=tk.LEFT)
        self.hint_switch_btn = ttk.Button(
            self.hint_bar, text="保留长等待重算", command=self.on_switch_ignore_long_gaps
        )
        self.hint_suite_btn = ttk.Button(
            self.hint_bar, text="查看 Suite 序列", command=self.on_jump_to_suite_tab
        )

        filter_row = ttk.Frame(status_block)
        filter_row.pack(fill=tk.X, pady=(6, 0))
        for key, label in self.filter_btn_labels.items():
            btn = ttk.Button(filter_row, text=label, command=lambda g=key: self.on_select_group(g))
            btn.pack(side=tk.LEFT, padx=(0, 4))
            self.filter_buttons[key] = btn

        ttk.Checkbutton(filter_row, text="仅可修复", variable=self.only_repairable_var).pack(
            side=tk.RIGHT, padx=(4, 0)
        )
        ttk.Button(filter_row, text="清空", width=4, command=lambda: self.search_var.set("")).pack(side=tk.RIGHT)
        ttk.Entry(filter_row, textvariable=self.search_var, width=16).pack(side=tk.RIGHT, padx=(2, 3))
        ttk.Label(filter_row, text="搜索：").pack(side=tk.RIGHT)

        # 3. Main Split Workbench (Left: Issues list, Right: Clean Time & Context Inspector)
        main_pane = ttk.PanedWindow(outer, orient=tk.VERTICAL)
        main_pane.pack(fill=tk.BOTH, expand=True)

        workbench = ttk.PanedWindow(main_pane, orient=tk.HORIZONTAL)
        main_pane.add(workbench, weight=3)

        left_frame = ttk.LabelFrame(workbench, text="问题列表", padding=4)
        workbench.add(left_frame, weight=3)
        self.issues_tree = self._create_tree(
            left_frame,
            columns=("repair", "level", "title", "suite_story", "row", "deviation", "cascade"),
            headings=(
                ("repair", "决策", 66),
                ("level", "级别", 54),
                ("title", "问题类型", 150),
                ("suite_story", "Suite / Story", 210),
                ("row", "行号", 50),
                ("deviation", "偏差", 105),
                ("cascade", "牵连", 48),
            ),
        )
        self.issues_tree.tag_configure("error", foreground="#B00020")
        self.issues_tree.tag_configure("warning", foreground="#B25E09")
        self.issues_tree.tag_configure("info", foreground="#1B5E20")
        self.issues_tree.tag_configure("notice", foreground="#1565C0")
        self.issues_tree.tag_configure("ignored", foreground="#607D8B")
        self.issues_tree.bind("<<TreeviewSelect>>", self.on_issue_selected)
        self.issues_tree.bind("<Double-1>", self.on_issue_double_click)
        self.issues_tree.bind("<Button-1>", self.on_issue_click, add="+")
        self.issues_tree.bind("<Button-3>", self.on_issue_right_click)

        right_frame = ttk.LabelFrame(workbench, text="详情与时间对比", padding=6)
        workbench.add(right_frame, weight=2)

        loc_bar = ttk.Frame(right_frame)
        loc_bar.pack(fill=tk.X, pady=(0, 6))
        self.preview_row_btn = ttk.Button(loc_bar, text="定位预览", command=self.on_preview_selected_row)
        self.preview_row_btn.pack(side=tk.LEFT, padx=(0, 3))
        self.locate_dir_btn = ttk.Button(loc_bar, text="打开目录", command=self.on_locate_selected_file)
        self.locate_dir_btn.pack(side=tk.LEFT, padx=(0, 3))
        self.open_file_btn = ttk.Button(loc_bar, text="打开文件", command=self.on_open_selected_file)
        self.open_file_btn.pack(side=tk.LEFT, padx=(0, 3))
        self.toggle_item_btn = ttk.Button(loc_bar, text="修复/保留", command=self.on_toggle_selected_item)
        self.toggle_item_btn.pack(side=tk.LEFT, padx=(0, 3))
        self.copy_detail_btn = ttk.Button(loc_bar, text="复制", width=5, command=self.on_copy_selected_detail)
        self.copy_detail_btn.pack(side=tk.RIGHT)

        self.inspector_text = ScrolledText(
            right_frame, wrap=tk.WORD, state=tk.DISABLED, font=("Microsoft YaHei UI", 9), padx=6, pady=6
        )
        self.inspector_text.tag_configure("hdr", font=("Microsoft YaHei UI", 9, "bold"), foreground="#1F2937")
        self.inspector_text.tag_configure("chg", font=("Microsoft YaHei UI", 9, "bold"), foreground="#0B5394")
        self.inspector_text.tag_configure("sec", font=("Microsoft YaHei UI", 9, "bold"), foreground="#4B5563")
        self.inspector_text.pack(fill=tk.BOTH, expand=True)

        # 4. Bottom Notebook (Changes Preview + Suite Sequence Sync + Log)
        self.bottom_tabs = ttk.Notebook(main_pane)
        main_pane.add(self.bottom_tabs, weight=2)

        changes_tab = ttk.Frame(self.bottom_tabs, padding=4)
        suite_tab = ttk.Frame(self.bottom_tabs, padding=4)
        log_tab = ttk.Frame(self.bottom_tabs, padding=4)
        self.bottom_tabs.add(changes_tab, text="变更预览")
        self.bottom_tabs.add(suite_tab, text="Suite 序列同步")
        self.bottom_tabs.add(log_tab, text="操作日志")

        change_split = ttk.PanedWindow(changes_tab, orient=tk.HORIZONTAL)
        change_split.pack(fill=tk.BOTH, expand=True)

        file_pane = ttk.Frame(change_split)
        diff_pane = ttk.Frame(change_split)
        change_split.add(file_pane, weight=2)
        change_split.add(diff_pane, weight=3)

        self.change_files_tree = self._create_tree(
            file_pane,
            columns=("file", "kind", "encoding", "count"),
            headings=(
                ("file", "待修改文件", 280),
                ("kind", "类型", 65),
                ("encoding", "编码", 75),
                ("count", "改动数", 60),
            ),
        )
        self.change_files_tree.bind("<<TreeviewSelect>>", self.on_change_file_selected)
        self.change_files_tree.bind("<Double-1>", self.on_change_file_double_click)

        self.change_rows_tree = self._create_tree(
            diff_pane,
            columns=("row", "column", "old", "new"),
            headings=(
                ("row", "行号", 60),
                ("column", "列名", 120),
                ("old", "原时间", 190),
                ("new", "修复后", 190),
            ),
        )

        # Suite Sequence Sync tab
        suite_split = ttk.PanedWindow(suite_tab, orient=tk.HORIZONTAL)
        suite_split.pack(fill=tk.BOTH, expand=True)

        suite_left = ttk.Frame(suite_split)
        suite_right = ttk.Frame(suite_split)
        suite_split.add(suite_left, weight=3)
        suite_split.add(suite_right, weight=2)

        self.suite_tree = self._create_tree(
            suite_left,
            columns=("suite", "summary_range", "disk_range", "status"),
            headings=(
                ("suite", "Suite", 200),
                ("summary_range", "Summary序号", 130),
                ("disk_range", "磁盘序号", 120),
                ("status", "完整性状态", 240),
            ),
        )
        self.suite_tree.tag_configure("ok", foreground="#1B5E20")
        self.suite_tree.tag_configure("issue", foreground="#B25E09")
        self.suite_tree.tag_configure("broken", foreground="#B00020")
        self.suite_tree.bind("<<TreeviewSelect>>", self.on_suite_selected)

        suite_action_bar = ttk.Frame(suite_right)
        suite_action_bar.pack(fill=tk.X, pady=(0, 4))
        self.gen_missing_btn = ttk.Button(
            suite_action_bar, text="生成缺失CSV...", command=self.on_generate_missing_csvs
        )
        self.gen_missing_btn.pack(side=tk.LEFT, padx=(0, 4))
        self.backfill_btn = ttk.Button(
            suite_action_bar, text="回填Summary行...", command=self.on_backfill_summary_rows
        )
        self.backfill_btn.pack(side=tk.LEFT, padx=(0, 4))
        self.fix_name_btn = ttk.Button(
            suite_action_bar, text="修正名称...", command=self.on_fix_name_mismatches
        )
        self.fix_name_btn.pack(side=tk.LEFT, padx=(0, 4))
        self.quarantine_btn = ttk.Button(
            suite_action_bar, text="隔离多余CSV...", command=self.on_quarantine_orphans
        )
        self.quarantine_btn.pack(side=tk.LEFT)

        self.suite_detail_text = ScrolledText(
            suite_right, wrap=tk.WORD, state=tk.DISABLED, font=("Microsoft YaHei UI", 9), padx=6, pady=6
        )
        self.suite_detail_text.pack(fill=tk.BOTH, expand=True)

        self.log_text = ScrolledText(log_tab, height=7, state=tk.DISABLED, wrap=tk.WORD)
        self.log_text.pack(fill=tk.BOTH, expand=True)

        # Context menu for issues_tree
        self.issue_menu = tk.Menu(self.root, tearoff=0)
        self.issue_menu.add_command(label="在表格中定位预览该行", command=self.on_preview_selected_row)
        self.issue_menu.add_command(label="打开所在文件夹并选中文件", command=self.on_locate_selected_file)
        self.issue_menu.add_command(label="用系统默认软件打开文件", command=self.on_open_selected_file)
        self.issue_menu.add_separator()
        self.issue_menu.add_command(label="切换 修复 / 保留此项", command=self.on_toggle_selected_item)
        self.issue_menu.add_command(label="复制文件路径", command=self.on_copy_selected_path)
        self.issue_menu.add_command(label="复制详情", command=self.on_copy_selected_detail)

        # 5. Footer
        footer = ttk.Frame(outer)
        footer.pack(fill=tk.X, pady=(4, 0))
        ttk.Label(footer, textvariable=self.footer_var, style="Muted.TLabel").pack(side=tk.LEFT)
        ttk.Label(
            footer,
            text="单击“决策”列可切换修复/保留；双击行可预览原表；耗时列(ExecutionTime)永不修改",
            style="Muted.TLabel",
        ).pack(side=tk.RIGHT)

    def _create_tree(self, parent, columns, headings):
        frame = ttk.Frame(parent)
        frame.pack(fill=tk.BOTH, expand=True)
        tree = ttk.Treeview(frame, columns=columns, show="headings", selectmode="browse")
        y_scroll = ttk.Scrollbar(frame, orient=tk.VERTICAL, command=tree.yview)
        x_scroll = ttk.Scrollbar(frame, orient=tk.HORIZONTAL, command=tree.xview)
        tree.configure(yscrollcommand=y_scroll.set, xscrollcommand=x_scroll.set)

        for col, title, width in headings:
            tree.heading(col, text=title, command=lambda c=col, t=tree: self._sort_tree(t, c))
            anchor = tk.CENTER if col in ("repair", "level", "row", "cascade", "kind", "count") else tk.W
            tree.column(col, width=width, minwidth=45, anchor=anchor)

        tree.grid(row=0, column=0, sticky="nsew")
        y_scroll.grid(row=0, column=1, sticky="ns")
        x_scroll.grid(row=1, column=0, sticky="ew")
        frame.grid_rowconfigure(0, weight=1)
        frame.grid_columnconfigure(0, weight=1)
        return tree

    def _sort_tree(self, tree, col):
        reverse = self._sort_reverse.get((tree, col), False)
        items = [(tree.set(iid, col), iid) for iid in tree.get_children("")]

        def sort_key(pair):
            val = pair[0].strip()
            if val:
                try:
                    return (0, float(val.split()[0].rstrip("s")))
                except Exception:
                    pass
            return (1, val.casefold())

        items.sort(key=sort_key, reverse=reverse)
        for index, (_, iid) in enumerate(items):
            tree.move(iid, "", index)
        self._sort_reverse[(tree, col)] = not reverse

    def _bind_watchers(self):
        for var in (
            self.folder_var,
            self.max_gap_var,
            self.replacement_gap_var,
            self.chain_by_var,
            self.ignore_long_gaps_var,
            self.time_only_var,
            self.exact_var,
            self.strict_var,
        ):
            var.trace_add("write", lambda *_: self._invalidate_plan())
        self.search_var.trace_add("write", lambda *_: self._refresh_issue_tree())
        self.only_repairable_var.trace_add("write", lambda *_: self._refresh_issue_tree())

    def _clear_results_view(self):
        self.all_items = []
        self.filtered_items = []
        self.grouped_changes = []
        self.last_summary = None
        self.suite_analysis_data = None
        self._clear_tree(self.issues_tree)
        self._clear_tree(self.change_files_tree)
        self._clear_tree(self.change_rows_tree)
        self._clear_tree(self.suite_tree)
        for key, label in self.filter_btn_labels.items():
            self.filter_buttons[key].configure(text=label)
        self.summary_source_var.set("")
        self.hint_bar.pack_forget()
        self.bottom_tabs.tab(1, text="Suite 序列同步")
        self._show_inspector(None)
        self._show_suite_detail(None)

    def _invalidate_plan(self):
        if self._suspend_invalidation or self.busy:
            return
        if self.plan is not None or self.last_report is not None or self.all_items:
            self.plan = None
            self.last_report = None
            self.ignored_breaks.clear()
            self._clear_results_view()
            self.status_banner_var.set("目录或策略已变更，请重新点击“开始检查”。")
            self.banner_label.configure(foreground="#333333")
        self._update_buttons()

    def on_toggle_advanced(self):
        self._advanced_visible = not self._advanced_visible
        if self._advanced_visible:
            self.adv_frame.pack(fill=tk.X)
            self.adv_toggle_btn.configure(text="高级选项 ▴")
        else:
            self.adv_frame.pack_forget()
            self.adv_toggle_btn.configure(text="高级选项 ▾")

    def on_jump_to_suite_tab(self):
        self.bottom_tabs.select(1)

    def _persist_prefs(self, target):
        recent = [target] + [p for p in self.recent_folders if p != target]
        self.recent_folders = recent[:MAX_RECENT]
        self.folder_combo.configure(values=self.recent_folders)
        save_preferences({
            "last_target": target,
            "recent_folders": self.recent_folders,
            "max_gap": self.max_gap_var.get().strip(),
            "replacement_gap": self.replacement_gap_var.get().strip(),
            "chain_by": self.chain_by_var.get().strip(),
            "ignore_long_gaps": self.ignore_long_gaps_var.get(),
            "time_only": self.time_only_var.get(),
            "exact": self.exact_var.get(),
            "strict": self.strict_var.get(),
        })

    def _log(self, message):
        timestamp = datetime.now().strftime("%H:%M:%S")
        self.log_text.configure(state=tk.NORMAL)
        self.log_text.insert(tk.END, "[{0}] {1}\n".format(timestamp, message))
        self.log_text.see(tk.END)
        self.log_text.configure(state=tk.DISABLED)

    def _set_busy(self, busy, footer_text=None):
        self.busy = busy
        if footer_text is not None:
            self.footer_var.set(footer_text)
        self._update_buttons()

    def _target_path(self):
        raw = self.folder_var.get().strip()
        if len(raw) >= 2 and ((raw[0] == '"' and raw[-1] == '"') or (raw[0] == "'" and raw[-1] == "'")):
            raw = raw[1:-1].strip()
        return raw

    def _repair_capabilities(self):
        can_time_repair = (
            self.plan is not None
            and self.last_report is not None
            and bool(self.last_report.get("can_apply"))
            and len(self.plan.changed_documents()) > 0
            and self.plan.status == "preview"
        )
        backfill_items = []
        safe_missing_items = []
        disc_missing_items = []
        name_mismatches = []
        sa = self.suite_analysis_data
        if sa and self.plan is not None and not self.plan.errors:
            for s in sa.get("suites", []):
                for m in s.get("missing_csvs", []):
                    if m.get("summary_seq_continuous"):
                        safe_missing_items.append(m)
                    else:
                        disc_missing_items.append(m)
                name_mismatches.extend(s.get("name_mismatches", []))
                for orph in s.get("orphan_stories", []):
                    if orph.get("fills_summary_gap"):
                        backfill_items.append(orph)
        return {
            "can_time_repair": can_time_repair,
            "backfill_items": backfill_items,
            "safe_missing_items": safe_missing_items,
            "disc_missing_items": disc_missing_items,
            "name_mismatches": name_mismatches,
        }

    def _update_buttons(self):
        if self.busy:
            for btn in (
                self.browse_dir_btn,
                self.browse_file_btn,
                self.check_btn,
                self.repair_btn,
                self.backup_mgr_btn,
                self.export_btn,
            ):
                btn.configure(state=tk.DISABLED)
            self._update_inspector_buttons(None)
            self._update_suite_buttons()
            return

        self.browse_dir_btn.configure(state=tk.NORMAL)
        self.browse_file_btn.configure(state=tk.NORMAL)
        self.check_btn.configure(state=tk.NORMAL)
        caps = self._repair_capabilities()
        can_repair = (
            caps["can_time_repair"]
            or bool(caps["backfill_items"])
            or bool(caps["safe_missing_items"])
            or bool(caps["name_mismatches"])
            or bool(caps["disc_missing_items"])
        )
        self.repair_btn.configure(state=tk.NORMAL if can_repair else tk.DISABLED)
        self.export_btn.configure(state=tk.NORMAL if self.last_report is not None else tk.DISABLED)
        has_target = _safe_exists(self._target_path())
        self.backup_mgr_btn.configure(state=tk.NORMAL if has_target else tk.DISABLED)
        self._update_inspector_buttons(self._selected_issue())
        self._update_suite_buttons()

    def _build_options(self):
        return core.Options(
            max_gap=self.max_gap_var.get().strip(),
            replacement_gap=self.replacement_gap_var.get().strip(),
            encoding=None,
            chain_by=self.chain_by_var.get().strip(),
            time_only=self.time_only_var.get(),
            exact=self.exact_var.get(),
            strict=self.strict_var.get(),
            ignore_long_gaps=self.ignore_long_gaps_var.get(),
            ignored_breaks=self.ignored_breaks,
        )

    def on_browse_dir(self):
        if self.busy:
            return
        initial = self._target_path() or str(app_base_dir())
        if _safe_is_file(initial):
            initial = str(Path(initial).parent)
        if not _safe_is_dir(initial):
            initial = str(app_base_dir())
        chosen = filedialog.askdirectory(title="选择报告目录（支持包含多个 result / No.A 的目录）", initialdir=initial)
        if chosen:
            self.folder_var.set(chosen)

    def on_browse_file(self):
        if self.busy:
            return
        initial = self._target_path() or str(app_base_dir())
        if _safe_is_file(initial):
            initial = str(Path(initial).parent)
        if not _safe_is_dir(initial):
            initial = str(app_base_dir())
        chosen = filedialog.askopenfilename(
            title="选择单个分隔文本表格",
            initialdir=initial,
            filetypes=[("文本/CSV表格", "*.csv *.txt *.log *.dat *.tsv"), ("所有文件", "*.*")],
        )
        if chosen:
            self.folder_var.set(chosen)

    def _resolve_parent_summary_choice(self, target, options):
        resolved = Path(target).expanduser().resolve()
        parent_summary = resolved.parent / "Summary.csv"
        if (
            not options.time_only
            and resolved.is_dir()
            and resolved.name.casefold() == "result"
            and not (resolved / "Summary.csv").exists()
            and parent_summary.is_file()
        ):
            return messagebox.askyesnocancel(
                "所选目录内未找到 Summary.csv",
                "所选目录内没有 Summary.csv：\n{0}\n\n"
                "检测到其上级目录存在：\n{1}\n\n"
                "是否将该上级 Summary 纳入本次检查？\n"
                "• 选择“是”：关联上级 Summary 与当前目录内的 CSV\n"
                "• 选择“否”：严格只检查所选目录内部文件（不关联上级目录）".format(resolved, parent_summary),
            )
        return False

    def on_check(self, reset_ignored=True, reuse_parent_choice=False):
        if self.busy:
            return
        target = self._target_path()
        if not target:
            messagebox.showwarning(APP_TITLE, "请先选择需要检查的文件夹或文件。")
            return
        if not _safe_exists(target):
            messagebox.showerror(APP_TITLE, "所选路径不存在或格式无效：\n{0}".format(target))
            return
        if target != self.folder_var.get():
            self._suspend_invalidation = True
            self.folder_var.set(target)
            self._suspend_invalidation = False
        if reset_ignored:
            self.ignored_breaks.clear()
            self.filter_group_var.set("all")
            self.only_repairable_var.set(False)
            self.search_var.set("")
        try:
            options = self._build_options()
        except core.RepairError as exc:
            messagebox.showerror(APP_TITLE, "参数设置无效：{0}".format(exc))
            return

        if reuse_parent_choice:
            allow_parent = self.last_allow_parent
        else:
            allow_parent = self._resolve_parent_summary_choice(target, options)
            if allow_parent is None:
                self._log("用户取消了检查。")
                return
            self.last_allow_parent = allow_parent
        self._persist_prefs(target)
        self._run_plan_async(target, options, allow_parent, "正在扫描检查...")

    def _run_plan_async(self, target, options, allow_parent, status_msg):
        self.plan = None
        self.last_report = None
        self._set_busy(True, status_msg)
        self._log("执行检查：{0}".format(target))

        def worker():
            try:
                plan = core.build_plan(target, options, allow_parent_summary=allow_parent)
                missing_notice = (
                    plan.single_file is None
                    and len(plan.summary_paths) == 0
                    and not plan.options.time_only
                    and not plan.errors
                )
                report, items, grouped, summary = diag.build_diagnostics(
                    plan, missing_summary_notice=missing_notice
                )
                self._ui_queue.put(("check_done", (plan, report, items, grouped, summary, target)))
            except Exception as exc:
                self._ui_queue.put(("check_failed", exc))

        threading.Thread(target=worker, daemon=True).start()

    def _on_check_failed(self, exc):
        self._clear_results_view()
        self._set_busy(False, "检查失败")
        self.status_banner_var.set("检查失败：{0}".format(exc))
        self.banner_label.configure(foreground="#B00020")
        self._log("检查失败：{0}".format(exc))
        messagebox.showerror(APP_TITLE, "检查过程中出现错误：\n{0}".format(exc))

    def _clear_tree(self, tree):
        for iid in tree.get_children():
            tree.delete(iid)

    def _on_check_done(self, plan, report, items, grouped, summary, target, suppress_empty_alert=False):
        self.plan = plan
        self.last_report = report
        self.all_items = items
        self.grouped_changes = grouped
        self.last_summary = summary

        inv = report["inventory"]
        summary_files = inv["summary_files"]
        if inv["files"] == 0:
            self.summary_source_var.set("空目录（0 个文件）")
        elif inv["csv_files"] == 0:
            self.summary_source_var.set("已扫描 {0} 个文件（无有效时间表格）".format(inv["files"]))
        elif summary_files:
            if len(summary_files) == 1:
                src_txt = Path(summary_files[0]).name
            else:
                src_txt = "{0}份Summary".format(len(summary_files))
            self.summary_source_var.set(
                "{0} | {1}条 · {2}份明细/{3}步".format(
                    src_txt, inv["summary_rows"], inv["story_files"], inv["story_rows"]
                )
            )
        else:
            self.summary_source_var.set(
                "无外部Summary | {0}份明细/{1}步".format(inv["story_files"], inv["story_rows"])
            )

        counts = summary["group_counts"]
        self.filter_buttons["all"].configure(text="全部 ({0})".format(len(items)))
        for key in (
            diag.GROUP_ERROR,
            diag.GROUP_REVERSAL_JUMP,
            diag.GROUP_LONG_WAIT,
            diag.GROUP_MISMATCH,
            diag.GROUP_OTHER,
        ):
            self.filter_buttons[key].configure(text="{0} ({1})".format(self.filter_btn_labels[key], counts[key]))

        # Configure compact contextual hint strip
        lw = summary["long_wait_stats"]
        ss_sum = summary.get("suite_summary") or {}
        show_lw = lw["count"] > 0 and not self.ignore_long_gaps_var.get()
        show_suite = ss_sum.get("issue_suites", 0) > 0
        self.hint_switch_btn.pack_forget()
        self.hint_suite_btn.pack_forget()
        hint_parts = []
        if show_lw:
            hint_parts.append("长等待 {0} 处 ({1:g}~{2:g}s)".format(lw["count"], lw["min"], lw["max"]))
        if show_suite:
            auto_sync_parts = []
            if ss_sum.get("backfill_orphans"):
                auto_sync_parts.append("回填 {0} 行".format(ss_sum["backfill_orphans"]))
            if ss_sum.get("safe_missing_csvs"):
                auto_sync_parts.append("生成 {0} CSV".format(ss_sum["safe_missing_csvs"]))
            if ss_sum.get("name_mismatches"):
                auto_sync_parts.append("名称不一致 {0} 处".format(ss_sum["name_mismatches"]))
            if auto_sync_parts:
                hint_parts.append(
                    "Suite 异常 {0} 处（{1}；优先于时间修复，点「执行修复」可自动按顺序一步完成）".format(
                        ss_sum["issue_suites"], "、".join(auto_sync_parts)
                    )
                )
            else:
                hint_parts.append("Suite 序列异常 {0} 处".format(ss_sum["issue_suites"]))
        if hint_parts:
            self.smart_hint_var.set("提示：" + "  |  ".join(hint_parts))
            self.hint_bar.pack(fill=tk.X, anchor=tk.W, pady=(4, 0))
            if show_lw:
                self.hint_switch_btn.pack(side=tk.LEFT, padx=(8, 0))
            if show_suite:
                self.hint_suite_btn.pack(side=tk.LEFT, padx=(6, 0))
        else:
            self.hint_bar.pack_forget()

        self._update_banner(plan, report, items, summary)
        self._refresh_issue_tree()
        self._refresh_changes_pane()
        self._refresh_suite_tab()
        self._log(
            "检查完成：发现 {0} 条（倒序/跳变 {1}，长等待 {2}，不对应 {3}，错误 {4}），计划修改 {5} 文件/{6} 格。".format(
                len(items),
                counts[diag.GROUP_REVERSAL_JUMP],
                counts[diag.GROUP_LONG_WAIT],
                counts[diag.GROUP_MISMATCH],
                counts[diag.GROUP_ERROR],
                summary["changed_files"],
                summary["changed_cells"],
            )
        )
        self._set_busy(False, "检查完成：{0}".format(summary["post_check"]["message"]))
        if not suppress_empty_alert and summary["errors"] > 0 and inv["csv_files"] == 0:
            first_msg = report["errors"][0]["message"] if report["errors"] else "未找到可检查的 CSV 或文本表格。"
            messagebox.showwarning(
                APP_TITLE,
                "未发现可检查的时间表格：\n\n{0}\n\n目标：{1}".format(first_msg, target),
            )

    def _update_banner(self, plan, report, items, summary):
        counts = summary["group_counts"]
        missing_summary = not report["inventory"]["summary_files"] and not plan.options.time_only and plan.single_file is None
        ss_sum = summary.get("suite_summary") or {}
        suite_note = "、Suite异常 {0}".format(ss_sum["issue_suites"]) if ss_sum.get("issue_suites") else ""
        if summary["errors"] > 0:
            if summary["errors"] == 1 and report["errors"]:
                self.status_banner_var.set("检查未通过：{0}".format(report["errors"][0]["message"]))
            else:
                self.status_banner_var.set("发现 {0} 项严重错误，请处理后重试。".format(summary["errors"]))
            self.banner_label.configure(foreground="#B00020")
        elif not report["can_apply"]:
            self.status_banner_var.set("严格模式下存在 {0} 项警告，已阻止写入。".format(summary["warnings"]))
            self.banner_label.configure(foreground="#B25E09")
        elif summary["changed_cells"] > 0:
            prefix = "无外部Summary；" if missing_summary else ""
            self.status_banner_var.set(
                "{0}倒序/跳变 {1}、长等待 {2}、不对应 {3}{4}  →  预计改 {5} 文件 / {6} 格".format(
                    prefix,
                    counts[diag.GROUP_REVERSAL_JUMP],
                    counts[diag.GROUP_LONG_WAIT],
                    counts[diag.GROUP_MISMATCH],
                    suite_note,
                    summary["changed_files"],
                    summary["changed_cells"],
                )
            )
            self.banner_label.configure(foreground="#B25E09")
        elif missing_summary:
            self.status_banner_var.set("未找到外部 Summary，仅检查了内部明细时间连续性。")
            self.banner_label.configure(foreground="#B25E09")
        elif items or ss_sum.get("issue_suites"):
            auto_parts = []
            if ss_sum.get("backfill_orphans"):
                auto_parts.append("可回填 Summary {0} 行".format(ss_sum["backfill_orphans"]))
            if ss_sum.get("safe_missing_csvs"):
                auto_parts.append("可生成缺失 CSV {0} 份".format(ss_sum["safe_missing_csvs"]))
            if ss_sum.get("name_mismatches"):
                auto_parts.append("名称不一致 {0} 处".format(ss_sum["name_mismatches"]))
            if auto_parts:
                self.status_banner_var.set(
                    "发现结构待同步项（{0}）→ 可直接点击「执行修复」先同步结构再自动对齐时间。".format(
                        "、".join(auto_parts)
                    )
                )
            else:
                self.status_banner_var.set(
                    "共 {0} 条提示项{1}；无需修改时间单元格。".format(len(items), suite_note)
                )
            self.banner_label.configure(foreground="#B25E09")
        else:
            self.status_banner_var.set("检查通过：时间连续且汇总与明细完全一致。")
            self.banner_label.configure(foreground="#1B5E20")

    def on_select_group(self, group_key):
        self.filter_group_var.set(group_key)
        self._refresh_issue_tree()

    def on_switch_ignore_long_gaps(self):
        if self.busy:
            return
        self._suspend_invalidation = True
        self.ignore_long_gaps_var.set(True)
        self._suspend_invalidation = False
        target = self._target_path()
        if not _safe_exists(target):
            messagebox.showerror(APP_TITLE, "所选路径不存在或格式无效：\n{0}".format(target))
            return
        try:
            options = self._build_options()
        except core.RepairError as exc:
            messagebox.showerror(APP_TITLE, str(exc))
            return
        self._persist_prefs(target)
        self._run_plan_async(target, options, self.last_allow_parent, "正在按“保留长等待”策略重算...")

    def _refresh_issue_tree(self):
        self._clear_tree(self.issues_tree)
        group_filter = self.filter_group_var.get()
        only_rep = self.only_repairable_var.get()
        keyword = self.search_var.get().strip().casefold()

        for key, btn in self.filter_buttons.items():
            btn.configure(style="ActiveFilter.TButton" if key == group_filter else "TButton")

        self.filtered_items = []
        for item in self.all_items:
            if group_filter != "all" and item["group"] != group_filter:
                continue
            if only_rep and not item["repairable"]:
                continue
            if keyword:
                hay = " ".join([
                    item["title"],
                    item["suite_story"],
                    item["rel_file"],
                    str(item["row"] or ""),
                    item["message"],
                ]).casefold()
                if keyword not in hay:
                    continue
            self.filtered_items.append(item)
            mark = ("☐ 保留" if item["ignored"] else "☑ 修复") if item["repairable"] else "-"
            cascade_txt = str(item["cascade_count"]) if item["cascade_count"] else "-"
            self.issues_tree.insert(
                "",
                tk.END,
                iid=str(len(self.filtered_items) - 1),
                values=(
                    mark,
                    item["level_label"],
                    item["title"],
                    item["suite_story"],
                    item["row"] if item["row"] is not None else "-",
                    item["deviation"],
                    cascade_txt,
                ),
                tags=(item["level"],),
            )

        if self.filtered_items:
            self.issues_tree.selection_set("0")
            self.issues_tree.focus("0")
            self._show_inspector(self.filtered_items[0])
        else:
            self._show_inspector(None)

    def _refresh_changes_pane(self):
        self._clear_tree(self.change_files_tree)
        self._clear_tree(self.change_rows_tree)
        for idx, entry in enumerate(self.grouped_changes):
            self.change_files_tree.insert(
                "",
                tk.END,
                iid=str(idx),
                values=(entry["rel_file"], entry["kind"], entry["encoding"], entry["change_count"]),
            )
        if self.grouped_changes:
            self.change_files_tree.selection_set("0")
            self._show_file_changes(self.grouped_changes[0])

    def _show_file_changes(self, entry):
        self._clear_tree(self.change_rows_tree)
        for ch in entry["changes"]:
            self.change_rows_tree.insert(
                "",
                tk.END,
                values=(ch["row"], ch["column"], ch["old"], ch["new"]),
            )

    def _selected_issue(self):
        sel = self.issues_tree.selection()
        if not sel:
            return None
        idx = int(sel[0])
        if 0 <= idx < len(self.filtered_items):
            return self.filtered_items[idx]
        return None

    def _can_toggle_item(self, item):
        return (
            item is not None
            and item["repairable"]
            and item["break_key"] is not None
            and not self.busy
            and self.plan is not None
            and self.plan.status == "preview"
        )

    def _update_inspector_buttons(self, item):
        has_file = item is not None and _safe_is_file(item["file"])
        self.preview_row_btn.configure(state=tk.NORMAL if has_file else tk.DISABLED)
        self.locate_dir_btn.configure(state=tk.NORMAL if item is not None else tk.DISABLED)
        self.open_file_btn.configure(state=tk.NORMAL if has_file else tk.DISABLED)
        self.copy_detail_btn.configure(state=tk.NORMAL if item is not None else tk.DISABLED)
        self.toggle_item_btn.configure(state=tk.NORMAL if self._can_toggle_item(item) else tk.DISABLED)

    def _show_inspector(self, item):
        self.inspector_text.configure(state=tk.NORMAL)
        self.inspector_text.delete("1.0", tk.END)
        if item is not None:
            text = format_context_text(item)
            for idx, line in enumerate(text.splitlines()):
                prefix = "\n" if idx > 0 else ""
                if idx == 0:
                    self.inspector_text.insert(tk.END, prefix + line, "hdr")
                elif line.startswith("──"):
                    self.inspector_text.insert(tk.END, prefix + line, "sec")
                elif "  →  " in line:
                    self.inspector_text.insert(tk.END, prefix + line, "chg")
                else:
                    self.inspector_text.insert(tk.END, prefix + line)
        else:
            self.inspector_text.insert("1.0", "选择左侧条目即可查看详情与时间变化对比。")
        self.inspector_text.configure(state=tk.DISABLED)
        self._update_inspector_buttons(item)

    def on_issue_selected(self, _event=None):
        self._show_inspector(self._selected_issue())

    def on_issue_click(self, event):
        region = self.issues_tree.identify("region", event.x, event.y)
        col = self.issues_tree.identify_column(event.x)
        iid = self.issues_tree.identify_row(event.y)
        if region == "cell" and col == "#1" and iid:
            item = self.filtered_items[int(iid)]
            if self._can_toggle_item(item):
                self.issues_tree.selection_set(iid)
                self.on_toggle_selected_item()
                return "break"

    def on_issue_double_click(self, event=None):
        if event is not None:
            if self.issues_tree.identify_region(event.x, event.y) != "cell" or not self.issues_tree.identify_row(event.y):
                return
        self.on_preview_selected_row()

    def on_issue_right_click(self, event):
        iid = self.issues_tree.identify_row(event.y)
        if iid:
            self.issues_tree.selection_set(iid)
            self.on_issue_selected()
            item = self._selected_issue()
            has_file = item is not None and _safe_is_file(item["file"])
            self.issue_menu.entryconfigure(0, state=tk.NORMAL if has_file else tk.DISABLED)
            self.issue_menu.entryconfigure(2, state=tk.NORMAL if has_file else tk.DISABLED)
            self.issue_menu.entryconfigure(4, state=tk.NORMAL if self._can_toggle_item(item) else tk.DISABLED)
            self.issue_menu.tk_popup(event.x_root, event.y_root)

    def on_toggle_selected_item(self):
        item = self._selected_issue()
        if not self._can_toggle_item(item):
            return
        target = self._target_path()
        if not _safe_exists(target):
            messagebox.showerror(APP_TITLE, "所选路径不存在或格式无效：\n{0}".format(target))
            return
        key = item["break_key"]
        if key in self.ignored_breaks:
            self.ignored_breaks.remove(key)
        else:
            self.ignored_breaks.add(key)
        try:
            options = self._build_options()
        except core.RepairError as exc:
            messagebox.showerror(APP_TITLE, str(exc))
            return
        self._run_plan_async(target, options, self.last_allow_parent, "正在按勾选决策重新计算预览...")

    # --- Suite Sequence Sync handlers ---

    def _refresh_suite_tab(self):
        """Populate the Suite Analysis tree from last_summary['suite_analysis']."""
        self._clear_tree(self.suite_tree)
        self.suite_analysis_data = None
        if self.last_summary is None or "suite_analysis" not in self.last_summary:
            self.bottom_tabs.tab(1, text="Suite 序列同步")
            self._update_suite_buttons()
            return
        sa = self.last_summary["suite_analysis"]
        self.suite_analysis_data = sa
        suites = sa.get("suites", [])
        issue_count = 0
        for idx, s in enumerate(suites):
            if s["status"] == "完整对应":
                tags = ("ok",)
            elif s.get("missing_csvs") and not s.get("summary_continuous"):
                tags = ("broken",)
                issue_count += 1
            else:
                tags = ("issue",)
                issue_count += 1
            self.suite_tree.insert(
                "",
                tk.END,
                iid=str(idx),
                values=(
                    s.get("display_suite") or s["suite"],
                    s["summary_seq_range"],
                    s["disk_seq_range"],
                    s["status"],
                ),
                tags=tags,
            )
        tab_title = "Suite 序列同步 ({0} 异常)".format(issue_count) if issue_count else "Suite 序列同步"
        self.bottom_tabs.tab(1, text=tab_title)
        if suites:
            # Auto-select first abnormal suite if any so problems are immediately visible.
            first_bad = next((str(i) for i, s in enumerate(suites) if s["status"] != "完整对应"), "0")
            self.suite_tree.selection_set(first_bad)
            self.suite_tree.focus(first_bad)
            self.suite_tree.see(first_bad)
            self._show_suite_detail(suites[int(first_bad)])
        else:
            self._show_suite_detail(None)
        self._update_suite_buttons()

    def _update_suite_buttons(self):
        """Enable/disable Suite action buttons based on current analysis."""
        sa = self.suite_analysis_data
        has_missing = False
        has_backfill = False
        has_mismatch = False
        has_extra_orphan = False
        if sa:
            for s in sa.get("suites", []):
                if s.get("missing_csvs"):
                    has_missing = True
                if s.get("name_mismatches"):
                    has_mismatch = True
                for orph in s.get("orphan_stories", []):
                    if orph.get("fills_summary_gap"):
                        has_backfill = True
                    else:
                        has_extra_orphan = True
            if sa.get("orphan_unscoped"):
                has_extra_orphan = True
        can_act = self.plan is not None and not self.busy
        self.gen_missing_btn.configure(state=tk.NORMAL if can_act and has_missing else tk.DISABLED)
        self.backfill_btn.configure(state=tk.NORMAL if can_act and has_backfill else tk.DISABLED)
        self.fix_name_btn.configure(state=tk.NORMAL if can_act and has_mismatch else tk.DISABLED)
        self.quarantine_btn.configure(state=tk.NORMAL if can_act and has_extra_orphan else tk.DISABLED)

    def _selected_suite(self):
        sel = self.suite_tree.selection()
        if not sel or self.suite_analysis_data is None:
            return None
        idx = int(sel[0])
        suites = self.suite_analysis_data.get("suites", [])
        return suites[idx] if 0 <= idx < len(suites) else None

    def on_suite_selected(self, _event=None):
        self._show_suite_detail(self._selected_suite())

    def _show_suite_detail(self, suite_info):
        self.suite_detail_text.configure(state=tk.NORMAL)
        self.suite_detail_text.delete("1.0", tk.END)
        if suite_info is None:
            unscoped = (self.suite_analysis_data or {}).get("orphan_unscoped", [])
            if unscoped:
                lines = ["未归属任何 Suite 的孤立 CSV ({0})：".format(len(unscoped))]
                lines.extend("  • {0}".format(o["path"]) for o in unscoped[:30])
                self.suite_detail_text.insert("1.0", "\n".join(lines))
            else:
                self.suite_detail_text.insert("1.0", "选中左侧 Suite 查看序列完整性与补全详情。")
            self.suite_detail_text.configure(state=tk.DISABLED)
            return

        lines = []
        lines.append("{0}   ({1})".format(suite_info.get("display_suite") or suite_info["suite"], suite_info["status"]))
        lines.append("Summary：{0} 条  [{1}]  {2}".format(
            suite_info["summary_count"],
            suite_info["summary_seq_range"],
            "连续" if suite_info["summary_continuous"] else "断号",
        ))
        lines.append("磁盘文件：{0} 份  [{1}]  {2}".format(
            suite_info["disk_count"],
            suite_info["disk_seq_range"],
            "连续" if suite_info["disk_continuous"] else "断号或缺失",
        ))

        if suite_info.get("missing_csvs"):
            lines.append("")
            tag = "Summary连续，可按Summary时间生成" if suite_info["summary_continuous"] else "⚠️ Summary本身断号，需由您确认是否仍按现有行生成"
            lines.append("── 磁盘缺失 CSV ({0}，{1}) ──".format(len(suite_info["missing_csvs"]), tag))
            for m in suite_info["missing_csvs"]:
                lines.append("  行{0}: {1}  →  {2}".format(
                    m["summary_row"], m.get("story_name") or Path(m["target_path"]).name, m["target_path"]
                ))

        if suite_info.get("name_mismatches"):
            lines.append("")
            lines.append("── 同序号名称不一致 ({0}) ──".format(len(suite_info["name_mismatches"])))
            for nm in suite_info["name_mismatches"]:
                lines.append("  序号{0}: Summary=\"{1}\"  ↔  磁盘=\"{2}\"".format(
                    nm.get("seq", "-"), nm["summary_story"], Path(nm["disk_path"]).name
                ))

        backfills = [o for o in suite_info.get("orphan_stories", []) if o.get("fills_summary_gap")]
        extras = [o for o in suite_info.get("orphan_stories", []) if not o.get("fills_summary_gap")]
        if backfills:
            lines.append("")
            lines.append("── Summary 缺行、磁盘完整 ({0}，可回填Summary) ──".format(len(backfills)))
            for orph in backfills:
                lines.append("  {0}  ({1}步, {2} → {3}, {4})".format(
                    Path(orph["path"]).name,
                    orph["steps_count"],
                    orph["first_start_text"] or "-",
                    orph["last_end_text"] or "-",
                    orph["result"],
                ))
        if extras:
            lines.append("")
            lines.append("── 多余孤立 CSV ({0}，可隔离至备份区) ──".format(len(extras)))
            for orph in extras:
                lines.append("  {0}  ({1}步, {2})".format(
                    Path(orph["path"]).name, orph["steps_count"], orph["result"]
                ))

        self.suite_detail_text.insert("1.0", "\n".join(lines))
        self.suite_detail_text.configure(state=tk.DISABLED)

    def on_generate_missing_csvs(self):
        if self.busy or self.plan is None or self.suite_analysis_data is None:
            return
        safe_missing = []
        disc_missing = []
        for s in self.suite_analysis_data.get("suites", []):
            for m in s.get("missing_csvs", []):
                if m.get("summary_seq_continuous"):
                    safe_missing.append(m)
                else:
                    disc_missing.append(m)

        if not safe_missing and not disc_missing:
            messagebox.showinfo(APP_TITLE, "当前没有缺失的明细 CSV。")
            return

        targets = []
        if safe_missing and not disc_missing:
            preview = "\n".join("  • {0}".format(Path(m["target_path"]).name) for m in safe_missing[:15])
            if len(safe_missing) > 15:
                preview += "\n  ... 共 {0} 个".format(len(safe_missing))
            if not messagebox.askyesno(
                "生成缺失明细 CSV",
                "以下缺失 CSV 所属 Suite 在 Summary 中序号连续，将按 Summary 时间生成（共 {0} 个）：\n\n{1}\n\n是否确认生成？".format(
                    len(safe_missing), preview
                ),
            ):
                return
            targets = safe_missing
        elif safe_missing and disc_missing:
            answer = messagebox.askyesnocancel(
                "存在连续与断号两类 Suite",
                "检测到：\n"
                "• Summary 序号连续的缺失 CSV：{0} 个（推荐生成）\n"
                "• Summary 本身断号的缺失 CSV：{1} 个（需人工决定）\n\n"
                "请选择生成范围：\n"
                "  是 → 仅生成连续 Suite 的 {0} 个 CSV\n"
                "  否 → 全部生成（共 {2} 个）\n"
                "  取消 → 放弃".format(len(safe_missing), len(disc_missing), len(safe_missing) + len(disc_missing)),
            )
            if answer is None:
                return
            targets = safe_missing if answer else (safe_missing + disc_missing)
        else:
            preview = "\n".join(
                "  • {0}（Summary {1} 断号）".format(Path(m["target_path"]).name, m["suite"])
                for m in disc_missing[:15]
            )
            if len(disc_missing) > 15:
                preview += "\n  ... 共 {0} 个".format(len(disc_missing))
            if not messagebox.askyesno(
                "Summary 序号不连续，请确认",
                "以下缺失 CSV 所属 Suite 在 Summary 中本身存在断号（共 {0} 个）：\n\n{1}\n\n"
                "缺失的断号无法自动凭空补齐。是否仍按现有 Summary 记录生成这 {0} 个文件？".format(
                    len(disc_missing), preview
                ),
            ):
                return
            targets = disc_missing

        try:
            created = suite_sync.generate_missing_story_csvs(self.plan, targets)
            self._log("已按 Summary 生成 {0} 个明细 CSV 文件".format(len(created)))
            messagebox.showinfo(APP_TITLE, "已成功生成 {0} 个明细 CSV 文件，即将重新检查验证。".format(len(created)))
            self.on_check(reset_ignored=False, reuse_parent_choice=True)
        except Exception as exc:
            messagebox.showerror(APP_TITLE, "生成失败：\n{0}".format(exc))

    def on_backfill_summary_rows(self):
        if self.busy or self.plan is None or self.suite_analysis_data is None:
            return
        candidates = []
        for s in self.suite_analysis_data.get("suites", []):
            for orph in s.get("orphan_stories", []):
                if orph.get("fills_summary_gap"):
                    candidates.append(orph)
        if not candidates:
            messagebox.showinfo(APP_TITLE, "当前没有可回填到 Summary 的顺序明细 CSV。")
            return

        preview = "\n".join(
            "  • {0}  /  {1}  ({2}步, {3})".format(
                it["suite"], Path(it["path"]).name, it["steps_count"], it["result"]
            )
            for it in candidates[:18]
        )
        if len(candidates) > 18:
            preview += "\n  ... 共 {0} 个".format(len(candidates))

        if not messagebox.askyesno(
            "确认回填 Summary 缺失行",
            "检测到磁盘存在完整的 Story 文件但 Summary 中缺少以下 {0} 条记录：\n\n{1}\n\n"
            "写入前会自动备份原 Summary.csv 并按序号插回对应位置。是否确认执行？".format(
                len(candidates), preview
            ),
        ):
            return
        try:
            inserted, _ = suite_sync.insert_summary_rows_from_orphans(self.plan, candidates)
            self._log("已从磁盘明细回填 {0} 条记录到 Summary".format(inserted))
            messagebox.showinfo(APP_TITLE, "已成功回填 {0} 条记录到 Summary，即将重新检查验证。".format(inserted))
            self.on_check(reset_ignored=False, reuse_parent_choice=True)
        except Exception as exc:
            messagebox.showerror(APP_TITLE, "回填失败：\n{0}".format(exc))

    def on_fix_name_mismatches(self):
        if self.busy or self.plan is None or self.suite_analysis_data is None:
            return
        all_mm = []
        for s in self.suite_analysis_data.get("suites", []):
            all_mm.extend(s.get("name_mismatches", []))
        if not all_mm:
            messagebox.showinfo(APP_TITLE, "没有发现名称不一致的项目。")
            return
        detail_lines = [
            "  • {0} 序号{1}: Summary=\"{2}\" ↔ 磁盘=\"{3}\"".format(
                nm["suite"], nm.get("seq", "-"), nm["summary_story"], Path(nm["disk_path"]).name
            )
            for nm in all_mm[:18]
        ]
        answer = messagebox.askyesnocancel(
            "修正名称不一致",
            "发现 {0} 处同序号文件名不一致：\n\n{1}\n\n"
            "请选择统一方式：\n"
            "  是 → 更新 Summary 表中的名称以匹配磁盘\n"
            "  否 → 重命名磁盘 CSV 以匹配 Summary\n"
            "  取消 → 放弃".format(len(all_mm), "\n".join(detail_lines)),
        )
        if answer is None:
            return
        mode = "update_summary" if answer else "rename_csv"
        try:
            suite_sync.resolve_name_mismatches(self.plan, all_mm, mode=mode)
            self._log("已修正 {0} 处名称不一致（模式：{1}）".format(len(all_mm), mode))
            messagebox.showinfo(APP_TITLE, "已修正 {0} 处名称不一致，即将重新检查验证。".format(len(all_mm)))
            self.on_check(reset_ignored=False, reuse_parent_choice=True)
        except Exception as exc:
            messagebox.showerror(APP_TITLE, "修正失败：\n{0}".format(exc))

    def on_quarantine_orphans(self):
        if self.busy or self.plan is None or self.suite_analysis_data is None:
            return
        all_orphans = []
        for s in self.suite_analysis_data.get("suites", []):
            for orph in s.get("orphan_stories", []):
                if not orph.get("fills_summary_gap", False):
                    all_orphans.append(orph["path"])
        for orph in self.suite_analysis_data.get("orphan_unscoped", []):
            all_orphans.append(orph["path"])
        if not all_orphans:
            messagebox.showinfo(APP_TITLE, "没有可隔离的多余孤立 CSV（填补 Summary 断号的文件建议先使用「回填Summary行」）。")
            return
        names = "\n".join("  • {0}".format(Path(p).name) for p in all_orphans[:18])
        if len(all_orphans) > 18:
            names += "\n  ... 共 {0} 个".format(len(all_orphans))
        confirmed = messagebox.askyesno(
            "隔离多余孤立 CSV",
            "将 {0} 个未被 Summary 引用的多余 CSV 移入备份隔离区（不会删除）：\n\n{1}\n\n是否确认？".format(
                len(all_orphans), names
            ),
        )
        if not confirmed:
            return
        try:
            quarantine_dir, moved = suite_sync.quarantine_orphan_files(self.plan, all_orphans)
            self._log("已隔离 {0} 个孤立 CSV 到 {1}".format(len(moved), quarantine_dir))
            messagebox.showinfo(APP_TITLE, "已隔离 {0} 个文件到备份隔离区，即将重新检查验证。".format(len(moved)))
            self.on_check(reset_ignored=False, reuse_parent_choice=True)
        except Exception as exc:
            messagebox.showerror(APP_TITLE, "隔离失败：\n{0}".format(exc))

    def on_preview_selected_row(self):
        item = self._selected_issue()
        if item is None:
            return
        path = Path(item["file"])
        if not path.is_file():
            dialogs.open_in_explorer(path)
            return
        dialogs.CsvRowPreviewDialog(self.root, path, highlight_row=item["row"])

    def on_locate_selected_file(self):
        item = self._selected_issue()
        if item is not None:
            dialogs.open_in_explorer(item["file"])

    def on_open_selected_file(self):
        item = self._selected_issue()
        if item is not None:
            dialogs.open_with_default_app(item["file"])

    def on_copy_selected_path(self):
        item = self._selected_issue()
        if item is None:
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(item["file"])
        self.footer_var.set("已复制路径：{0}".format(item["file"]))

    def on_copy_selected_detail(self):
        item = self._selected_issue()
        if item is None:
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(format_context_text(item))
        self.footer_var.set("已复制完整诊断详情到剪贴板")

    def on_change_file_selected(self, _event=None):
        sel = self.change_files_tree.selection()
        if not sel:
            return
        idx = int(sel[0])
        if 0 <= idx < len(self.grouped_changes):
            self._show_file_changes(self.grouped_changes[idx])

    def on_change_file_double_click(self, event=None):
        if event is not None:
            if self.change_files_tree.identify_region(event.x, event.y) != "cell" or not self.change_files_tree.identify_row(event.y):
                return
        sel = self.change_files_tree.selection()
        if not sel:
            return
        idx = int(sel[0])
        if 0 <= idx < len(self.grouped_changes):
            entry = self.grouped_changes[idx]
            first_row = entry["changes"][0]["row"] if entry["changes"] else None
            dialogs.CsvRowPreviewDialog(self.root, entry["file"], highlight_row=first_row)

    def on_repair(self):
        if self.busy or self.plan is None or self.last_report is None or self.last_summary is None:
            return
        caps = self._repair_capabilities()
        can_time = caps["can_time_repair"]
        backfill_items = caps["backfill_items"]
        safe_missing_items = caps["safe_missing_items"]
        name_mismatches = caps["name_mismatches"]
        disc_missing_items = caps["disc_missing_items"]
        has_auto_struct = bool(backfill_items or safe_missing_items)

        # Case 1: Only manual-decision structural items remain (no time changes, no auto-sync items).
        if not can_time and not has_auto_struct:
            if name_mismatches:
                self.bottom_tabs.select(1)
                self.on_fix_name_mismatches()
                return
            if disc_missing_items:
                self.bottom_tabs.select(1)
                self.on_generate_missing_csvs()
                return
            messagebox.showinfo(APP_TITLE, "当前没有需要修复的项目。")
            return

        # Case 2: Safe structural auto-sync items exist (either alone or together with time changes).
        # Priority rule: ALWAYS sync structure (backfill Summary / generate continuous CSV) BEFORE repairing timestamps!
        if has_auto_struct:
            struct_lines = []
            if backfill_items:
                struct_lines.append("• 从磁盘回填 {0} 条缺失记录到 Summary.csv".format(len(backfill_items)))
            if safe_missing_items:
                struct_lines.append("• 按连续 Summary 生成 {0} 个缺失明细 CSV".format(len(safe_missing_items)))
            struct_desc = "\n".join(struct_lines)
            if can_time:
                files_count = len(self.plan.changed_documents())
                cells_count = len(self.last_report["changes"])
                answer = messagebox.askyesnocancel(
                    "确认修复顺序（推荐先结构同步，再修时间）",
                    "同时检测到 Suite 结构缺漏与时间链异常：\n\n"
                    "【优先级 1：结构同步】\n{0}\n\n"
                    "【优先级 2：时间链修复】\n• 当前预计修改 {1} 个文件共 {2} 个时间单元格（结构同步后将自动重算）\n\n"
                    "说明：若先修时间再回填行，插回的行会再次打断时间链。推荐一步到位先同步结构、再一次性修平时间（全程自动备份）。\n\n"
                    "• 是（推荐）→ 先完成结构同步，再自动重算并一次性修复时间链\n"
                    "• 否 → 仅修复当前时间单元格（暂不回填/生成）\n"
                    "• 取消 → 放弃操作".format(struct_desc, files_count, cells_count),
                )
                if answer is None:
                    self._log("用户取消了修复操作，未修改任何文件。")
                    return
                if answer:
                    self._run_unified_repair_async(backfill_items, safe_missing_items)
                    return
                # User explicitly chose "No" -> fall through to time-only repair.
            else:
                confirmed = messagebox.askyesno(
                    "确认执行结构同步与时间对齐",
                    "检测到以下可自动同步的 Suite 结构问题：\n\n{0}\n\n"
                    "执行顺序（全程自动备份）：\n"
                    "1. 先备份原文件并完成上述结构同步\n"
                    "2. 自动重新检查时间链；若插回记录导致时间错位，一并修平并复检\n\n"
                    "是否确认执行？".format(struct_desc),
                )
                if not confirmed:
                    self._log("用户取消了结构同步与修复操作。")
                    return
                self._run_unified_repair_async(backfill_items, safe_missing_items)
                return

        # Case 3: Time-cell repair only.
        locked = self.plan.check_file_locks()
        if locked:
            messagebox.showerror(
                "文件正被占用",
                "以下文件正被其他程序（如 Excel）打开锁定或为只读属性，请先处理后再试：\n\n"
                + "\n".join(str(p) for p in locked[:10]),
            )
            return

        files_count = len(self.plan.changed_documents())
        cells_count = len(self.last_report["changes"])
        if files_count == 0:
            messagebox.showinfo(APP_TITLE, "当前没有需要修复的文件。")
            return

        warnings_count = self.last_summary["warnings"]
        extra_note = (
            "\n注意：仍有 {0} 项警告/缺失项无法自动补全，修复后请结合诊断列表人工核对。".format(warnings_count)
            if warnings_count
            else ""
        )
        confirmed = messagebox.askyesno(
            "确认执行修复",
            "本次将修改 {0} 个文件共 {1} 个时间单元格（ExecutionTime 耗时列不会改变）。\n"
            "写入前会自动完整备份原文件至：\n{2}\n{3}\n\n是否确认执行修复？".format(
                files_count, cells_count, self.plan.data_root / core.BACKUP_DIR, extra_note
            ),
        )
        if not confirmed:
            self._log("用户取消了修复操作，未修改任何文件。")
            return

        plan = self.plan
        target = self._target_path()
        allow_parent = self.last_allow_parent
        try:
            recheck_options = self._build_options()
        except core.RepairError:
            recheck_options = plan.options
        self._set_busy(True, "正在备份原文件、写入修复并自动复检...")
        self._log("开始执行修复：计划修改 {0} 个文件 / {1} 个单元格...".format(files_count, cells_count))

        def worker():
            try:
                plan.apply()
                applied_report = plan.report()
            except Exception as exc:
                self._ui_queue.put(("repair_failed", exc))
                return
            recheck_bundle = None
            recheck_error = None
            try:
                recheck_plan = core.build_plan(target, recheck_options, allow_parent_summary=allow_parent)
                missing_notice = (
                    recheck_plan.single_file is None
                    and len(recheck_plan.summary_paths) == 0
                    and not recheck_plan.options.time_only
                    and not recheck_plan.errors
                )
                recheck_report, recheck_items, recheck_grouped, recheck_summary = diag.build_diagnostics(
                    recheck_plan, missing_summary_notice=missing_notice
                )
                recheck_bundle = (recheck_plan, recheck_report, recheck_items, recheck_grouped, recheck_summary)
            except Exception as exc:
                recheck_error = exc
            self._ui_queue.put(("repair_done", (plan, applied_report, recheck_bundle, recheck_error, target)))

        threading.Thread(target=worker, daemon=True).start()

    def _run_unified_repair_async(self, backfill_items, safe_missing_items):
        plan = self.plan
        target = self._target_path()
        allow_parent = self.last_allow_parent
        try:
            recheck_options = self._build_options()
        except core.RepairError:
            recheck_options = plan.options

        self._set_busy(True, "正在按优先级执行：1.结构同步 → 2.重算时间链 → 3.自动复检...")
        self._log(
            "开始一键联动修复：回填 Summary {0} 行、生成缺失 CSV {1} 份，随后自动重算并修平时间链...".format(
                len(backfill_items), len(safe_missing_items)
            )
        )

        def worker():
            stats = {
                "backfilled": 0,
                "generated_csvs": 0,
                "changed_files": 0,
                "changed_cells": 0,
                "backups": [],
                "time_error": None,
                "strict_blocked": False,
            }
            try:
                if backfill_items:
                    inserted, bf_backups = suite_sync.insert_summary_rows_from_orphans(plan, backfill_items)
                    stats["backfilled"] = inserted
                    stats["backups"].extend(str(p) for p in bf_backups)
                if safe_missing_items:
                    created = suite_sync.generate_missing_story_csvs(plan, safe_missing_items)
                    stats["generated_csvs"] = len(created)
            except Exception as exc:
                self._ui_queue.put(("repair_failed", exc))
                return

            try:
                mid_plan = core.build_plan(target, recheck_options, allow_parent_summary=allow_parent)
                if mid_plan.changed_documents():
                    if mid_plan.errors:
                        stats["time_error"] = mid_plan.errors[0]["message"]
                    elif mid_plan.options.strict and mid_plan.warnings():
                        stats["strict_blocked"] = True
                    else:
                        mid_plan.apply()
                        rep = mid_plan.report()
                        stats["changed_files"] = len(rep["changed_files"])
                        stats["changed_cells"] = len(rep["changes"])
                        if mid_plan.backup_path:
                            stats["backups"].append(str(mid_plan.backup_path))
            except Exception as exc:
                stats["time_error"] = str(exc)

            recheck_bundle = None
            recheck_error = None
            try:
                final_plan = core.build_plan(target, recheck_options, allow_parent_summary=allow_parent)
                missing_notice = (
                    final_plan.single_file is None
                    and len(final_plan.summary_paths) == 0
                    and not final_plan.options.time_only
                    and not final_plan.errors
                )
                final_report, final_items, final_grouped, final_summary = diag.build_diagnostics(
                    final_plan, missing_summary_notice=missing_notice
                )
                recheck_bundle = (final_plan, final_report, final_items, final_grouped, final_summary)
            except Exception as exc:
                recheck_error = exc

            self._ui_queue.put(("unified_repair_done", (stats, recheck_bundle, recheck_error, target)))

        threading.Thread(target=worker, daemon=True).start()

    def _on_unified_repair_done(self, stats, recheck_bundle, recheck_error, target):
        if stats["backups"]:
            self.last_backup_dir = stats["backups"][-1]
        done_parts = []
        if stats["backfilled"]:
            done_parts.append("回填 Summary {0} 行".format(stats["backfilled"]))
        if stats["generated_csvs"]:
            done_parts.append("生成缺失 CSV {0} 份".format(stats["generated_csvs"]))
        if stats["changed_cells"]:
            done_parts.append("修复时间 {0} 文件/{1} 格".format(stats["changed_files"], stats["changed_cells"]))
        summary_action = "、".join(done_parts) if done_parts else "已完成结构同步"
        self._log("联动修复完成：{0}".format(summary_action))

        if recheck_bundle is None:
            self._clear_results_view()
            self._set_busy(False, "联动修复完成（自动复检异常，请手动点击“开始检查”）")
            self.status_banner_var.set("联动修复完成（{0}），但自动复检异常：{1}".format(summary_action, recheck_error))
            self.banner_label.configure(foreground="#B25E09")
            messagebox.showinfo(
                APP_TITLE,
                "已完成：{0}。\n提示：自动复检异常（{1}），请手动点击“开始检查”。".format(summary_action, recheck_error),
            )
            return

        recheck_plan, recheck_report, recheck_items, recheck_grouped, recheck_summary = recheck_bundle
        self._on_check_done(
            recheck_plan,
            recheck_report,
            recheck_items,
            recheck_grouped,
            recheck_summary,
            target,
            suppress_empty_alert=True,
        )

        rem_items = len(recheck_items)
        rem_suite = (recheck_summary.get("suite_summary") or {}).get("issue_suites", 0)
        extra_lines = []
        if stats["time_error"]:
            extra_lines.append("注意：结构已同步，但时间修复阶段遇到问题：{0}".format(stats["time_error"]))
        elif stats["strict_blocked"]:
            extra_lines.append("注意：结构已同步，但严格模式(--strict)下仍有警告，未自动写入时间修改。")

        if rem_items == 0 and rem_suite == 0 and recheck_summary["changed_cells"] == 0 and not extra_lines:
            self.status_banner_var.set("联动修复完成（{0}）→ 复检通过：结构与时间全部一致！".format(summary_action))
            self.banner_label.configure(foreground="#1B5E20")
            extra_lines.append("自动复检通过：未发现剩余结构或时间异常。")
        else:
            suite_txt = "、Suite 异常 {0} 处".format(rem_suite) if rem_suite else ""
            self.status_banner_var.set(
                "联动修复完成（{0}）→ 复检剩余 {1} 项提示/待确认项{2}。".format(
                    summary_action, rem_items, suite_txt
                )
            )
            self.banner_label.configure(foreground="#1B5E20" if recheck_summary["errors"] == 0 and not stats["time_error"] else "#B25E09")
            extra_lines.append("自动复检后剩余 {0} 项提示/待确认项{1}（已刷新列表）。".format(rem_items, suite_txt))

        backup_info = "\n备份位置：\n" + "\n".join(stats["backups"][:4]) if stats["backups"] else ""
        self.footer_var.set("联动修复完成并已自动复检（可通过“备份/还原”随时撤销）")
        messagebox.showinfo(
            APP_TITLE,
            "修复已完成！\n\n已执行：{0}\n{1}{2}".format(summary_action, "\n".join(extra_lines), backup_info),
        )

    def _on_repair_done(self, applied_plan, applied_report, recheck_bundle, recheck_error, target):
        self.last_backup_dir = str(applied_plan.backup_path) if applied_plan.backup_path else None
        backup_text = str(applied_plan.backup_path) if applied_plan.backup_path else "-"
        changed_files = len(applied_report["changed_files"])
        changed_cells = len(applied_report["changes"])
        self._log("修复完成：已更新 {0} 个文件 / {1} 个单元格，备份目录：{2}".format(changed_files, changed_cells, backup_text))

        if recheck_bundle is None:
            self._clear_results_view()
            self.plan = applied_plan
            self.last_report = applied_report
            self._set_busy(False, "修复已完成（自动复检异常，请点击“开始检查”手动复核）")
            self.status_banner_var.set(
                "修复完成（已更新 {0} 文件 / {1} 格，已备份），但自动复检异常：{2}".format(
                    changed_files, changed_cells, recheck_error
                )
            )
            self.banner_label.configure(foreground="#B25E09")
            messagebox.showinfo(
                APP_TITLE,
                "修复已完成！\n\n已修改 {0} 个文件（{1} 个时间单元格）。\n备份位置：\n{2}\n\n"
                "提示：自动复检时出现异常（{3}），请手动点击“开始检查”确认。".format(
                    changed_files, changed_cells, backup_text, recheck_error
                ),
            )
            return

        recheck_plan, recheck_report, recheck_items, recheck_grouped, recheck_summary = recheck_bundle
        # Immediately refresh the workbench with post-repair verification results so fixed issues disappear.
        self._on_check_done(
            recheck_plan,
            recheck_report,
            recheck_items,
            recheck_grouped,
            recheck_summary,
            target,
            suppress_empty_alert=True,
        )

        rem_items = len(recheck_items)
        rem_suite = (recheck_summary.get("suite_summary") or {}).get("issue_suites", 0)
        if rem_items == 0 and rem_suite == 0 and recheck_summary["changed_cells"] == 0:
            self.status_banner_var.set(
                "修复完成（已更新 {0} 文件 / {1} 格，已备份）→ 复检通过：所有时间问题已清零。".format(
                    changed_files, changed_cells
                )
            )
            self.banner_label.configure(foreground="#1B5E20")
            extra_done = "自动复检通过：未发现剩余时间异常。"
        else:
            suite_txt = "、Suite 异常 {0} 处".format(rem_suite) if rem_suite else ""
            self.status_banner_var.set(
                "修复完成（已更新 {0} 文件 / {1} 格，已备份）→ 复检剩余 {2} 项提示/保留项{3}。".format(
                    changed_files, changed_cells, rem_items, suite_txt
                )
            )
            self.banner_label.configure(foreground="#1B5E20" if recheck_summary["errors"] == 0 else "#B00020")
            extra_done = "自动复检后剩余 {0} 项提示/保留项{1}（已刷新列表）。".format(rem_items, suite_txt)

        self.footer_var.set("修复完成并已自动复检（可通过“备份/还原”随时撤销）")
        messagebox.showinfo(
            APP_TITLE,
            "修复已完成！\n\n已修改 {0} 个文件（{1} 个时间单元格）。\n{2}\n备份位置：\n{3}".format(
                changed_files, changed_cells, extra_done, backup_text
            ),
        )

    def _on_repair_failed(self, exc):
        self._set_busy(False, "修复失败")
        self.status_banner_var.set("修复失败：{0}".format(exc))
        self.banner_label.configure(foreground="#B00020")
        self._log("修复失败：{0}".format(exc))
        messagebox.showerror(APP_TITLE, "修复未完成：\n{0}".format(exc))

    def on_backup_manager(self):
        if self.busy:
            return
        target = self._target_path()
        if not _safe_exists(target):
            messagebox.showwarning(APP_TITLE, "请先选择有效的报告目录或文件。")
            return

        def on_restored(backup_path, restored):
            self._log("已从备份还原 {0} 个文件：{1}".format(len(restored), backup_path))
            self.on_check(reset_ignored=False, reuse_parent_choice=True)

        dialogs.BackupRestoreDialog(self.root, target, on_restored=on_restored)

    def on_export_report(self):
        if self.busy or self.last_report is None or self.last_summary is None:
            return
        initial_dir = self._target_path() or str(app_base_dir())
        if _safe_is_file(initial_dir):
            initial_dir = str(Path(initial_dir).parent)
        if not _safe_is_dir(initial_dir):
            initial_dir = str(app_base_dir())
        save_path = filedialog.asksaveasfilename(
            title="导出诊断与变更报告",
            initialdir=initial_dir,
            initialfile="time_repair_report.html",
            defaultextension=".html",
            filetypes=[
                ("HTML 可视化报告", "*.html"),
                ("CSV 诊断清单(Excel可直接打开)", "*.csv"),
                ("JSON 完整明细", "*.json"),
            ],
        )
        if not save_path:
            return
        target = Path(save_path).resolve()
        if self.plan is not None and (target in self.plan.documents or target == self.plan.single_file):
            messagebox.showerror(APP_TITLE, "导出路径不能覆盖输入 CSV 文件。")
            return
        try:
            suffix = target.suffix.casefold()
            if suffix == ".csv":
                diag.export_csv_report(target, self.all_items)
            elif suffix == ".json":
                diag.export_json_report(target, self.last_report)
            else:
                diag.export_html_report(
                    target, self.last_report, self.all_items, self.grouped_changes, self.last_summary
                )
            self._log("已导出报告：{0}".format(target))
            messagebox.showinfo(APP_TITLE, "报告已保存到：\n{0}".format(target))
        except Exception as exc:
            messagebox.showerror(APP_TITLE, "导出失败：\n{0}".format(exc))


def main():
    enable_windows_dpi_awareness()
    root = tk.Tk()
    TimeRepairApp(root)
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
