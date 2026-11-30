#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Package repair_gui.py into a single-file Windows executable via PyInstaller."""

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent
APP_NAME = "TimeRepairTool"


def build_clean_env():
    """Ensure PyInstaller resolves DLLs and Tcl/Tk data from the active Python environment."""
    env = os.environ.copy()
    env_root = Path(sys.executable).resolve().parent
    priority_dirs = [
        env_root,
        env_root / "Library" / "mingw-w64" / "bin",
        env_root / "Library" / "usr" / "bin",
        env_root / "Library" / "bin",
        env_root / "Scripts",
        env_root / "DLLs",
    ]
    existing_priority = [str(p) for p in priority_dirs if p.is_dir()]

    # Drop other Conda/Python directories from PATH so mismatched DLLs (e.g. tcl86t.dll) are never picked up.
    env_root_norm = os.path.normcase(str(env_root))
    filtered_path = []
    for entry in env.get("PATH", "").split(os.pathsep):
        if not entry:
            continue
        norm = os.path.normcase(os.path.normpath(entry))
        if norm.startswith(env_root_norm):
            continue
        if any(marker in norm for marker in ("miniconda", "anaconda", "\\python")):
            continue
        filtered_path.append(entry)

    env["PATH"] = os.pathsep.join(existing_priority + filtered_path)

    tcl_dir = env_root / "Library" / "lib" / "tcl8.6"
    tk_dir = env_root / "Library" / "lib" / "tk8.6"
    if tcl_dir.is_dir():
        env["TCL_LIBRARY"] = str(tcl_dir)
    if tk_dir.is_dir():
        env["TK_LIBRARY"] = str(tk_dir)
    env["CONDA_PREFIX"] = str(env_root)
    return env


def main():
    if importlib.util.find_spec("PyInstaller") is None:
        print(
            "未检测到 PyInstaller。请切换到已安装 PyInstaller 的环境（例如 py312），或先安装后再运行。",
            file=sys.stderr,
        )
        return 1

    command = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onefile",
        "--windowed",
        "--name",
        APP_NAME,
        "--paths",
        ".",
        "--hidden-import",
        "repair_result_times",
        "--hidden-import",
        "repair_diagnostics",
        "--hidden-import",
        "repair_gui_dialogs",
        "--hidden-import",
        "repair_suite_sync",
        "repair_gui.py",
    ]
    print("执行打包命令：", " ".join(command))
    subprocess.run(command, cwd=str(PROJECT_DIR), env=build_clean_env(), check=True)
    exe_path = PROJECT_DIR / "dist" / (APP_NAME + (".exe" if sys.platform == "win32" else ""))
    print("打包完成：", exe_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
