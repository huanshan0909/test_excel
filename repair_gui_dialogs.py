#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Modal dialogs for row-level CSV preview and one-click backup restoration."""

import csv
import io
import os
import subprocess
import sys
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk

import repair_result_times as core


def open_in_explorer(file_path):
    """Open file manager and highlight file_path on Windows."""
    path = Path(file_path)
    target = path if path.exists() else path.parent
    if not target.exists():
        messagebox.showinfo("提示", "路径不存在：\n{0}".format(file_path))
        return
    if sys.platform == "win32":
        try:
            if path.is_file():
                subprocess.Popen(["explorer", "/select,", str(path)])
            else:
                os.startfile(str(target))
        except OSError as exc:
            messagebox.showerror("无法打开文件夹", "打开目录失败：\n{0}\n\n原因：{1}".format(target, exc))
    else:
        messagebox.showinfo("文件位置", str(target))


def open_with_default_app(file_path):
    """Open a file using the OS default application."""
    path = Path(file_path)
    if not path.exists():
        messagebox.showinfo("提示", "文件不存在：\n{0}".format(file_path))
        return
    if sys.platform == "win32":
        try:
            os.startfile(str(path))
        except OSError as exc:
            messagebox.showerror("无法打开文件", "系统没有关联程序打开此文件，或文件无法访问：\n{0}\n\n原因：{1}".format(path, exc))
    else:
        messagebox.showinfo("文件路径", str(path))


def _read_table_rows(path):
    """Read CSV rows leniently for read-only preview without locking the file."""
    doc = None
    try:
        doc = core.load_csv(path)
    except Exception:
        doc = None
    if doc is not None:
        return doc.rows, doc.header_row
    raw = path.read_bytes()
    for codec, bom in core.encoding_candidates(raw, None):
        try:
            text = raw[len(bom):].decode(codec)
            for delimiter in (",", "\t", ";", "|"):
                rows = list(csv.reader(io.StringIO(text, newline=""), delimiter=delimiter))
                if rows and max(len(r) for r in rows) > 1:
                    return rows, 0
            return [[line] for line in text.splitlines()], None
        except UnicodeError:
            continue
    raise core.RepairError("无法解码文件内容：{0}".format(path))


class CsvRowPreviewDialog(tk.Toplevel):
    """Read-only CSV table viewer that jumps directly to and highlights a target row."""

    def __init__(self, parent, file_path, highlight_row=None, row_changes=None):
        super().__init__(parent)
        self.file_path = Path(file_path)
        self.highlight_row = highlight_row
        self.row_changes = row_changes or {}
        self.title("定位预览 - {0}".format(self.file_path.name))
        self.geometry("980x560")
        self.minsize(720, 420)
        self.transient(parent)

        self._build_ui()
        self._load_rows()

    def _build_ui(self):
        top = ttk.Frame(self, padding=(10, 8))
        top.pack(fill=tk.X)
        info = "文件：{0}".format(self.file_path)
        if self.highlight_row:
            info += "  |  定位到第 {0} 行".format(self.highlight_row)
        ttk.Label(top, text=info, wraplength=740).pack(side=tk.LEFT, fill=tk.X, expand=True)
        ttk.Button(top, text="在文件夹中选中", command=lambda: open_in_explorer(self.file_path)).pack(
            side=tk.RIGHT, padx=(6, 0)
        )
        ttk.Button(top, text="用默认软件打开", command=lambda: open_with_default_app(self.file_path)).pack(
            side=tk.RIGHT
        )

        body = ttk.Frame(self, padding=(10, 0, 10, 10))
        body.pack(fill=tk.BOTH, expand=True)
        self.tree = ttk.Treeview(body, show="headings")
        y_scroll = ttk.Scrollbar(body, orient=tk.VERTICAL, command=self.tree.yview)
        x_scroll = ttk.Scrollbar(body, orient=tk.HORIZONTAL, command=self.tree.xview)
        self.tree.configure(yscrollcommand=y_scroll.set, xscrollcommand=x_scroll.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        y_scroll.grid(row=0, column=1, sticky="ns")
        x_scroll.grid(row=1, column=0, sticky="ew")
        body.grid_rowconfigure(0, weight=1)
        body.grid_columnconfigure(0, weight=1)

        self.tree.tag_configure("target", background="#FFF3CD", foreground="#7A4100")
        self.tree.tag_configure("header", background="#E8EEF5")

    def _load_rows(self):
        if not self.file_path.is_file():
            messagebox.showerror("无法预览", "文件不存在：\n{0}".format(self.file_path), parent=self)
            self.destroy()
            return
        try:
            rows, header_row = _read_table_rows(self.file_path)
        except Exception as exc:
            messagebox.showerror("无法预览", str(exc), parent=self)
            self.destroy()
            return

        if not rows:
            self.tree.configure(columns=["_empty"])
            self.tree.heading("_empty", text="提示")
            self.tree.column("_empty", width=400, anchor=tk.W)
            self.tree.insert("", tk.END, values=("（该文件为空，暂无数据行）",))
            return

        max_cols = max((len(r) for r in rows), default=1)
        columns = ["_line"] + ["c{0}".format(i) for i in range(max_cols)]
        self.tree.configure(columns=columns)
        self.tree.heading("_line", text="行号")
        self.tree.column("_line", width=55, minwidth=45, anchor=tk.CENTER, stretch=False)

        header_cells = rows[header_row] if header_row is not None and header_row < len(rows) else []
        for idx in range(max_cols):
            col_id = "c{0}".format(idx)
            heading = header_cells[idx] if idx < len(header_cells) and header_cells[idx] else "列 {0}".format(idx + 1)
            self.tree.heading(col_id, text=heading)
            self.tree.column(col_id, width=140, minwidth=80, anchor=tk.W)

        target_iid = None
        for idx, row in enumerate(rows):
            row_num = idx + 1
            padded = list(row) + [""] * (max_cols - len(row))
            values = [row_num] + padded
            tags = ()
            if self.highlight_row == row_num:
                tags = ("target",)
            elif header_row is not None and idx == header_row:
                tags = ("header",)
            iid = self.tree.insert("", tk.END, values=values, tags=tags)
            if self.highlight_row == row_num:
                target_iid = iid

        if target_iid is not None:
            self.tree.selection_set(target_iid)
            self.tree.focus(target_iid)
            self.tree.see(target_iid)


class BackupRestoreDialog(tk.Toplevel):
    """List .time_repair_backups snapshots and allow one-click restoration."""

    def __init__(self, parent, target_path, on_restored=None):
        super().__init__(parent)
        self.target_path = target_path
        self.on_restored = on_restored
        self.backups = []
        self.title("历史备份与一键还原")
        self.geometry("760x420")
        self.minsize(620, 340)
        self.transient(parent)
        self.grab_set()

        self._build_ui()
        self._refresh()

    def _build_ui(self):
        outer = ttk.Frame(self, padding=12)
        outer.pack(fill=tk.BOTH, expand=True)

        ttk.Label(
            outer,
            text="每次执行修复前都会将原始文件完整备份到 .time_repair_backups。选择一次备份即可一键还原：",
        ).pack(anchor=tk.W, pady=(0, 8))

        cols = ("name", "files", "summary", "path")
        self.tree = ttk.Treeview(outer, columns=cols, show="headings", selectmode="browse")
        self.tree.heading("name", text="备份批次")
        self.tree.heading("files", text="备份文件数")
        self.tree.heading("summary", text="修改摘要")
        self.tree.heading("path", text="备份目录")
        self.tree.column("name", width=180, anchor=tk.W)
        self.tree.column("files", width=85, anchor=tk.CENTER)
        self.tree.column("summary", width=180, anchor=tk.W)
        self.tree.column("path", width=260, anchor=tk.W)
        self.tree.pack(fill=tk.BOTH, expand=True)

        self.empty_label_var = tk.StringVar(value="")
        ttk.Label(outer, textvariable=self.empty_label_var, foreground="#666666").pack(anchor=tk.W, pady=(4, 0))

        btns = ttk.Frame(outer, padding=(0, 8, 0, 0))
        btns.pack(fill=tk.X)
        self.restore_btn = ttk.Button(btns, text="还原选中备份", command=self._on_restore)
        self.restore_btn.pack(side=tk.LEFT, padx=(0, 8))
        self.open_dir_btn = ttk.Button(btns, text="打开备份文件夹", command=self._on_open_dir)
        self.open_dir_btn.pack(side=tk.LEFT, padx=(0, 8))
        ttk.Button(btns, text="刷新", command=self._refresh).pack(side=tk.LEFT)
        ttk.Button(btns, text="关闭", command=self.destroy).pack(side=tk.RIGHT)

    def _refresh(self):
        for iid in self.tree.get_children():
            self.tree.delete(iid)
        self.backups = core.list_backups(self.target_path) if self.target_path else []
        for idx, item in enumerate(self.backups):
            rep = item.get("report") or {}
            changes = len(rep.get("changes", []))
            status = rep.get("status", "-")
            if rep:
                summary_txt = "{0} / 改 {1} 格".format(status, changes)
            elif item["name"].startswith("suite_sync_"):
                summary_txt = "Suite 同步备份"
            elif item["name"].startswith("quarantine_"):
                summary_txt = "孤立文件隔离区"
            else:
                summary_txt = "历史备份"
            self.tree.insert(
                "",
                tk.END,
                iid=str(idx),
                values=(item["name"], len(item["files"]), summary_txt, str(item["path"])),
            )
        if self.backups:
            self.tree.selection_set("0")
            self.empty_label_var.set("共找到 {0} 条历史备份记录。".format(len(self.backups)))
            self.restore_btn.configure(state=tk.NORMAL)
            self.open_dir_btn.configure(state=tk.NORMAL)
        else:
            self.empty_label_var.set("当前目录暂无历史备份记录（执行修复或同步操作后会自动创建备份）。")
            self.restore_btn.configure(state=tk.DISABLED)
            self.open_dir_btn.configure(state=tk.DISABLED)

    def _selected_backup(self):
        sel = self.tree.selection()
        if not sel:
            return None
        return self.backups[int(sel[0])]

    def _on_open_dir(self):
        item = self._selected_backup()
        if item is not None:
            open_in_explorer(item["path"])

    def _on_restore(self):
        item = self._selected_backup()
        if item is None:
            messagebox.showinfo("提示", "请先选择一条备份记录。", parent=self)
            return
        confirmed = messagebox.askyesno(
            "确认还原备份",
            "即将使用备份 [{0}] 覆盖还原 {1} 个文件。\n\n是否确认还原？".format(
                item["name"], len(item["files"])
            ),
            parent=self,
        )
        if not confirmed:
            return
        try:
            restored = core.restore_backup(item["path"])
        except Exception as exc:
            messagebox.showerror("还原失败", str(exc), parent=self)
            return
        messagebox.showinfo("还原成功", "已成功还原 {0} 个文件。".format(len(restored)), parent=self)
        if self.on_restored is not None:
            self.on_restored(item["path"], restored)
        self.destroy()
