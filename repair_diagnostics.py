#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Structured diagnostics, context enrichment, and report exporters for RepairPlan."""

import csv
import html
import io
import json
import os
from pathlib import Path

import repair_result_times as core
import repair_suite_sync as suite_sync

GROUP_ERROR = "error"
GROUP_REVERSAL_JUMP = "reversal_jump"
GROUP_LONG_WAIT = "long_wait"
GROUP_MISMATCH = "mismatch"
GROUP_OTHER = "other"

GROUP_LABELS = {
    GROUP_ERROR: "严重错误",
    GROUP_REVERSAL_JUMP: "时间倒序/日期跳变",
    GROUP_LONG_WAIT: "超长等待间隔",
    GROUP_MISMATCH: "Summary与明细不对应",
    GROUP_OTHER: "文件/其他提示",
}

EVENT_TITLES = {
    "invalid_summary_gap": "汇总时间间隔异常",
    "invalid_step_gap": "步骤时间间隔异常",
    "invalid_start": "开始时间无效",
    "summary_duration_mismatch": "汇总耗时与起止不符",
    "duration_inferred": "耗时缺失已内部推算",
    "step_duration_zero": "步骤耗时缺失按0计算",
    "row_skipped": "行时间或耗时无法识别",
    "row_ignored": "行数据无法识别",
    "step_ignored": "步骤开始时间无法识别",
    "footer_row_ignored": "汇总/统计尾行已跳过",
    "first_row_suspect": "首行时间基准疑似异常",
    "story_realigned": "明细首步与汇总开始不一致",
    "summary_end_realigned": "汇总结束与明细末步不一致",
    "story_wait_reconciled": "步骤等待与汇总耗时不一致",
    "story_span_conflict": "步骤耗时与汇总耗时冲突",
    "story_unlinked": "汇总行未找到唯一明细",
    "story_empty": "明细文件无可用步骤",
    "unreferenced_table": "孤立明细（未被汇总引用）",
    "missing_summary": "未找到外部 Summary 汇总表",
    "empty_table": "空表格（仅表头）",
    "unreadable_table": "表格结构解析失败",
    "workbook_skipped": "跳过 Excel 二进制工作簿",
}

LEVEL_LABELS = {
    "error": "错误",
    "warning": "警告",
    "info": "可修复",
    "notice": "提示",
    "ignored": "已保留",
}
NON_MUTATING_INFO_CODES = {
    "unreferenced_table",
    "duration_inferred",
    "step_duration_zero",
    "footer_row_ignored",
}


def rel_display(file_path, root_path):
    """Return path relative to root_path when possible."""
    path = Path(file_path)
    if root_path:
        try:
            return str(path.relative_to(Path(root_path).resolve()))
        except ValueError:
            pass
    return str(path)


def _format_suite_story(detail, fallback_file):
    if not detail:
        return Path(fallback_file).name
    parts = [p for p in (detail.get("suite"), detail.get("story")) if p]
    if detail.get("step"):
        parts.append("Step " + str(detail["step"]))
    return " / ".join(parts) if parts else Path(fallback_file).name


def _build_chain_index(plan):
    """Organize row_details by (file, chain) in row order for prev/next lookup and cascade counts."""
    chains = {}
    for (file_path, row_num), detail in plan.row_details.items():
        key = (file_path, detail.get("chain", ""))
        chains.setdefault(key, []).append((row_num, detail))
    for entries in chains.values():
        entries.sort(key=lambda item: item[0])
    return chains


def _compute_cascade_counts(plan, chains):
    """Estimate how many downstream rows in each chain shifted from each break."""
    cascades = {}
    for (file_path, _chain), entries in chains.items():
        shifted_rows = []
        for row_num, detail in entries:
            old_dt = detail.get("old_start_dt")
            new_dt = detail.get("new_start_dt")
            shifted = old_dt is not None and new_dt is not None and old_dt != new_dt
            shifted_rows.append((row_num, shifted))
        for idx, (row_num, _shifted) in enumerate(shifted_rows):
            count = sum(1 for _, flag in shifted_rows[idx:] if flag)
            cascades[(file_path, row_num)] = count
    return cascades


def _build_row_neighbors(chains):
    """Map (file, row) -> (prev_detail, curr_detail, next_detail)."""
    neighbors = {}
    for (file_path, _chain), entries in chains.items():
        for idx, (row_num, detail) in enumerate(entries):
            prev_detail = entries[idx - 1][1] if idx > 0 else None
            next_detail = entries[idx + 1][1] if idx + 1 < len(entries) else None
            neighbors[(file_path, row_num)] = (prev_detail, detail, next_detail)
    return neighbors


def _classify_event(event):
    code = event["code"]
    if code in ("invalid_summary_gap", "invalid_step_gap"):
        gap_s = float(event.get("old_gap_seconds") or 0)
        days = int(event.get("date_jump_days") or 0)
        if gap_s < 0 or days != 0:
            return GROUP_REVERSAL_JUMP
        return GROUP_LONG_WAIT
    if code in (
        "invalid_start",
        "summary_duration_mismatch",
        "row_skipped",
        "row_ignored",
        "step_ignored",
        "first_row_suspect",
    ):
        return GROUP_REVERSAL_JUMP
    if code in (
        "story_realigned",
        "summary_end_realigned",
        "story_wait_reconciled",
        "story_span_conflict",
        "story_unlinked",
        "story_empty",
        "unreferenced_table",
        "missing_summary",
    ):
        return GROUP_MISMATCH
    return GROUP_OTHER


def _index_suite_context(suite_analysis):
    """Build quick lookup maps from suite_analysis for enriching diagnostics items."""
    missing_by_loc = {}
    mismatch_by_loc = {}
    orphan_by_path = {}
    for s in (suite_analysis or {}).get("suites", []):
        for m in s.get("missing_csvs", []):
            missing_by_loc[(str(m["summary_path"]), m["summary_row"])] = m
        for nm in s.get("name_mismatches", []):
            mismatch_by_loc[(str(nm["summary_path"]), nm["summary_row"])] = nm
        for orph in s.get("orphan_stories", []):
            orphan_by_path[str(Path(orph["path"]).resolve())] = orph
    for orph in (suite_analysis or {}).get("orphan_unscoped", []):
        orphan_by_path[str(Path(orph["path"]).resolve())] = orph
    return missing_by_loc, mismatch_by_loc, orphan_by_path


def _deviation_text(event, suite_ctx=None):
    code = event["code"]
    if code in ("invalid_summary_gap", "invalid_step_gap"):
        gap_s = event.get("old_gap_seconds", "")
        days = int(event.get("date_jump_days") or 0)
        if days:
            return "{0}s ({1:+d}天)".format(gap_s, days)
        return "{0}s".format(gap_s)
    if code == "story_unlinked":
        if suite_ctx:
            missing_by_loc, mismatch_by_loc, _ = suite_ctx
            loc = (event["file"], event.get("row"))
            if loc in mismatch_by_loc:
                return "名称不一致"
            if loc in missing_by_loc:
                return "缺失(可生成)" if missing_by_loc[loc].get("summary_seq_continuous") else "缺失+断号"
        return "缺失/冲突"
    if code == "story_empty":
        return "空明细"
    if code == "unreferenced_table":
        if suite_ctx:
            _, _, orphan_by_path = suite_ctx
            orph = orphan_by_path.get(str(Path(event["file"]).resolve()))
            if orph and orph.get("fills_summary_gap"):
                return "可回填Summary"
        return "孤立CSV"
    if code == "story_realigned":
        return "首步错位"
    if code == "summary_end_realigned":
        return "末步错位"
    if code == "story_wait_reconciled":
        return "间隔微调"
    if code == "story_span_conflict":
        return "耗时冲突"
    if code == "summary_duration_mismatch":
        return "起止!=耗时"
    if code == "missing_summary":
        return "无Summary"
    if code == "first_row_suspect":
        return "首行疑似异常"
    return "-"


def _build_explanation(event, detail, suite_ctx=None):
    code = event["code"]
    candidates = event.get("candidates") or []
    if code in ("invalid_summary_gap", "invalid_step_gap"):
        days = int(event.get("date_jump_days") or 0)
        gap_s = event.get("old_gap_seconds", "")
        if event.get("ignored"):
            return "保留该 {0}s 间隔，不做平移。".format(gap_s)
        if days:
            return (
                "相邻差 {0}s（{1:+d} 天），常见于跨天或单行日期写错。勾选将顺延后续记录；若只改该行日期，可取消勾选跳过。".format(
                    gap_s, days
                )
            )
        if float(gap_s or 0) < 0:
            return "开始时间早于上一行结束时间，勾选修复后将顺延对齐（ExecutionTime 不变）。"
        return "等待 {0}s 超过阈值；如属正常测试等待，可取消勾选或点「保留长等待」。".format(gap_s)
    if code == "story_unlinked":
        if suite_ctx:
            missing_by_loc, mismatch_by_loc, _ = suite_ctx
            loc = (event["file"], event.get("row"))
            if loc in mismatch_by_loc:
                nm = mismatch_by_loc[loc]
                return "Summary 记录「{0}」与磁盘同序号文件「{1}」名称不一致，可在「Suite 序列同步」中选择统一更新。".format(
                    nm["summary_story"], Path(nm["disk_path"]).name
                )
            if loc in missing_by_loc:
                m = missing_by_loc[loc]
                if m.get("summary_seq_continuous"):
                    return "所属 Suite 在 Summary 中序号连续，磁盘缺失此文件，可在「Suite 序列同步」中按 Summary 时间自动生成：{0}".format(
                        Path(m["target_path"]).name
                    )
                gaps = ",".join(str(n).zfill(2) for n in m.get("summary_missing_nums") or [])
                return "磁盘缺失此文件，且所属 Suite 在 Summary 中存在断号（缺 {0}），需在「Suite 序列同步」中由您确认如何处理。".format(gaps or "未知")
        hint = "；相近文件：" + "、".join(candidates) if candidates else ""
        return "Summary 该行未找到唯一对应的内部 CSV{0}。".format(hint)
    if code == "story_realigned":
        return "明细第 1 步与 Summary 开始时间不一致，修复时将整体平移对齐。"
    if code == "summary_end_realigned":
        return "Summary 结束时间与明细末步不一致，修复时按明细末步对齐。"
    if code == "story_wait_reconciled":
        return "明细步骤耗时与 Summary 耗时存在差异，修复时平均调整步骤间等待（ExecutionTime 不变）。"
    if code == "story_span_conflict":
        return "步骤 ExecutionTime 之和与 Summary 耗时冲突，请人工核对耗时。"
    if code == "unreferenced_table":
        if suite_ctx:
            _, _, orphan_by_path = suite_ctx
            orph = orphan_by_path.get(str(Path(event["file"]).resolve()))
            if orph and orph.get("fills_summary_gap"):
                return "该文件属于 Suite {0} 连续序列，Summary 缺少对应记录，可在「Suite 序列同步」中回填到 Summary。".format(
                    orph.get("suite") or ""
                )
        return "未被任何 Summary 引用，不会自动修改；若为多余文件可在「Suite 序列同步」中隔离。"
    if code == "first_row_suspect":
        return "第 1 行与第 2 行相差整天而后续连续，请先核对第 1 行时间是否正确。"
    if detail and detail.get("result"):
        return "{0}（结果：{1}）".format(event["message"], detail["result"])
    return event["message"]


def _detect_suspect_first_rows(plan, chains):
    """Flag chain Row 1 when Row 1->2 jumps by whole day(s) while Row 2->3 is normal."""
    suspects = []
    max_gap = plan.options.max_gap_us
    for (file_path, _chain), entries in chains.items():
        if len(entries) < 3:
            continue
        r1, d1 = entries[0]
        r2, d2 = entries[1]
        r3, d3 = entries[2]
        if not all(d.get("old_start_dt") and d.get("old_end_dt") for d in (d1, d2, d3)):
            continue
        gap12 = core.delta_us(d2["old_start_dt"] - d1["old_end_dt"])
        gap23 = core.delta_us(d3["old_start_dt"] - d2["old_end_dt"])
        days12 = core.detect_date_jump_days(gap12)
        if days12 != 0 and 0 <= gap23 <= max_gap:
            suspects.append({
                "code": "first_row_suspect",
                "level": "warning",
                "file": file_path,
                "row": r1,
                "message": "第 1 行（{0}）与第 2 行（{1}）相差约 {2:+d} 天，而第 2~3 行连续，第 1 行基准时间疑似异常".format(
                    d1.get("old_start_text", ""), d2.get("old_start_text", ""), days12
                ),
            })
    return suspects


def build_diagnostics(plan, missing_summary_notice=False):
    """Build rich diagnostic items, stats, grouped changes, and post-repair verification."""
    report = plan.report()
    root_hint = str(plan.root)
    chains = _build_chain_index(plan)
    cascades = _compute_cascade_counts(plan, chains)
    neighbors = _build_row_neighbors(chains)
    suite_analysis = suite_sync.analyze_suites(plan)
    suite_summary = suite_sync.summarize_suite_analysis(suite_analysis)
    suite_ctx = _index_suite_context(suite_analysis)

    all_events = list(report["events"]) + list(getattr(plan, "ignored_events", []))
    all_events.extend(_detect_suspect_first_rows(plan, chains))

    if missing_summary_notice:
        all_events.insert(0, {
            "code": "missing_summary",
            "level": "warning",
            "file": str(plan.data_root),
            "row": None,
            "message": "所选目录内未找到外部 Summary 汇总表，本次仅检查内部 CSV 的时间连续性，未校验 Summary 与明细对应关系。",
        })

    items = []
    group_counts = {
        GROUP_ERROR: 0,
        GROUP_REVERSAL_JUMP: 0,
        GROUP_LONG_WAIT: 0,
        GROUP_MISMATCH: 0,
        GROUP_OTHER: 0,
    }
    long_wait_values = []

    for err in report["errors"]:
        group_counts[GROUP_ERROR] += 1
        row_num = err["row"]
        ctx = neighbors.get((err["file"], row_num), (None, None, None)) if row_num else (None, None, None)
        items.append({
            "id": len(items) + 1,
            "group": GROUP_ERROR,
            "group_label": GROUP_LABELS[GROUP_ERROR],
            "level": "error",
            "level_label": LEVEL_LABELS["error"],
            "code": "error",
            "title": "严重错误",
            "file": err["file"],
            "rel_file": rel_display(err["file"], root_hint),
            "row": row_num,
            "suite_story": _format_suite_story(ctx[1], err["file"]),
            "deviation": "阻塞",
            "cascade_count": 0,
            "repairable": False,
            "ignored": False,
            "break_key": None,
            "candidates": [],
            "message": err["message"],
            "explanation": err["message"],
            "neighbors": ctx,
        })

    for ev in all_events:
        group = _classify_event(ev)
        group_counts[group] = group_counts.get(group, 0) + 1
        if group == GROUP_LONG_WAIT and ev.get("old_gap_seconds") is not None:
            try:
                long_wait_values.append(float(ev["old_gap_seconds"]))
            except ValueError:
                pass

        file_path = ev["file"]
        row_num = ev["row"]
        ctx = neighbors.get((file_path, row_num), (None, None, None)) if row_num else (None, None, None)
        code = ev["code"]
        repairable = code in ("invalid_summary_gap", "invalid_step_gap") and row_num is not None
        ignored = bool(ev.get("ignored", False))
        raw_level = ev.get("level", "info")
        if ignored:
            level = "ignored"
        elif raw_level == "info" and code in NON_MUTATING_INFO_CODES:
            level = "notice"
        else:
            level = raw_level
        break_key = (str(Path(file_path).resolve()), row_num, code) if repairable else None

        items.append({
            "id": len(items) + 1,
            "group": group,
            "group_label": GROUP_LABELS[group],
            "level": level,
            "level_label": LEVEL_LABELS.get(level, level),
            "code": code,
            "title": EVENT_TITLES.get(code, code),
            "file": file_path,
            "rel_file": rel_display(file_path, root_hint),
            "row": row_num,
            "suite_story": _format_suite_story(ctx[1], file_path),
            "deviation": _deviation_text(ev, suite_ctx),
            "cascade_count": cascades.get((file_path, row_num), 0) if repairable else 0,
            "repairable": repairable,
            "ignored": ignored,
            "break_key": break_key,
            "candidates": ev.get("candidates") or [],
            "message": ev["message"],
            "explanation": _build_explanation(ev, ctx[1], suite_ctx),
            "neighbors": ctx,
        })

    grouped_changes = group_changes_by_file(plan)
    long_wait_stats = {
        "count": len(long_wait_values),
        "min": min(long_wait_values) if long_wait_values else None,
        "max": max(long_wait_values) if long_wait_values else None,
    }
    post_check = verify_planned_result(plan)

    summary = {
        "group_counts": group_counts,
        "warnings": len(report["warnings"]) + (1 if missing_summary_notice else 0),
        "errors": len(report["errors"]),
        "changed_files": len(report["changed_files"]),
        "changed_cells": len(report["changes"]),
        "ignored_count": len(getattr(plan, "ignored_events", [])),
        "long_wait_stats": long_wait_stats,
        "post_check": post_check,
        "suite_analysis": suite_analysis,
        "suite_summary": suite_summary,
    }
    return report, items, grouped_changes, summary


def group_changes_by_file(plan):
    """Group cell changes by file for a clean master-detail change preview."""
    root_hint = str(plan.root)
    grouped = []
    for document in plan.changed_documents():
        rows = []
        for (row_idx, col_idx), new_val in sorted(document.changes.items()):
            rows.append({
                "row": row_idx + 1,
                "column": document.rows[document.header_row][col_idx],
                "old": document.rows[row_idx][col_idx],
                "new": new_val,
            })
        grouped.append({
            "file": str(document.path),
            "rel_file": rel_display(document.path, root_hint),
            "kind": document.kind,
            "encoding": document.encoding,
            "change_count": len(rows),
            "changes": rows,
        })
    return grouped


def verify_planned_result(plan):
    """Check in-memory output chains to confirm planned edits remain continuous."""
    if plan.errors:
        return {"ok": False, "remaining_reversals": 0, "message": "存在严重错误，未通过修复预检"}
    remaining_reversals = 0
    chains = _build_chain_index(plan)
    for (_file_path, _chain), entries in chains.items():
        is_story = bool(entries) and entries[0][1].get("kind") == "story"
        jitter = core.unit_us([d.get("old_start_text", "") for _, d in entries]) if is_story else 0
        for idx in range(1, len(entries)):
            prev_end = entries[idx - 1][1].get("new_end_dt")
            curr_start = entries[idx][1].get("new_start_dt")
            if prev_end is not None and curr_start is not None and core.delta_us(curr_start - prev_end) < -jitter:
                remaining_reversals += 1
    return {
        "ok": remaining_reversals == 0,
        "remaining_reversals": remaining_reversals,
        "message": (
            "内存闭环复检通过：修复后时间链无倒序冲突"
            if remaining_reversals == 0
            else "注意：按当前保留规则，修复后仍有 {0} 处时间倒序（通常为你主动保留了局部异常）".format(remaining_reversals)
        ),
    }


def export_csv_report(path, items):
    """Export all diagnostic items to a UTF-8-BOM CSV file for Excel viewing."""
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(["序号", "问题分类", "级别", "问题类型", "文件", "行号", "Suite/Story", "时间偏差", "牵连行数", "状态", "详细说明", "排查建议"])
    for item in items:
        state = "已保留不改" if item["ignored"] else ("计划修复" if item["repairable"] else "提示/需核对")
        writer.writerow([
            item["id"],
            item["group_label"],
            item["level_label"],
            item["title"],
            item["rel_file"],
            item["row"] if item["row"] is not None else "",
            item["suite_story"],
            item["deviation"],
            item["cascade_count"] or "",
            state,
            item["message"],
            item["explanation"],
        ])
    staged = core.stage_bytes(Path(path), output.getvalue().encode("utf-8-sig"))
    try:
        os.replace(str(staged), str(path))
    finally:
        if staged.exists():
            staged.unlink()


def export_html_report(path, report, items, grouped_changes, summary):
    """Export a standalone styled HTML diagnostic report."""
    inv = report["inventory"]
    counts = summary["group_counts"]
    rows_html = []
    for item in items:
        badge_cls = item["level"]
        rows_html.append(
            "<tr class='{cls}'><td>{id}</td><td>{group}</td><td><span class='badge {cls}'>{lvl}</span></td>"
            "<td>{title}</td><td>{suite}</td><td>{file}</td><td>{row}</td><td>{dev}</td>"
            "<td>{msg}</td><td>{exp}</td></tr>".format(
                cls=html.escape(badge_cls),
                id=item["id"],
                group=html.escape(item["group_label"]),
                lvl=html.escape(item["level_label"]),
                title=html.escape(item["title"]),
                suite=html.escape(item["suite_story"]),
                file=html.escape(item["rel_file"]),
                row=html.escape(str(item["row"] if item["row"] is not None else "-")),
                dev=html.escape(item["deviation"]),
                msg=html.escape(item["message"]),
                exp=html.escape(item["explanation"]),
            )
        )
    changes_html = []
    for f_entry in grouped_changes:
        for ch in f_entry["changes"][:200]:
            changes_html.append(
                "<tr><td>{file}</td><td>{row}</td><td>{col}</td><td>{old}</td><td>{new}</td></tr>".format(
                    file=html.escape(f_entry["rel_file"]),
                    row=ch["row"],
                    col=html.escape(ch["column"]),
                    old=html.escape(ch["old"]),
                    new=html.escape(ch["new"]),
                )
            )
    doc = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>测试报告时间检查诊断报告</title>
<style>
body{{font-family:"Microsoft YaHei UI",sans-serif;margin:24px;color:#222;background:#f8f9fb;}}
h1,h2{{margin:0 0 12px 0;}}
.cards{{display:flex;gap:12px;flex-wrap:wrap;margin:16px 0;}}
.card{{background:#fff;border:1px solid #dce1e8;border-radius:8px;padding:12px 16px;min-width:160px;}}
.card b{{display:block;font-size:20px;margin-top:4px;}}
table{{width:100%;border-collapse:collapse;background:#fff;margin-top:10px;font-size:13px;}}
th,td{{border:1px solid #e2e6ec;padding:6px 8px;text-align:left;vertical-align:top;}}
th{{background:#eef2f7;}}
.badge{{padding:2px 6px;border-radius:4px;font-size:12px;font-weight:bold;}}
.badge.error{{background:#fde8e8;color:#b00020;}}
.badge.warning{{background:#fff3cd;color:#8a5300;}}
.badge.info{{background:#e8f5e9;color:#1b5e20;}}
.badge.notice{{background:#e3f2fd;color:#1565c0;}}
.badge.ignored{{background:#eceff1;color:#546e7a;}}
</style></head><body>
<h1>测试报告时间检查诊断报告</h1>
<p>检查目标：<code>{target}</code> | 扫描 {files} 个文件 / {csv_files} 张表（Summary {srows} 条，Story {sfiles} 份/{strows} 步）</p>
<div class="cards">
  <div class="card">严重错误<b>{c_err}</b></div>
  <div class="card">时间倒序/日期跳变<b>{c_rev}</b></div>
  <div class="card">超长等待间隔<b>{c_wait}</b></div>
  <div class="card">Summary与明细不对应<b>{c_mis}</b></div>
  <div class="card">计划修改文件 / 单元格<b>{cf} / {cc}</b></div>
</div>
<h2>问题诊断明细（共 {icount} 条）</h2>
<table><thead><tr><th>#</th><th>分类</th><th>级别</th><th>问题类型</th><th>Suite/Story</th><th>文件</th><th>行号</th><th>偏差</th><th>说明</th><th>原因与建议</th></tr></thead>
<tbody>{rows}</tbody></table>
<h2>计划变更预览（前 200 条展示，完整明细见 JSON）</h2>
<table><thead><tr><th>文件</th><th>行号</th><th>列名</th><th>原值</th><th>修复后</th></tr></thead>
<tbody>{changes}</tbody></table>
</body></html>""".format(
        target=html.escape(report["result_path"]),
        files=inv["files"],
        csv_files=inv["csv_files"],
        srows=inv["summary_rows"],
        sfiles=inv["story_files"],
        strows=inv["story_rows"],
        c_err=counts[GROUP_ERROR],
        c_rev=counts[GROUP_REVERSAL_JUMP],
        c_wait=counts[GROUP_LONG_WAIT],
        c_mis=counts[GROUP_MISMATCH],
        cf=summary["changed_files"],
        cc=summary["changed_cells"],
        icount=len(items),
        rows="\n".join(rows_html) or "<tr><td colspan='10'>未发现异常</td></tr>",
        changes="\n".join(changes_html) or "<tr><td colspan='5'>无计划修改</td></tr>",
    )
    staged = core.stage_bytes(Path(path), doc.encode("utf-8"))
    try:
        os.replace(str(staged), str(path))
    finally:
        if staged.exists():
            staged.unlink()


def export_json_report(path, report):
    core.write_json(path, report)
