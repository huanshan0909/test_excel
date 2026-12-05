# 自动化测试结果时间检查与修复工具

面向自动化测试报告（`Summary.csv` 与 `StartList` 等明细步骤 CSV）的桌面可视化检查/修复工作台与命令行工具。核心原则：**仅修正开始时间与结束时间两类时间单元格，`ExecutionTime`（执行耗时）与其余业务内容永不改动**。

* 纯 Python 3.7+ 标准库实现核心引擎与 `tkinter` 界面（跨平台源码运行）。
* 支持通过 PyInstaller 打包为 Windows 单文件可执行程序 `dist/TimeRepairTool.exe`（构建产物目录 `build/`、`dist/` 默认由 `.gitignore` 忽略）。

---

## 核心功能与架构

| 模块 / 文件 | 职责说明 |
| :--- | :--- |
| `repair_gui.py` | 桌面交互工作台：报告目录选择、分维度问题筛选、字段级时间变化对比、局部断点跳过/保留、Suite 序列同步页签、日志与报告导出 |
| `repair_gui_dialogs.py` | 弹窗组件：表格指定行高亮定位预览（只读不锁文件）、`.time_repair_backups` 历史备份一键还原、资源管理器定位 |
| `repair_diagnostics.py` | 结构化诊断引擎：事件分组（错误 / 倒序与日期跳变 / 长等待 / 明细不对应 / 其他）、牵连行数估算、首行异常检测、内存闭环复检与 HTML/CSV/JSON 导出 |
| `repair_suite_sync.py` | Suite 序列同步引擎：序号连续性校验、缺失明细 CSV 生成、Summary 缺行回填、同序号名称不一致修复、多余孤立 CSV 安全隔离 |
| `repair_result_times.py` | 只读检查、整秒截断与时间链重算核心引擎、文件锁预检、原子替换回滚与 CLI 入口 |
| `build_exe.py` | Windows 单文件 `.exe` 打包脚本，自动隔离 Conda/Tcl 环境避免 `tcl86t.dll` 版本冲突 |

---

## 快速使用

### 1. 图形界面与 `.exe` 可执行程序（推荐）

直接双击打包后的 `dist/TimeRepairTool.exe`，或在源码目录运行：

```powershell
python repair_gui.py
```

#### 标准操作流程

1. **选择报告目录或单文件**
   * 点击 **文件夹...** 或 **单文件...** 选择目标路径。
   * 支持同一父目录下存在多套独立报告子目录（如 `No.A`、`No.B`、`result` 等），工具会按所属 `Summary` 目录自动隔离匹配，避免跨目录串表。
   * 当直接选中 `result` 子目录且内部没有 `Summary.csv`、但上级目录存在 `Summary.csv` 时，工具会先弹窗由用户决定是否关联上级汇总表，不擅自越界归纳。
2. **设置检查策略并点击「开始检查」**
   * 默认只读扫描，不修改任何文件。
   * 主选项栏支持配置 **最大间隔(秒)**、**替换间隔(秒)** 与 **仅修倒序/错位（保留长等待）**；点击 **高级选项 ▾** 可展开 **时间链模式（`device` / `all`）**、**仅单表检查**、**严格等式（`--exact`）**、**有警告不写入（`--strict`）**。
3. **核对问题、时间对比与局部决策**
   * 顶部快捷筛选：按 **全部 / 错误 / 倒序与跳变 / 长等待 / 明细不对应 / 其他** 分类过滤，支持关键字搜索与 **仅可修复** 过滤。
   * 左侧列表点击 **决策** 列可逐条切换 `☑ 修复` / `☐ 保留`（例如保留某处真实长等待或跳过疑似首行误判的断点）；右侧 **详情与时间对比** 以逐字段对照形式直观展示变化：
     * `开始：修改前 → 修改后`
     * `结束：修改前 → 修改后`
     * `耗时：原耗时（不变）`
   * 支持 **定位预览**（弹窗直接滚动并高亮目标行）、**打开目录**（在资源管理器选中文件）、**打开文件**。
4. **底部页签核对与 Suite 序列同步**
   * **变更预览**：按待修改文件分组，逐格预览原时间与修复后时间。
   * **Suite 序列同步**（有异常时自动在页签标题显示异常数量）：针对每个 Suite 下属编号（如 `01 ~ 09`）进行双向完整性校验与处理：
     * **Summary 序号连续、磁盘缺失 CSV**：可通过 **生成缺失CSV...** 按对应 Summary 行时间（自动处理整秒截断小数偏移）和同 Suite/同报告模板生成缺失的明细文件。
     * **Summary 本身断号且缺失 CSV**：明确标出断号位置（如 `缺 04`），不做静默假设，由用户决定是否仍按现有 Summary 记录生成。
     * **磁盘顺序连续、Summary 缺失行**（包括中间断号和末尾缺行）：标出可回填明细，可通过 **回填Summary行...** 先备份 `Summary.csv`，再按序号顺序插回对应行并刷新 `Story/OK` 计数。
     * **同序号文件名不一致 / 多余孤立 CSV**：通过 **修正名称...** 选择“更新 Summary 匹配磁盘”或“重命名磁盘文件匹配 Summary”；无用孤立文件可通过 **隔离多余CSV...** 移入备份隔离区（不直接删除）。
   * **操作日志**：记录检查、同步、修复、备份与还原历史。
5. **确认写入与回滚**
   * 点击 **执行修复** 前会预检目标文件是否被 Excel 等程序占用，并弹窗确认改动文件数与单元格数。
   * 写入前自动备份原文件；可通过 **备份/还原** 随时一键回滚到历史快照，或点击 **导出报告** 保存为 HTML / CSV / JSON。

### 2. 打包为 `.exe` 命令

需使用已安装 `PyInstaller` 的 Python 环境（如尚未安装可先执行 `pip install pyinstaller`；本机已安装环境为 `py312`：Python 3.12.13 + PyInstaller 6.19.0）。

**方式 A：运行打包脚本（推荐，自动隔离 Conda/Tcl 环境变量防 DLL 冲突）**

```powershell
# 在已激活 py312 或目标环境时：
python build_exe.py

# 或直接指定 py312 解释器运行：
D:\DevTools\Miniconda3\envs\py312\python.exe build_exe.py
```

**方式 B：直接执行 PyInstaller 打包命令**

```powershell
# 完整参数打包（在项目根目录执行）
python -m PyInstaller --noconfirm --clean --onefile --windowed --name TimeRepairTool --paths . --hidden-import repair_result_times --hidden-import repair_diagnostics --hidden-import repair_gui_dialogs --hidden-import repair_suite_sync repair_gui.py

# 或使用本机 py312 解释器完整命令：
D:\DevTools\Miniconda3\envs\py312\python.exe -m PyInstaller --noconfirm --clean --onefile --windowed --name TimeRepairTool --paths D:\Project\test_excel --hidden-import repair_result_times --hidden-import repair_diagnostics --hidden-import repair_gui_dialogs --hidden-import repair_suite_sync D:\Project\test_excel\repair_gui.py

# 若已有 TimeRepairTool.spec，也可直接按 spec 打包：
python -m PyInstaller --noconfirm --clean TimeRepairTool.spec
```

* 生成结果：`dist/TimeRepairTool.exe`（构建前请确认旧版 `TimeRepairTool.exe` 已关闭，否则会因文件被占用而无法覆盖）。
* 若系统同时存在多个 Conda/Python 环境导致运行时报 `Tcl` 版本冲突，请优先使用**方式 A**（`build_exe.py` 会自动清理 `PATH` 中的其他 Conda 目录并显式绑定 `TCL_LIBRARY` / `TK_LIBRARY`）。

### 3. 命令行方式

```powershell
# 预览（默认，只读检查，不改任何文件）
python repair_result_times.py "D:\Project\test_excel"

# 备份后写入时间修复
python repair_result_times.py "D:\Project\test_excel" --apply

# 保存完整 JSON 诊断与变更报告
python repair_result_times.py "D:\Project\test_excel" --apply --report "D:\repair_report.json"
```

也可以修改 `repair_result_times.py` 顶部的 `TARGET_DIR`、`APPLY_CHANGES` 等默认常量后直接运行 `python repair_result_times.py`（命令行参数优先级更高）。

---

## 时间检查与修正原则

1. **正常数据保持原样**：健康报告计划修改数为 `0`，重复执行不会产生二次偏移。
2. **整体平移，不重排**：发现时间倒序或超出阈值等待后，仅调整断点间隔并整体平移后续记录；Summary 平移多少，关联 Story 明细同步平移多少，步骤内部间隔尽可能保持。
3. **执行耗时（`ExecutionTime`）永不改动**：仅读取用于计算与校验；缺失或无法识别时只在内存中临时推算，不写入单元格。
4. **断点判定**：相邻间隔 `< 0`（时间倒流，含负整天跳变）或 `> --max-gap`（默认 `30` 秒，含正整天跳变与过长等待），默认替换为 `--replacement-gap`（默认 `0` 秒）；`0 ~ max-gap` 秒内正常间隔保留。启用 `仅修倒序/错位` 或单独取消勾选可保留合法长等待。
5. **按设备分链**：默认按 `DeviceName` 独立串联（`--chain-by device`），也可切换全表一条链（`--chain-by all`）。链首行开始时间作为基准不自动移动；若第 1 行与第 2 行存在整天跳变而后续连续，会发出 `first_row_suspect` 提醒人工确认。
6. **整秒截断容差**：真实导出的 Summary 按整秒记录，明细 Story 按 `0.1` 秒记录。允许 `CompletedTime - StartTime` 等于 `ExecutionTime` 或因截断多 `1` 秒；开启 `--exact` 后可强制 `CompletedTime = StartTime + ExecutionTime`。
7. **汇总与明细对齐**：
   * 明细第 1 步开始时间应落在 Summary `StartTime` 所在整秒内；不一致时整体平移明细（保留小数部分）。
   * 明细末步结束时间截断到整秒后应与 Summary `CompletedTime` 一致；不一致且满足耗时约束时对齐 Summary 结束时间。
   * 步骤合计耗时长与 Summary 耗时差异较大且可调时，仅均摊调整步骤间等待（不超过 `--max-gap`）；若步骤耗时之和本身超过 Summary 耗时导致无法在不改耗时前提下对齐，发出 `story_span_conflict` 警告并保留明细原状。

---

## 文件兼容性与诊断分类

工具通过表格结构与表头内容识别文件，不依赖固定文件名或 `.csv` 扩展名：

| 场景 | 处理方式 |
| :--- | :--- |
| 扩展名与分隔符 | 支持 `.csv`、`.txt`、`.log`、`.dat`、`.tsv` 等，自动识别 `,` / `\t` / `;` / `\|` |
| 时间与耗时格式容错 | 兼容 `/ - .` 日期分隔、多空格、Excel 省略秒位、12 小时制（`AM/PM`、`上午/下午`、`午前/午後`）、中日文日期（`2026年11月13日 00時46分58秒`）、ISO 8601 时区后缀、全角字符、`24:00:00`、超 6 位小数秒、毫秒及复合耗时单位（`500ms`、`1分23.5秒` 等），并兼容仅有起止时间（无耗时列）的表格 |
| 编码与换行 | 自动识别并原样写回 UTF-8（含/不含 BOM）、GBK/GB18030、Shift-JIS（`cp932`）、UTF-16 及 `\r\n` / `\n` |
| 元数据前导行与尾行 | 自动定位表头行与列名（中/英/日常见表头），自动跳过 `Total` / `合計` 等统计尾行 |
| 明细关联定位 | 依次按相对路径、去设备名前缀路径、`Scenario/Suite/Story`、文件名与摊平文件名（`套件__用例.txt`）匹配 |
| 单表检查与非文本跳过 | 支持无 Summary 时的独立检查（`--time-only` 或单文件）；图片/视频等二进制文件自动跳过，Excel `.xlsx`/`.xls` 仅告警不改写 |

诊断级别说明：

| 事件 / 级别 | 含义 | 默认行为 |
| :--- | :--- | :--- |
| `story_unlinked` / 警告 | Summary 行未找到唯一明细（缺文件或同名冲突） | 仅按自身时序调整 Summary，可在「Suite 序列同步」中生成或修正名称 |
| `story_empty` / 警告 | 明细文件只有表头无步骤 | 仅调整 Summary 时间 |
| `story_span_conflict` / 警告 | 步骤耗时之和与 Summary 耗时冲突 | 明细保留原样 |
| `first_row_suspect` / 警告 | 链首行与第 2 行相差整天而后续连续 | 提醒人工核对第 1 行时间基准 |
| `missing_summary` / 警告 | 目录下未检测到 Summary 表 | 仅检查内部明细连续性 |
| `row_skipped` / `row_ignored` / `step_ignored` / 警告 | 单行时间无效且无法推算 | 该行保留原样 |
| `unreferenced_table` / `提示` | 明细 CSV 未被当前 Summary 引用（标注是否为可回填项） | 时间不变，可在「Suite 序列同步」中回填或隔离 |
| `duration_inferred` / `step_duration_zero` / `footer_row_ignored` / `提示` | 耗时临时推算或统计尾行保护 | 仅作信息提示，不计入可修复错误 |

开启 `--strict` 后，存在任意警告时均禁止写入文件。

---

## 写入与备份安全

* **备份位置**：每次修复、Suite 回填、文件名统一或孤立文件隔离操作，都会将涉及的原始文件保存到 `<data_root>/.time_repair_backups/` 下独立时间戳目录（如 `YYYYMMDD_HHMMSS_*`、`suite_sync_*`、`quarantine_*`），其中修复快照附带 `repair_report.json`。
* **原子写入与回滚**：先写入同目录临时文件并 `fsync`，全部校验无误后再 `os.replace` 替换；任一步失败立即用备份自动回滚已替换文件，并在检查与写入前对比文件原始字节防止覆盖外部修改。
* **界面一键还原**：在界面点击 **备份/还原** 即可列出历史批次并按校验结果恢复原始字节。

---

## 命令行参数说明

| 参数 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `result` | `TARGET_DIR` | 报告目录、多套子目录父目录、`result` 目录或单个文件 |
| `--apply` | 否 | 备份并写入修正（默认仅只读预览） |
| `--preview` | 否 | 强制仅预览，覆盖脚本内 `APPLY_CHANGES` |
| `--time-only` | 否 | 每张表独立检查/修正，不做 Summary 与明细关联 |
| `--exact` | 否 | 严格要求 `CompletedTime = StartTime + ExecutionTime` |
| `--strict` | 否 | 存在任意警告时拒绝写入 |
| `--max-gap <秒>` | `30` | 允许的最大正常等待间隔 |
| `--replacement-gap <秒>` | `0` | 异常间隔替换值 |
| `--chain-by` | `device` | `device` 按设备分链，`all` 全表一条时间链 |
| `--encoding` | 自动 | 强制指定读写编码，如 `utf-8`、`gb18030`、`cp932` |
| `--report <file.json>` | 无 | 导出完整 JSON 检查与变更报告 |
| `--verbose` | 否 | 输出详细诊断事件和每个改动单元格 |

退出码：`0` 正常，`1` 运行参数或 IO 错误，`2` 存在阻塞错误或严格模式下存在警告（未写入）。

---

## 测试说明

项目内置 41 项自动化单元测试，覆盖核心修复、时间/耗时格式容错、GUI 工作台与 Suite 双向同步场景：

* `tests/test_repair.py`（23 项）：利用 `result/`（29 个 Suite、248 份明细、1202 条步骤）与测试基准汇总表 `tests/fixtures/Summary.csv`（若根目录存在 `Summary.csv` 则优先使用之），制造时间倒流、长等待、跨午夜、首尾脱节、耗时冲突、编码/分隔符变化、摊平目录、缺表与回滚等故障并验证逐字节无损还原。
* `tests/test_gui.py`（4 项）：验证 `No.A`/`No.B` 多目录隔离、`Total` 尾行保护、仅修倒序保留长等待、备份还原、筛选器与 `result/` 边界确认弹窗。
* `tests/test_suite_sync.py`（6 项）：验证连续 Suite 自动生成明细 CSV（含整秒截断偏移对齐）、Summary 断号提示、多目录归属推断、中间与末尾缺行回填 `Summary.csv`、同序号名称不一致双模式修复、孤立文件隔离，以及工作台时间对照文本与 Suite 页签交互。
* `tests/test_tolerance.py`（8 项）：验证多样式日期时间与复合/毫秒耗时格式容错、仅含起止时间列兼容、关联 Story 内存闭环复检、耗时格式化进位与 `Suite/OK` 同步。

运行全部测试：

```powershell
D:\DevTools\Miniconda3\envs\py312\python.exe -m unittest discover -s tests -v
```
