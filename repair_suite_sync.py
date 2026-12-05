#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Suite sequence analysis, missing Story CSV generation, Summary row backfilling, and mismatch fixes."""

import csv
import io
import os
import posixpath
import re
import shutil
import uuid
from datetime import datetime
from pathlib import Path

import repair_result_times as core

SEQ_RE = re.compile(r"^(\d+)[_-](.+)$")


def parse_seq_name(name):
    """Extract (seq_int, raw_prefix, remainder) from names like '01_C-2-5' or '08_Close.csv'."""
    stem = Path(name).stem if "." in name else name
    match = SEQ_RE.match(stem.strip())
    if not match:
        return None, "", stem.strip()
    return int(match.group(1)), match.group(1), match.group(2)


def _format_seq_range(seqs):
    if not seqs:
        return "-", []
    ordered = sorted(set(seqs))
    lo, hi = ordered[0], ordered[-1]
    missing = [n for n in range(lo, hi + 1) if n not in ordered]
    width = max(2, len(str(hi)))
    rng = "{0}~{1}".format(str(lo).zfill(width), str(hi).zfill(width))
    if missing:
        rng += " (缺 {0})".format(",".join(str(n).zfill(width) for n in missing))
    return rng, missing


def format_duration_like(duration_us, template):
    """Format duration_us following the template style ('00:05.8', '0:00:18', or '5.8')."""
    clean = core._normalize_time_text(template or "")
    parts = clean.split(":")
    whole_us = max(0, int(duration_us))
    if len(parts) == 2:
        frac_digits = core.fraction_digits(parts[1])
        dec_sep = "," if "," in parts[1] and "." not in parts[1] else "."
        scale = 10 ** (6 - frac_digits)
        rounded_units = (whole_us + scale // 2) // scale
        unit_per_min = 60 * (10 ** frac_digits)
        mins, rem_units = divmod(rounded_units, unit_per_min)
        sec_int, frac_val = divmod(rem_units, 10 ** frac_digits)
        min_width = len(parts[0])
        sec_width = len(re.split(r"[.,]", parts[1], maxsplit=1)[0])
        if frac_digits > 0:
            return "{0}:{1}{2}{3}".format(
                str(mins).zfill(min_width),
                str(sec_int).zfill(sec_width),
                dec_sep,
                str(frac_val).zfill(frac_digits),
            )
        return "{0}:{1}".format(str(mins).zfill(min_width), str(sec_int).zfill(sec_width))
    if len(parts) == 3:
        frac_digits = core.fraction_digits(parts[2])
        dec_sep = "," if "," in parts[2] and "." not in parts[2] else "."
        scale = 10 ** (6 - frac_digits)
        rounded_units = (whole_us + scale // 2) // scale
        unit_per_sec = 10 ** frac_digits
        total_sec, frac_val = divmod(rounded_units, unit_per_sec)
        hours, rem_sec = divmod(total_sec, 3600)
        mins, secs = divmod(rem_sec, 60)
        hour_width = len(parts[0])
        min_width = len(parts[1])
        sec_width = len(re.split(r"[.,]", parts[2], maxsplit=1)[0])
        if frac_digits > 0:
            return "{0}:{1}:{2}{3}{4}".format(
                str(hours).zfill(hour_width),
                str(mins).zfill(min_width),
                str(secs).zfill(sec_width),
                dec_sep,
                str(frac_val).zfill(frac_digits),
            )
        return "{0}:{1}:{2}".format(
            str(hours).zfill(hour_width),
            str(mins).zfill(min_width),
            str(secs).zfill(sec_width),
        )
    return core.us_text(whole_us)


def _infer_target_story_path(plan, summary_doc, row_idx, suite_dir, sum_dir=None, scenario_bases=None):
    report = summary_doc.value(row_idx, "report").strip()
    story = summary_doc.value(row_idx, "story").strip()
    suite = summary_doc.value(row_idx, "suite").strip()
    scenario = summary_doc.value(row_idx, "scenario").strip()
    device = summary_doc.value(row_idx, "device").strip()

    filename = posixpath.basename(report.replace("\\", "/")) if report else ""
    if not filename:
        filename = (story or "story_{0}".format(row_idx + 1)) + ".csv"
    elif "." not in filename:
        filename += ".csv"

    if suite_dir is not None:
        return suite_dir / filename

    if scenario_bases and scenario and scenario.casefold() in scenario_bases and suite:
        return scenario_bases[scenario.casefold()] / suite / filename

    base_root = sum_dir if sum_dir is not None else plan.data_root
    if report:
        norm = core.normalized_path(report)
        if not norm.startswith("/") and not re.match(r"^[a-z]:/", norm):
            parts = [p for p in report.replace("\\", "/").split("/") if p and p != "."]
            if device and parts and parts[0].casefold() == device.casefold():
                parts = parts[1:]
            if parts:
                # If sibling data lives in a "result" subfolder under base_root, place new paths inside it.
                if (base_root / "result").is_dir() and parts[0].casefold() != "result" and not (base_root / parts[0]).exists():
                    return (base_root / "result").joinpath(*parts)
                return base_root.joinpath(*parts)

    rel_parts = [p for p in (scenario, suite) if p]
    if rel_parts:
        if (base_root / "result").is_dir() and not (base_root / rel_parts[0]).exists():
            return (base_root / "result").joinpath(*rel_parts, filename)
        return base_root.joinpath(*rel_parts, filename)
    return base_root / filename


def _inspect_orphan_story(plan, path, date_hint=None):
    """Read an unreferenced Story CSV and inspect its internal continuity and total span."""
    doc = plan.documents[path]
    steps = plan.read_rows(doc, date_hint)
    valid_steps = [s for s in steps if s["start"] is not None]
    if not valid_steps:
        return {
            "path": path,
            "steps_count": 0,
            "first_start": None,
            "last_end": None,
            "first_start_text": "",
            "last_end_text": "",
            "duration_us": 0,
            "result": "OK",
            "internal_issues": 0,
        }
    unit = core.unit_us([s["start_text"] for s in valid_steps])
    issues = 0
    for prev_s, curr_s in zip(valid_steps, valid_steps[1:]):
        prev_end = core.add_us(prev_s["start"], prev_s["duration"] or 0)
        gap = core.delta_us(curr_s["start"] - prev_end)
        if gap < -unit or gap > plan.options.max_gap_us:
            issues += 1
    first_dt = valid_steps[0]["start"]
    last_step = valid_steps[-1]
    last_dt = last_step["end"] or core.add_us(last_step["start"], last_step["duration"] or 0)
    total_dur = max(0, core.delta_us(last_dt - first_dt))
    results = [doc.value(s["row"], "result").strip() for s in valid_steps if doc.value(s["row"], "result").strip()]
    final_res = "NG" if any(r.upper() in ("NG", "FAIL", "ERROR") for r in results) else (results[0] if results else "OK")
    return {
        "path": path,
        "steps_count": len(valid_steps),
        "first_start": first_dt,
        "last_end": last_dt,
        "first_start_text": valid_steps[0]["start_text"].strip(),
        "last_end_text": (last_step["end_text"] or last_step["start_text"]).strip(),
        "duration_us": total_dur,
        "result": final_res,
        "internal_issues": issues,
    }


def _is_summary_footer(doc, row_idx):
    raw_cells = [cell.strip().casefold() for cell in doc.rows[row_idx]]
    if any(cell in core.TOTAL_ROW_LABELS for cell in raw_cells):
        return True
    return (
        not doc.value(row_idx, "story").strip()
        and not doc.value(row_idx, "report").strip()
        and not doc.value(row_idx, "suite").strip()
    )


def _format_seq_list(nums, width=2):
    return ",".join(str(n).zfill(width) for n in sorted(nums))


def analyze_suites(plan):
    """Analyze Suite numbering continuity and Summary-vs-disk Story completeness."""
    linked_summaries = [
        p for p in plan.summary_paths
        if {"report", "story"}.intersection(plan.documents[p].columns)
    ]
    if not linked_summaries:
        return {"suites": [], "orphan_unscoped": []}

    owner_to_story = {owner: story_path for story_path, owner in plan.story_owners.items()}
    unreferenced = [
        p for p, doc in plan.documents.items()
        if p not in plan.used_paths and doc.kind == "story"
    ]
    used_orphans = set()
    summary_dirs = sorted(
        [(p, p.parent.resolve()) for p in linked_summaries],
        key=lambda item: len(item[1].parts),
        reverse=True,
    )

    suites_result = []
    for sum_path in linked_summaries:
        sum_doc = plan.documents[sum_path]
        sum_dir = sum_path.parent.resolve()
        try:
            sum_rel_dir = str(sum_dir.relative_to(plan.root.resolve()))
        except ValueError:
            sum_rel_dir = sum_dir.name
        if sum_rel_dir == ".":
            sum_rel_dir = ""

        # Learn scenario -> parent directory mapping from linked siblings of this Summary.
        scenario_bases = {}
        grouped_rows = {}
        for row_idx in sum_doc.data_rows():
            if _is_summary_footer(sum_doc, row_idx):
                continue
            story_name = sum_doc.value(row_idx, "story").strip()
            suite_name = sum_doc.value(row_idx, "suite").strip() or "(未分组)"
            if not story_name and not sum_doc.value(row_idx, "report").strip():
                continue
            grouped_rows.setdefault(suite_name, []).append(row_idx)
            linked = owner_to_story.get((sum_path, row_idx))
            scen = sum_doc.value(row_idx, "scenario").strip().casefold()
            if linked is not None and scen and scen not in scenario_bases:
                scenario_bases[scen] = linked.parent.parent

        for suite_name, row_indices in grouped_rows.items():
            summary_seqs = []
            linked_paths = []
            missing_rows = []
            date_hint = None

            for row_idx in row_indices:
                story_name = sum_doc.value(row_idx, "story").strip()
                report_val = sum_doc.value(row_idx, "report").strip()
                seq, _, _ = parse_seq_name(story_name or posixpath.basename(report_val.replace("\\", "/")))
                if seq is not None:
                    summary_seqs.append(seq)
                detail_ctx = plan.row_details.get((str(sum_path), row_idx + 1), {})
                if detail_ctx.get("old_start_dt") is not None:
                    date_hint = detail_ctx["old_start_dt"]
                elif detail_ctx.get("new_start_dt") is not None:
                    date_hint = detail_ctx["new_start_dt"]

                linked = owner_to_story.get((sum_path, row_idx))
                if linked is not None:
                    linked_paths.append((seq, linked))
                else:
                    missing_rows.append((row_idx, seq, story_name, report_val, detail_ctx))

            # Infer suite_dir from linked siblings or matching unreferenced folder under sum_dir
            suite_dir = linked_paths[0][1].parent if linked_paths else None
            if suite_dir is None:
                for cand in unreferenced:
                    if cand.parent.name.casefold() == suite_name.casefold() and (
                        len(linked_summaries) == 1 or core.within_root(cand, sum_dir)
                    ):
                        suite_dir = cand.parent
                        break

            # Collect unreferenced orphan CSVs sitting inside this suite_dir
            suite_orphans = []
            if suite_dir is not None:
                for cand in unreferenced:
                    if cand.parent.resolve() == suite_dir.resolve():
                        suite_orphans.append(cand)
                        used_orphans.add(cand)

            # Build disk sequence list
            disk_items = [(seq, p) for seq, p in linked_paths]
            orphan_by_seq = {}
            for orph in suite_orphans:
                oseq, _, _ = parse_seq_name(orph.name)
                disk_items.append((oseq, orph))
                if oseq is not None:
                    orphan_by_seq.setdefault(oseq, []).append(orph)

            disk_seqs = [seq for seq, _ in disk_items if seq is not None]
            sum_range, sum_missing_nums = _format_seq_range(summary_seqs)
            disk_range, disk_missing_nums = _format_seq_range(disk_seqs)
            sum_continuous = bool(summary_seqs) and len(sum_missing_nums) == 0
            disk_continuous = bool(disk_seqs) and len(disk_missing_nums) == 0

            # Pair same-sequence missing_rows with orphan CSVs -> name_mismatch!
            name_mismatches = []
            missing_csvs = []
            paired_orphans = set()
            mismatch_seqs = set()
            for row_idx, seq, story_name, report_val, detail_ctx in missing_rows:
                if seq is not None and orphan_by_seq.get(seq):
                    cand_path = orphan_by_seq[seq][0]
                    if cand_path not in paired_orphans:
                        paired_orphans.add(cand_path)
                        mismatch_seqs.add(seq)
                        name_mismatches.append({
                            "summary_path": sum_path,
                            "summary_row": row_idx + 1,
                            "suite": suite_name,
                            "seq": seq,
                            "summary_story": story_name,
                            "summary_report": report_val,
                            "disk_path": cand_path,
                        })
                        continue
                target_path = _infer_target_story_path(
                    plan, sum_doc, row_idx, suite_dir, sum_dir=sum_dir, scenario_bases=scenario_bases
                )
                inferred_dir = suite_dir or target_path.parent
                missing_csvs.append({
                    "summary_path": sum_path,
                    "summary_row": row_idx + 1,
                    "suite": suite_name,
                    "seq": seq,
                    "story_name": story_name,
                    "target_path": target_path,
                    "summary_seq_continuous": sum_continuous,
                    "summary_missing_nums": list(sum_missing_nums),
                    "start_dt": detail_ctx.get("old_start_dt") or detail_ctx.get("new_start_dt"),
                    "planned_start_dt": detail_ctx.get("new_start_dt"),
                    "end_dt": detail_ctx.get("old_end_dt"),
                    "duration_us": detail_ctx.get("duration_us") or 0,
                    "result": detail_ctx.get("result") or "OK",
                    "suite_dir": inferred_dir,
                })

            orphan_stories = []
            for orph in suite_orphans:
                if orph in paired_orphans:
                    continue
                oseq, _, _ = parse_seq_name(orph.name)
                insp = _inspect_orphan_story(plan, orph, date_hint=date_hint)
                fills_gap = (
                    oseq is not None
                    and oseq not in summary_seqs
                    and oseq not in mismatch_seqs
                    and (oseq in sum_missing_nums or disk_continuous)
                )
                insp.update({
                    "summary_path": sum_path,
                    "suite": suite_name,
                    "seq": oseq,
                    "fills_summary_gap": fills_gap,
                    "disk_seq_continuous": disk_continuous,
                    "suite_dir": suite_dir,
                })
                orphan_stories.append(insp)

            backfill_seqs = [o["seq"] for o in orphan_stories if o.get("fills_summary_gap") and o.get("seq") is not None]
            extra_orphans = [o for o in orphan_stories if not o.get("fills_summary_gap")]
            issues_flags = []
            if missing_csvs:
                mode_hint = "可生成" if sum_continuous else "Summary断号需确认"
                issues_flags.append("缺{0}个CSV({1})".format(len(missing_csvs), mode_hint))
            if name_mismatches:
                issues_flags.append("{0}处名称不一致".format(len(name_mismatches)))
            if backfill_seqs:
                issues_flags.append("Summary缺{0}(可回填)".format(_format_seq_list(backfill_seqs)))
            if extra_orphans:
                issues_flags.append("{0}个多余CSV".format(len(extra_orphans)))
            if sum_missing_nums and not backfill_seqs and not missing_csvs:
                issues_flags.append("Summary断号(缺{0})".format(_format_seq_list(sum_missing_nums)))

            display_suite = "{0} / {1}".format(sum_rel_dir, suite_name) if (len(linked_summaries) > 1 and sum_rel_dir) else suite_name
            suites_result.append({
                "summary_path": sum_path,
                "summary_rel": str(sum_path.relative_to(plan.root.resolve())) if core.within_root(sum_path, plan.root) else sum_path.name,
                "suite": suite_name,
                "display_suite": display_suite,
                "suite_dir": suite_dir,
                "summary_count": len(row_indices),
                "disk_count": len(disk_items),
                "summary_seq_range": sum_range,
                "disk_seq_range": disk_range,
                "summary_continuous": sum_continuous,
                "disk_continuous": disk_continuous,
                "summary_missing_nums": sum_missing_nums,
                "disk_missing_nums": disk_missing_nums,
                "missing_csvs": missing_csvs,
                "name_mismatches": name_mismatches,
                "orphan_stories": orphan_stories,
                "status": "完整对应" if not issues_flags else " / ".join(issues_flags),
            })

    # Any remaining unreferenced CSVs not inside a matched Suite dir
    orphan_unscoped = []
    for cand in unreferenced:
        if cand in used_orphans:
            continue
        owner_sum = linked_summaries[0]
        for s_path, s_dir in summary_dirs:
            if core.within_root(cand, s_dir):
                owner_sum = s_path
                break
        oseq, _, _ = parse_seq_name(cand.name)
        insp = _inspect_orphan_story(plan, cand)
        insp.update({
            "summary_path": owner_sum,
            "suite": cand.parent.name,
            "seq": oseq,
            "fills_summary_gap": False,
            "disk_seq_continuous": False,
            "suite_dir": cand.parent,
        })
        orphan_unscoped.append(insp)

    return {"suites": suites_result, "orphan_unscoped": orphan_unscoped}


def summarize_suite_analysis(suite_analysis):
    """Return high-level counts across analyzed suites."""
    suites = (suite_analysis or {}).get("suites", [])
    orphan_unscoped = (suite_analysis or {}).get("orphan_unscoped", [])
    safe_missing = 0
    disc_missing = 0
    backfill = 0
    extra = len(orphan_unscoped)
    mismatches = 0
    issue_suites = 0
    for s in suites:
        if s["status"] != "完整对应":
            issue_suites += 1
        for m in s.get("missing_csvs", []):
            if m.get("summary_seq_continuous"):
                safe_missing += 1
            else:
                disc_missing += 1
        mismatches += len(s.get("name_mismatches", []))
        for o in s.get("orphan_stories", []):
            if o.get("fills_summary_gap"):
                backfill += 1
            else:
                extra += 1
    return {
        "total_suites": len(suites),
        "issue_suites": issue_suites,
        "safe_missing_csvs": safe_missing,
        "discontinuous_missing_csvs": disc_missing,
        "backfill_orphans": backfill,
        "extra_orphans": extra,
        "name_mismatches": mismatches,
    }


def _find_template_story_doc(plan, summary_path, suite_dir):
    for p, doc in plan.documents.items():
        if doc.kind == "story" and suite_dir is not None and p.parent.resolve() == suite_dir.resolve():
            return doc
    sum_dir = summary_path.parent.resolve()
    for p, doc in plan.documents.items():
        if doc.kind == "story" and core.within_root(p, sum_dir):
            return doc
    for p, doc in plan.documents.items():
        if doc.kind == "story":
            return doc
    return None


def _sample_row_templates(doc):
    start_tpl, end_tpl, dur_tpl = "46:40.0", "46:45.0", "00:05.0"
    sample_row = None
    for r_idx in doc.data_rows():
        sample_row = list(doc.rows[r_idx])
        st = doc.value(r_idx, "start").strip()
        et = doc.value(r_idx, "end").strip()
        dt = doc.value(r_idx, "duration").strip()
        if st:
            start_tpl = st
        if et:
            end_tpl = et
        if dt:
            dur_tpl = dt
        break
    return start_tpl, end_tpl, dur_tpl, sample_row


def _ensure_unchanged(path, doc):
    """Refuse to overwrite a CSV if it was externally modified after the last scan."""
    p = Path(path)
    if p.exists() and p.read_bytes() != doc.original_bytes:
        raise core.RepairError("检查后文件被其他程序修改，请重新点击「开始检查」后再试：{0}".format(p))


def _ensure_writable(path):
    """Fail cleanly with a clear error if an existing CSV is locked (e.g. by Excel)."""
    p = Path(path)
    if p.exists():
        try:
            with p.open("r+b"):
                pass
        except OSError as exc:
            raise core.RepairError("文件正被其他程序占用（如 Excel），请关闭后再试：{0}".format(p)) from exc


def _replace_report_filename(old_rep, new_filename, fallback_parts=()):
    clean = (old_rep or "").strip()
    if clean:
        sep = "\\" if "\\" in clean or "/" not in clean else "/"
        parent = clean.rsplit(sep, 1)[0] if sep in clean else ""
        return (parent + sep + new_filename) if parent else new_filename
    parts = [p for p in fallback_parts if p]
    return "\\".join(parts) if parts else new_filename


def generate_missing_story_csvs(plan, items):
    """Generate missing Story CSV files aligned with Summary timestamps and sibling templates."""
    created = []
    for item in items:
        target = Path(item["target_path"])
        if target.exists():
            raise core.RepairError("目标文件已存在，跳过生成：{0}".format(target))
        if not core.within_root(target, plan.root):
            raise core.RepairError("生成路径超出了报告根目录：{0}".format(target))

        tpl_doc = _find_template_story_doc(plan, item["summary_path"], item.get("suite_dir"))
        start_dt = item.get("start_dt") or item.get("planned_start_dt") or datetime(2026, 1, 1, 0, 0, 0)
        duration_us = item.get("duration_us") or 0
        old_end_dt = item.get("end_dt")

        if tpl_doc is not None:
            encoding, bom, delimiter = tpl_doc.encoding, tpl_doc.bom, tpl_doc.delimiter
            newline = "\r\n" if "\r\n" in tpl_doc.text else "\n"
            header = list(tpl_doc.rows[tpl_doc.header_row])
            cols = tpl_doc.columns
            start_tpl, end_tpl, dur_tpl, sample = _sample_row_templates(tpl_doc)
            row = ["-" if c else "-" for c in header] if not (sample and len(sample) == len(header)) else list(sample)
            # Clear copied command/description specifics so unrelated sibling details are not duplicated.
            known_time_cols = set(cols.values())
            for c_idx in range(len(header)):
                if c_idx not in known_time_cols:
                    row[c_idx] = "-"
        else:
            encoding, bom, delimiter, newline = "utf-8", b"\xef\xbb\xbf", ",", "\r\n"
            header = ["Step", "Result", "StartTime", "ExecutionTime", "Command", "Parameter", "Description"]
            cols = {"step": 0, "result": 1, "start": 2, "duration": 3}
            start_tpl, end_tpl, dur_tpl = "46:40.0", "46:45.0", "00:05.0"
            row = ["1", "OK", "", "", "Wait", "0", "Auto-generated missing step"]

        # Preserve integer-second truncation consistency with Summary CompletedTime.
        if old_end_dt is not None and core.fraction_digits(start_tpl) > 0:
            span_us = core.delta_us(old_end_dt - start_dt)
            if core.SECOND_US <= span_us - duration_us < 2 * core.SECOND_US:
                start_dt = core.add_us(start_dt, 500_000)
        end_dt = core.add_us(start_dt, duration_us)

        if "step" in cols:
            row[cols["step"]] = "1"
        if "result" in cols:
            row[cols["result"]] = item.get("result") or "OK"
        if "start" in cols:
            row[cols["start"]] = core.render_time(start_dt, start_tpl)
        if "end" in cols:
            row[cols["end"]] = core.render_time(end_dt, end_tpl, start_tpl)
        if "duration" in cols:
            row[cols["duration"]] = format_duration_like(duration_us, dur_tpl)

        buf = io.StringIO(newline="")
        writer = csv.writer(buf, delimiter=delimiter, lineterminator=newline)
        writer.writerow(header)
        writer.writerow(row)
        data = bom + buf.getvalue().encode(encoding)

        target.parent.mkdir(parents=True, exist_ok=True)
        staged = core.stage_bytes(target, data)
        try:
            os.replace(str(staged), str(target))
        finally:
            if staged.exists():
                staged.unlink()
        created.append(target)
    return created


def _backup_single_file(plan, src_path):
    backup_root = plan.data_root / core.BACKUP_DIR / (
        "suite_sync_" + datetime.now().strftime("%Y%m%d_%H%M%S_") + uuid.uuid4().hex[:6]
    )
    rel = src_path.resolve().relative_to(plan.root.resolve())
    dst = backup_root / rel
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(str(src_path), str(dst))
    return backup_root


def _update_summary_story_counter(rows, header_row, cols):
    """Sync 'Story/OK,X/Y' and 'Suite/OK,A/B' metadata counters with actual Summary data rows if present."""
    result_col = cols.get("result")
    suite_col = cols.get("suite")
    total_cnt = 0
    ok_cnt = 0
    suite_has_ng = {}
    for r_idx in range(header_row + 1, len(rows)):
        row = rows[r_idx]
        if not any(c.strip() for c in row):
            continue
        raw_lower = [c.strip().casefold() for c in row]
        if any(c in core.TOTAL_ROW_LABELS for c in raw_lower):
            continue
        story_val = row[cols["story"]].strip() if "story" in cols and cols["story"] < len(row) else ""
        rep_val = row[cols["report"]].strip() if "report" in cols and cols["report"] < len(row) else ""
        if not story_val and not rep_val:
            continue
        total_cnt += 1
        res_val = row[result_col].strip().upper() if result_col is not None and result_col < len(row) else ""
        if res_val == "OK":
            ok_cnt += 1
        if suite_col is not None and suite_col < len(row):
            suite_val = row[suite_col].strip()
            if suite_val:
                is_fail = res_val in ("NG", "FAIL", "FAILED", "ERROR")
                suite_has_ng[suite_val] = suite_has_ng.get(suite_val, False) or is_fail

    suite_total = len(suite_has_ng)
    suite_ok = sum(1 for failed in suite_has_ng.values() if not failed)

    for idx in range(header_row):
        row = rows[idx]
        for c_idx, cell in enumerate(row):
            label = cell.strip().casefold()
            if label == "story/ok" and c_idx + 1 < len(row):
                if re.fullmatch(r"\d+\s*/\s*\d+", row[c_idx + 1].strip()):
                    row[c_idx + 1] = "{0}/{1}".format(ok_cnt, total_cnt)
            elif label == "suite/ok" and c_idx + 1 < len(row) and suite_total > 0:
                if re.fullmatch(r"\d+\s*/\s*\d+", row[c_idx + 1].strip()):
                    row[c_idx + 1] = "{0}/{1}".format(suite_ok, suite_total)


def insert_summary_rows_from_orphans(plan, orphan_items):
    """Insert missing Summary rows inferred from orphan Story CSVs in sequence order."""
    by_summary = {}
    for item in orphan_items:
        by_summary.setdefault(item["summary_path"], []).append(item)

    for sum_path in by_summary:
        _ensure_writable(sum_path)
        _ensure_unchanged(sum_path, plan.documents[sum_path])

    inserted_total = 0
    backups = []
    for sum_path, items in by_summary.items():
        doc = plan.documents[sum_path]
        backup_dir = _backup_single_file(plan, sum_path)
        backups.append(backup_dir)

        rows = [list(r) for r in doc.rows]
        cols = doc.columns
        newline = "\r\n" if "\r\n" in doc.text else "\n"

        # Find templates from existing Summary data rows
        start_tpl, end_tpl, dur_tpl = "2026/11/13_00:00:00", "2026/11/13_00:00:00", "0:00:00"
        sample_data_row = None
        for r_idx in doc.data_rows():
            sample_data_row = list(rows[r_idx])
            if doc.value(r_idx, "start").strip():
                start_tpl = doc.value(r_idx, "start").strip()
            if doc.value(r_idx, "end").strip():
                end_tpl = doc.value(r_idx, "end").strip()
            if doc.value(r_idx, "duration").strip():
                dur_tpl = doc.value(r_idx, "duration").strip()
            break

        for item in sorted(items, key=lambda it: (it["suite"], it["seq"] if it["seq"] is not None else 999999)):
            suite_name = item["suite"]
            seq = item.get("seq")
            # Default insertion point: right after last non-footer row (before any trailing blank/Total row)
            insert_at = doc.header_row + 1
            for r_idx in range(len(rows) - 1, doc.header_row, -1):
                if any(c.strip() for c in rows[r_idx]) and not any(
                    c.strip().casefold() in core.TOTAL_ROW_LABELS for c in rows[r_idx]
                ):
                    insert_at = r_idx + 1
                    break

            suite_rows = [
                r_idx for r_idx in range(doc.header_row + 1, len(rows))
                if "suite" in cols and cols["suite"] < len(rows[r_idx])
                and rows[r_idx][cols["suite"]].strip() == suite_name
            ]
            ref_row = list(rows[suite_rows[0]]) if suite_rows else (
                list(sample_data_row) if sample_data_row else [""] * len(rows[doc.header_row])
            )
            if suite_rows:
                insert_at = suite_rows[-1] + 1
                if seq is not None:
                    for r_idx in suite_rows:
                        existing_story = rows[r_idx][cols["story"]].strip() if "story" in cols else ""
                        eseq, _, _ = parse_seq_name(existing_story)
                        if eseq is not None and eseq > seq:
                            insert_at = r_idx
                            break

            # Infer date_hint from neighboring Summary rows
            date_hint = None
            for probe in range(min(insert_at, len(rows) - 1), doc.header_row, -1):
                if "start" in cols and cols["start"] < len(rows[probe]):
                    try:
                        date_hint = core.parse_timestamp(rows[probe][cols["start"]])
                        break
                    except core.RepairError:
                        pass
            insp = _inspect_orphan_story(plan, item["path"], date_hint=date_hint)
            first_dt = insp["first_start"] or date_hint or datetime(2026, 1, 1, 0, 0, 0)
            last_dt = insp["last_end"] or core.add_us(first_dt, insp["duration_us"])

            new_row = list(ref_row)
            story_stem = item["path"].stem
            if "result" in cols:
                new_row[cols["result"]] = insp["result"]
            if "suite" in cols:
                new_row[cols["suite"]] = suite_name
            if "story" in cols:
                new_row[cols["story"]] = story_stem
            if "start" in cols:
                new_row[cols["start"]] = core.render_time(core.floor_time(first_dt, core.SECOND_US), start_tpl)
            if "end" in cols:
                new_row[cols["end"]] = core.render_time(core.floor_time(last_dt, core.SECOND_US), end_tpl, start_tpl)
            if "duration" in cols:
                dur_unit = core.unit_us([dur_tpl])
                floored_dur = insp["duration_us"] - (insp["duration_us"] % dur_unit)
                new_row[cols["duration"]] = format_duration_like(floored_dur, dur_tpl)
            if "report" in cols:
                dev = new_row[cols["device"]].strip() if "device" in cols else ""
                scen = new_row[cols["scenario"]].strip() if "scenario" in cols else ""
                old_rep = new_row[cols["report"]] if suite_rows else ""
                new_row[cols["report"]] = _replace_report_filename(
                    old_rep, item["path"].name, fallback_parts=(".", dev, scen, suite_name, item["path"].name)
                )

            rows.insert(insert_at, new_row)
            inserted_total += 1

        _update_summary_story_counter(rows, doc.header_row, cols)

        buf = io.StringIO(newline="")
        csv.writer(buf, delimiter=doc.delimiter, lineterminator=newline).writerows(rows)
        data = doc.bom + buf.getvalue().encode(doc.encoding)
        staged = core.stage_bytes(sum_path, data)
        try:
            os.replace(str(staged), str(sum_path))
        finally:
            if staged.exists():
                staged.unlink()
        doc.rows = rows
        doc.original_bytes = data

    return inserted_total, backups


def resolve_name_mismatches(plan, mismatches, mode="update_summary"):
    """Resolve one or more same-sequence filename mismatches atomically per file."""
    if not mismatches:
        return [], []
    if mode == "rename_csv":
        planned = []
        target_set = set()
        for mismatch in mismatches:
            disk_path = Path(mismatch["disk_path"])
            _ensure_writable(disk_path)
            target_name = mismatch["summary_story"]
            if "." not in target_name:
                target_name += disk_path.suffix
            new_path = disk_path.parent / target_name
            norm_key = str(new_path.resolve()).casefold()
            if new_path.exists() or norm_key in target_set:
                raise core.RepairError("目标文件名已存在或发生重名冲突：{0}".format(new_path))
            target_set.add(norm_key)
            planned.append((disk_path, new_path))
        results, backups = [], []
        for disk_path, new_path in planned:
            backup_dir = _backup_single_file(plan, disk_path)
            os.replace(str(disk_path), str(new_path))
            results.append(new_path)
            backups.append(backup_dir)
        return results, backups

    # Default: batch all updates per Summary.csv so multiple mismatches never overwrite each other.
    by_summary = {}
    for mismatch in mismatches:
        by_summary.setdefault(mismatch["summary_path"], []).append(mismatch)
    for sum_path in by_summary:
        _ensure_writable(sum_path)
        _ensure_unchanged(sum_path, plan.documents[sum_path])

    updated, backups = [], []
    for sum_path, items in by_summary.items():
        doc = plan.documents[sum_path]
        backup_dir = _backup_single_file(plan, sum_path)
        rows = [list(r) for r in doc.rows]
        cols = doc.columns
        for mismatch in items:
            disk_path = Path(mismatch["disk_path"])
            r_idx = mismatch["summary_row"] - 1
            if "story" in cols and cols["story"] < len(rows[r_idx]):
                rows[r_idx][cols["story"]] = disk_path.stem
            if "report" in cols and cols["report"] < len(rows[r_idx]):
                rows[r_idx][cols["report"]] = _replace_report_filename(rows[r_idx][cols["report"]], disk_path.name)

        newline = "\r\n" if "\r\n" in doc.text else "\n"
        buf = io.StringIO(newline="")
        csv.writer(buf, delimiter=doc.delimiter, lineterminator=newline).writerows(rows)
        data = doc.bom + buf.getvalue().encode(doc.encoding)
        staged = core.stage_bytes(sum_path, data)
        try:
            os.replace(str(staged), str(sum_path))
        finally:
            if staged.exists():
                staged.unlink()
        doc.rows = rows
        doc.original_bytes = data
        doc.rows = rows
        doc.original_bytes = data
        updated.append(sum_path)
        backups.append(backup_dir)
    return updated, backups


def resolve_name_mismatch(plan, mismatch, mode="update_summary"):
    """Resolve a single same-sequence filename mismatch by updating Summary or renaming the CSV."""
    results, backups = resolve_name_mismatches(plan, [mismatch], mode=mode)
    return results[0], backups[0]


def quarantine_orphan_files(plan, orphan_paths):
    """Safely move unreferenced CSVs into .time_repair_backups/quarantine_* instead of deleting."""
    valid_sources = []
    for src in orphan_paths:
        src_path = Path(src)
        if not src_path.is_file():
            continue
        if not core.within_root(src_path, plan.root):
            raise core.RepairError("文件路径超出了报告根目录，无法隔离：{0}".format(src_path))
        _ensure_writable(src_path)
        valid_sources.append(src_path)

    quarantine_dir = plan.data_root / core.BACKUP_DIR / (
        "quarantine_" + datetime.now().strftime("%Y%m%d_%H%M%S_") + uuid.uuid4().hex[:6]
    )
    moved = []
    for src_path in valid_sources:
        rel = src_path.resolve().relative_to(plan.root.resolve())
        dst = quarantine_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src_path), str(dst))
        moved.append((src_path, dst))
    return quarantine_dir, moved
