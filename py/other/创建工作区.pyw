# -*- coding: utf-8 -*-
"""
Qoder 工作区创建工具（GUI）
================
功能：
  1. 可视化挑选代码目录，一键生成 .code-workspace 工作区文件
  2. 生成格式与手工保存的一致：Tab 缩进、相对路径、settings 空对象
  3. 支持从基准目录（默认 D:\\CODE\\Yarward\\门诊）下拉快选子目录
  4. 创建后可选立即用 Qoder 打开；同名文件默认询问后才覆盖
  5. 只写工作区文件，不改动任何代码目录、不切换分支

运行方式：
  双击运行（.pyw 不弹控制台），操作结果显示在“日志”页

依赖：
  仅 Python 标准库（tkinter），无需 pip 安装任何第三方包
"""

import json
import os
import subprocess
import sys
import tkinter as tk
from pathlib import Path
from tkinter import ttk, filedialog, messagebox

# ================== 配置与常量 ==================
SCRIPT_DIR = Path(os.path.abspath(os.path.dirname(__file__)))
SCRIPT_NAME = "create_workspace"
CONFIG_DIR = SCRIPT_DIR / "json"
CONFIG_PATH = CONFIG_DIR / f"config_{SCRIPT_NAME}.json"
CONFIG_DIR.mkdir(exist_ok=True)

# ---------- 日志（可选依赖） ----------
_PY_DIR = str(SCRIPT_DIR.parent)
if _PY_DIR not in sys.path:
    sys.path.insert(0, _PY_DIR)
try:
    from log_utils import get_logger
    logger = get_logger(SCRIPT_NAME)
except Exception:
    class _DummyLogger:
        def info(self, *a, **kw): pass
        def warning(self, *a, **kw): pass
        def error(self, *a, **kw): pass
        def debug(self, *a, **kw): pass
    logger = _DummyLogger()

# ---------- 默认配置（每个键一行注释） ----------
DEFAULT_CONFIG = {
    "name": "",                                        # 上次使用的工作区名称
    "workspace_dir": r"D:\CODE\A_WorkSpace\Qoder",     # 工作区文件输出目录
    "base_dir": r"D:\CODE\Yarward\门诊",               # 裸目录名的基准目录
    "qoder_cli": r"%LOCALAPPDATA%\Programs\Qoder CN IDE\Qoder CN IDE.exe",  # Qoder 可执行文件
    "open_after": True,                                # 创建后立即用 Qoder 打开
    "force": False,                                    # 同名文件直接覆盖（不询问）
    "folders": [],                                     # 上次选择的目录参数列表（裸名或绝对路径）
}

# 「说明」页正文
TUTORIAL = """【一、依赖安装】
本工具只用 Python 标准库 tkinter，无需 pip 安装任何第三方包。
验证：python -c "import tkinter; print(tkinter.TkVersion)"

【二、使用说明】
1. 「文件」页填写工作区名称（如 T1.5.3-庆阳市人民医院，不用带 .code-workspace 后缀）。
2. 添加代码目录，三种方式任选：
   - 下拉快选：从基准目录（默认 D:\\CODE\\Yarward\\门诊）的子目录里选，点「添加选中」；
   - 手动输入：裸目录名（如 template1.5.2）会拼到基准目录下；也可直接填绝对路径；
   - 「浏览添加…」：弹窗选择任意目录。
3. 列表里 ✓ 表示目录存在，✗ 表示不存在（存在 ✗ 时无法创建）。
   可用「上移 / 下移」调整目录在工作区里的显示顺序。
4. 点底部「创建工作区」，文件生成到输出目录（默认 D:\\CODE\\A_WorkSpace\\Qoder）。
5. 勾选「创建后用 Qoder 打开」则生成完自动打开；同名文件已存在时会先询问是否覆盖。

【三、生成格式】
与 Qoder 手工保存的工作区完全一致：
  - folders 用相对路径（相对工作区文件所在目录），正斜杠；
  - Tab 缩进、UTF-8 编码、"settings": {} 空对象。
生成后 Flow Launcher 的 QoderProjects 插件（qoder 关键字）能立刻搜到该工作区。

【四、参数说明（对应配置文件 json/config_create_workspace.json）】
  workspace_dir  工作区输出目录，默认 D:\\CODE\\A_WorkSpace\\Qoder
  base_dir       裸目录名拼接的基准目录，默认 D:\\CODE\\Yarward\\门诊
  qoder_cli      Qoder 可执行文件路径，支持 %LOCALAPPDATA% 等环境变量
  open_after     创建后是否自动打开，默认 true
  force          同名文件是否不询问直接覆盖，默认 false（建议保持 false）
  folders        上次选择的目录列表，下次启动自动恢复

【五、注意事项】
  - 工作区文件不记录 git 分支！打开后如需特定分支（如 dev_1.5.3_庆阳市人民医院），
    请在对应代码目录里自行切换，本工具不会动任何代码仓库。
  - 本工具只在输出目录写一个 .code-workspace 文件，绝不修改代码目录内容。
  - 配置与日志：配置在脚本同级 json/ 目录，运行日志由 py/log_utils 统一管理。
"""


# ================== 纯函数区（不碰界面） ==================
def resolve_folder(arg: str, base: str) -> str:
    """目录参数 → 绝对路径（裸目录名拼到 base 下）"""
    arg = (arg or "").strip().strip('"')
    if not arg:
        return ""
    if os.path.isabs(arg) or arg.startswith((".", "~")):
        return os.path.normpath(os.path.expanduser(arg))
    return os.path.normpath(os.path.join(base, arg))


def list_subdirs(base: str) -> list:
    """列出基准目录下的子目录名（跳过隐藏目录），按名称排序"""
    if not base or not os.path.isdir(base):
        return []
    try:
        return sorted(
            (d for d in os.listdir(base)
             if os.path.isdir(os.path.join(base, d)) and not d.startswith(".")),
            key=str.lower,
        )
    except OSError:
        return []


def build_workspace_json(rel_paths: list) -> str:
    """按现有工作区文件的格式生成内容：Tab 缩进、相对路径、settings 空对象"""
    lines = ["{", '\t"folders": [']
    for i, rel in enumerate(rel_paths):
        lines.append("\t\t{")
        lines.append('\t\t\t"path": %s' % json.dumps(rel, ensure_ascii=False))
        lines.append("\t\t}" + ("," if i < len(rel_paths) - 1 else ""))
    lines += ["\t],", '\t"settings": {}', "}"]
    return "\n".join(lines) + "\n"


def create_workspace_file(name: str, abs_folders: list, workspace_dir: str,
                          force: bool = False) -> tuple:
    """生成工作区文件，返回 (输出路径, 相对路径列表)。

    异常向上抛：ValueError（名称/目录非法）、FileExistsError（同名且未允许覆盖）。
    原子写出：先写 .tmp 再 replace，中断不留半截文件。
    """
    name = (name or "").strip()
    if name.lower().endswith(".code-workspace"):
        name = name[: -len(".code-workspace")]
    if not name:
        raise ValueError("工作区名称不能为空")
    if not abs_folders:
        raise ValueError("请至少添加一个代码目录")
    missing = [p for p in abs_folders if not os.path.isdir(p)]
    if missing:
        raise ValueError("以下目录不存在：\n" + "\n".join(missing))

    out_dir = Path(workspace_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / (name + ".code-workspace")
    if out_path.exists() and not force:
        raise FileExistsError(str(out_path))

    rel_paths = []
    for p in abs_folders:
        try:
            rel = os.path.relpath(p, str(out_dir)).replace(os.sep, "/")
        except ValueError:
            # 跨盘符无法求相对路径（如输出在 C: 代码在 D:），退回绝对路径
            rel = p.replace(os.sep, "/")
        rel_paths.append(rel)
    content = build_workspace_json(rel_paths)
    tmp = out_path.with_suffix(out_path.suffix + ".tmp")
    tmp.write_text(content, encoding="utf-8", newline="\n")
    tmp.replace(out_path)
    return str(out_path), rel_paths


def open_with_qoder(cli: str, workspace_path: str):
    """调用 Qoder 打开工作区文件；找不到 CLI 时抛 FileNotFoundError"""
    cli = os.path.expandvars(cli or "")
    if not cli or not os.path.isfile(cli):
        raise FileNotFoundError(cli or "(未配置)")
    subprocess.Popen([cli, workspace_path], creationflags=subprocess.CREATE_NO_WINDOW)


# ================== GUI 主程序 ==================
class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        root.title("Qoder 工作区创建工具")
        root.geometry("860x720")
        root.minsize(760, 620)
        try:
            root.state("zoomed")
        except Exception:
            pass

        # 界面变量：变量名与 DEFAULT_CONFIG 的键一一对应
        self.name_var = tk.StringVar(value=DEFAULT_CONFIG["name"])
        self.workspace_dir_var = tk.StringVar(value=DEFAULT_CONFIG["workspace_dir"])
        self.base_dir_var = tk.StringVar(value=DEFAULT_CONFIG["base_dir"])
        self.qoder_cli_var = tk.StringVar(value=DEFAULT_CONFIG["qoder_cli"])
        self.open_after_var = tk.BooleanVar(value=DEFAULT_CONFIG["open_after"])
        self.force_var = tk.BooleanVar(value=DEFAULT_CONFIG["force"])
        self.status_var = tk.StringVar(value="就绪")

        self.folder_args = []          # 与 Listbox 行一一对应的原始目录参数
        self.quick_pick_var = tk.StringVar()
        self.manual_add_var = tk.StringVar()

        self._build_ui()
        self._load_config_to_ui()
        self._refresh_quick_pick()
        self._refresh_folder_list()

    # ---------- 界面 ----------
    def _build_ui(self):
        self.notebook = ttk.Notebook(self.root)
        self.notebook.pack(fill="both", expand=True, padx=10, pady=4)

        tab_file = ttk.Frame(self.notebook, padding=10)
        tab_param = ttk.Frame(self.notebook, padding=10)
        tab_log = ttk.Frame(self.notebook, padding=10)
        tab_help = ttk.Frame(self.notebook, padding=10)
        self.notebook.add(tab_file, text=" 文件 ")
        self.notebook.add(tab_param, text=" 参数 ")
        self.notebook.add(tab_log, text=" 日志 ")
        self.notebook.add(tab_help, text=" 说明 ")

        self._build_file_tab(tab_file)
        self._build_param_tab(tab_param)
        self._build_log_tab(tab_log)
        self._build_help_tab(tab_help)

        # 底部操作栏
        bar = ttk.Frame(self.root, padding=(10, 6))
        bar.pack(fill="x", side="bottom")
        self.create_btn = ttk.Button(bar, text="创建工作区", command=self._create)
        self.create_btn.pack(side="left", padx=(0, 8))
        ttk.Button(bar, text="打开输出目录", command=self._open_workspace_dir).pack(side="left", padx=4)
        ttk.Button(bar, text="清空日志", command=self._clear_log).pack(side="left", padx=4)
        ttk.Label(bar, textvariable=self.status_var).pack(side="right")

    def _build_file_tab(self, parent):
        # 名称
        name_frame = ttk.LabelFrame(parent, text="工作区名称", padding=8)
        name_frame.pack(fill="x", pady=(0, 6))
        ttk.Entry(name_frame, textvariable=self.name_var).pack(fill="x")
        ttk.Label(name_frame, text="如：T1.5.3-庆阳市人民医院（不用带 .code-workspace 后缀）",
                  foreground="#666").pack(anchor="w", pady=(4, 0))

        # 目录配置
        dir_frame = ttk.LabelFrame(parent, text="目录配置", padding=8)
        dir_frame.pack(fill="x", pady=(0, 6))
        dir_frame.columnconfigure(1, weight=1)
        ttk.Label(dir_frame, text="输出目录:").grid(row=0, column=0, sticky="w", padx=(0, 6), pady=3)
        ttk.Entry(dir_frame, textvariable=self.workspace_dir_var).grid(row=0, column=1, sticky="ew", pady=3)
        ttk.Button(dir_frame, text="浏览…", width=8,
                   command=lambda: self._pick_dir(self.workspace_dir_var, "选择工作区输出目录")
                   ).grid(row=0, column=2, padx=(6, 0), pady=3)
        ttk.Label(dir_frame, text="基准目录:").grid(row=1, column=0, sticky="w", padx=(0, 6), pady=3)
        ttk.Entry(dir_frame, textvariable=self.base_dir_var).grid(row=1, column=1, sticky="ew", pady=3)
        ttk.Button(dir_frame, text="浏览…", width=8,
                   command=self._pick_base_dir).grid(row=1, column=2, padx=(6, 0), pady=3)
        ttk.Label(dir_frame, text="裸目录名（如 template1.5.2）会拼到基准目录下",
                  foreground="#666").grid(row=2, column=1, sticky="w", pady=(2, 0))

        # 添加目录
        add_frame = ttk.LabelFrame(parent, text="添加代码目录", padding=8)
        add_frame.pack(fill="x", pady=(0, 6))
        row1 = ttk.Frame(add_frame)
        row1.pack(fill="x", pady=(0, 4))
        ttk.Label(row1, text="快选:").pack(side="left")
        self.quick_combo = ttk.Combobox(row1, textvariable=self.quick_pick_var, state="readonly")
        self.quick_combo.pack(side="left", fill="x", expand=True, padx=6)
        ttk.Button(row1, text="添加选中", command=self._add_quick).pack(side="left", padx=2)
        ttk.Button(row1, text="刷新", width=6, command=self._refresh_quick_pick).pack(side="left", padx=2)
        row2 = ttk.Frame(add_frame)
        row2.pack(fill="x")
        ttk.Label(row2, text="手输:").pack(side="left")
        manual_entry = ttk.Entry(row2, textvariable=self.manual_add_var)
        manual_entry.pack(side="left", fill="x", expand=True, padx=6)
        manual_entry.bind("<Return>", lambda e: self._add_manual())
        ttk.Button(row2, text="添加", command=self._add_manual).pack(side="left", padx=2)
        ttk.Button(row2, text="浏览添加…", command=self._add_browse).pack(side="left", padx=2)

        # 已选目录列表
        list_frame = ttk.LabelFrame(parent, text="已选目录（✓ 存在 / ✗ 不存在）", padding=8)
        list_frame.pack(fill="both", expand=True)
        btns = ttk.Frame(list_frame)
        btns.pack(fill="x", pady=(0, 4))
        ttk.Button(btns, text="删除选中", command=self._remove_selected).pack(side="left", padx=2)
        ttk.Button(btns, text="上移", width=6, command=lambda: self._move(-1)).pack(side="left", padx=2)
        ttk.Button(btns, text="下移", width=6, command=lambda: self._move(1)).pack(side="left", padx=2)
        ttk.Button(btns, text="清空", width=6, command=self._clear_folders).pack(side="left", padx=2)
        self.count_label = ttk.Label(btns, text="共 0 个目录")
        self.count_label.pack(side="right")

        lb_frame = ttk.Frame(list_frame)
        lb_frame.pack(fill="both", expand=True)
        self.folder_list = tk.Listbox(lb_frame, selectmode="extended", font=("Consolas", 10))
        sb = ttk.Scrollbar(lb_frame, orient="vertical", command=self.folder_list.yview)
        self.folder_list.configure(yscrollcommand=sb.set)
        self.folder_list.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

    def _build_param_tab(self, parent):
        opt = ttk.LabelFrame(parent, text="创建选项", padding=10)
        opt.pack(fill="x", pady=(0, 8))
        ttk.Checkbutton(opt, text="创建后用 Qoder 打开", variable=self.open_after_var).pack(anchor="w", pady=2)
        ttk.Checkbutton(opt, text="同名文件直接覆盖（不询问）", variable=self.force_var).pack(anchor="w", pady=2)

        cli_frame = ttk.LabelFrame(parent, text="Qoder 可执行文件", padding=10)
        cli_frame.pack(fill="x", pady=(0, 8))
        cli_frame.columnconfigure(0, weight=1)
        ttk.Entry(cli_frame, textvariable=self.qoder_cli_var).grid(row=0, column=0, sticky="ew")
        ttk.Button(cli_frame, text="浏览…", width=8, command=self._pick_cli).grid(row=0, column=1, padx=(6, 0))
        ttk.Label(cli_frame, text="支持 %LOCALAPPDATA% 等环境变量", foreground="#666").grid(
            row=1, column=0, sticky="w", pady=(4, 0))

        note = ttk.LabelFrame(parent, text="注意", padding=10)
        note.pack(fill="x")
        ttk.Label(note, justify="left", foreground="#666", text=(
            "· 工作区文件不记录 git 分支，打开后如需特定分支请自行切换。\n"
            "· 本工具只生成 .code-workspace 文件，不修改任何代码目录、不切换分支。\n"
            "· 生成后 Flow Launcher 的 QoderProjects 插件（qoder 关键字）可立刻搜到。"
        )).pack(anchor="w")

    def _build_log_tab(self, parent):
        self.log_text = tk.Text(parent, state="disabled", wrap="word", font=("Consolas", 9))
        sb = ttk.Scrollbar(parent, orient="vertical", command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=sb.set)
        self.log_text.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

    def _build_help_tab(self, parent):
        txt = tk.Text(parent, wrap="word", font=("Microsoft YaHei UI", 10))
        sb = ttk.Scrollbar(parent, orient="vertical", command=txt.yview)
        txt.configure(yscrollcommand=sb.set)
        txt.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        txt.insert("1.0", TUTORIAL)
        txt.config(state="disabled")

    # ---------- 目录选择与列表 ----------
    def _pick_dir(self, var, title):
        path = filedialog.askdirectory(title=title, initialdir=var.get() or None)
        if path:
            var.set(os.path.normpath(path))

    def _pick_base_dir(self):
        path = filedialog.askdirectory(title="选择基准目录", initialdir=self.base_dir_var.get() or None)
        if path:
            self.base_dir_var.set(os.path.normpath(path))
            self._refresh_quick_pick()
            self._refresh_folder_list()

    def _pick_cli(self):
        path = filedialog.askopenfilename(title="选择 Qoder 可执行文件",
                                          filetypes=[("可执行文件", "*.exe"), ("所有文件", "*.*")])
        if path:
            self.qoder_cli_var.set(os.path.normpath(path))

    def _refresh_quick_pick(self):
        names = list_subdirs(self.base_dir_var.get().strip())
        self.quick_combo["values"] = names
        if names and self.quick_pick_var.get() not in names:
            self.quick_pick_var.set(names[0])
        self._log("基准目录 %s：发现 %d 个子目录" % (self.base_dir_var.get(), len(names)))

    def _add_folder_arg(self, arg):
        arg = (arg or "").strip().strip('"')
        if not arg:
            return
        if arg in self.folder_args:
            self._show_toast("提示", "该目录已在列表中：%s" % arg, "info")
            return
        self.folder_args.append(arg)
        self._refresh_folder_list()

    def _add_quick(self):
        self._add_folder_arg(self.quick_pick_var.get())

    def _add_manual(self):
        self._add_folder_arg(self.manual_add_var.get())
        self.manual_add_var.set("")

    def _add_browse(self):
        path = filedialog.askdirectory(title="选择要加入工作区的代码目录",
                                       initialdir=self.base_dir_var.get() or None)
        if path:
            self._add_folder_arg(os.path.normpath(path))

    def _remove_selected(self):
        idxs = sorted(self.folder_list.curselection(), reverse=True)
        for i in idxs:
            del self.folder_args[i]
        self._refresh_folder_list()

    def _move(self, delta):
        sel = list(self.folder_list.curselection())
        if len(sel) != 1:
            self._show_toast("提示", "请先选中一行再移动", "info")
            return
        i = sel[0]
        j = i + delta
        if not (0 <= j < len(self.folder_args)):
            return
        self.folder_args[i], self.folder_args[j] = self.folder_args[j], self.folder_args[i]
        self._refresh_folder_list()
        self.folder_list.selection_set(j)

    def _clear_folders(self):
        self.folder_args.clear()
        self._refresh_folder_list()

    def _refresh_folder_list(self):
        base = self.base_dir_var.get().strip()
        self.folder_list.delete(0, "end")
        for arg in self.folder_args:
            abs_path = resolve_folder(arg, base)
            mark = "✓" if os.path.isdir(abs_path) else "✗"
            self.folder_list.insert("end", "%s  %s" % (mark, abs_path))
        self.count_label.config(text="共 %d 个目录" % len(self.folder_args))

    # ---------- 创建 ----------
    def _create(self):
        name = self.name_var.get().strip()
        if not name:
            self._show_toast("提示", "请先填写工作区名称", "warning")
            return
        if not self.folder_args:
            self._show_toast("提示", "请至少添加一个代码目录", "warning")
            return
        base = self.base_dir_var.get().strip()
        abs_folders = [resolve_folder(a, base) for a in self.folder_args]
        missing = [p for p in abs_folders if not os.path.isdir(p)]
        if missing:
            self._show_toast("目录不存在", "以下目录不存在，请检查：\n" + "\n".join(missing), "error", 6000)
            self._log("❌ 目录不存在：%s" % "；".join(missing))
            return

        workspace_dir = self.workspace_dir_var.get().strip()
        out_path = os.path.join(workspace_dir, name + ".code-workspace")
        force = self.force_var.get()
        if os.path.exists(out_path) and not force:
            if not messagebox.askyesno("同名文件已存在",
                                       "工作区已存在：\n%s\n\n是否覆盖？" % out_path):
                self._log("已取消覆盖：%s" % out_path)
                return
            force = True

        cfg = self._collect_config_from_ui()
        self._save_config_file(cfg)
        self.notebook.select(2)
        try:
            out_path, rel_paths = create_workspace_file(name, abs_folders, workspace_dir, force=force)
        except Exception as e:
            self._log("❌ 创建失败：%s" % e)
            self._show_toast("创建失败", str(e), "error", 6000)
            self.status_var.set("创建失败")
            logger.error("创建工作区失败: %s", e)
            return

        self._log("✅ 已创建：%s" % out_path)
        for p, rel in zip(abs_folders, rel_paths):
            self._log("    %s  →  %s" % (rel, p))
        logger.info("已创建工作区: %s (%d 个目录)", out_path, len(abs_folders))
        self.status_var.set("已创建：%s" % os.path.basename(out_path))
        self._show_toast("创建成功", os.path.basename(out_path), "success")

        if self.open_after_var.get():
            try:
                open_with_qoder(self.qoder_cli_var.get(), out_path)
                self._log("🚀 已调用 Qoder 打开")
            except FileNotFoundError as cli:
                self._log("⚠️ 未找到 Qoder CLI：%s，请手动打开工作区文件" % cli)
                self._show_toast("未找到 Qoder", "请在「参数」页配置 Qoder 可执行文件路径", "warning", 5000)
            except Exception as e:
                self._log("⚠️ 调用 Qoder 失败：%s" % e)

    def _open_workspace_dir(self):
        d = self.workspace_dir_var.get().strip()
        if not os.path.isdir(d):
            self._show_toast("提示", "输出目录不存在：%s" % d, "warning")
            return
        os.startfile(os.path.normpath(d))

    # ---------- 配置读写 ----------
    def _load_config_to_ui(self):
        cfg = self._read_config_file()
        self.name_var.set(cfg.get("name", ""))
        self.workspace_dir_var.set(cfg.get("workspace_dir", DEFAULT_CONFIG["workspace_dir"]))
        self.base_dir_var.set(cfg.get("base_dir", DEFAULT_CONFIG["base_dir"]))
        self.qoder_cli_var.set(cfg.get("qoder_cli", DEFAULT_CONFIG["qoder_cli"]))
        self.open_after_var.set(bool(cfg.get("open_after", True)))
        self.force_var.set(bool(cfg.get("force", False)))
        folders = cfg.get("folders", [])
        self.folder_args = [str(x) for x in folders] if isinstance(folders, list) else []

    def _collect_config_from_ui(self):
        return {
            "name": self.name_var.get().strip(),
            "workspace_dir": self.workspace_dir_var.get().strip(),
            "base_dir": self.base_dir_var.get().strip(),
            "qoder_cli": self.qoder_cli_var.get().strip(),
            "open_after": bool(self.open_after_var.get()),
            "force": bool(self.force_var.get()),
            "folders": list(self.folder_args),
        }

    @staticmethod
    def _read_config_file():
        """缺字段用默认值补齐，保证旧配置文件向后兼容"""
        try:
            if CONFIG_PATH.exists():
                with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                    saved = json.load(f)
                merged = DEFAULT_CONFIG.copy()
                merged.update(saved if isinstance(saved, dict) else {})
                return merged
        except Exception as e:
            logger.error("加载配置失败，使用默认配置: %s", e)
        return DEFAULT_CONFIG.copy()

    @staticmethod
    def _save_config_file(cfg):
        try:
            with open(CONFIG_PATH, "w", encoding="utf-8") as f:
                json.dump(cfg, f, ensure_ascii=False, indent=2)
        except Exception as e:
            logger.error("保存配置失败: %s", e)

    # ---------- 日志与提示 ----------
    def _log(self, s):
        self.log_text.config(state="normal")
        self.log_text.insert("end", s + "\n")
        self.log_text.see("end")
        self.log_text.config(state="disabled")

    def _clear_log(self):
        self.log_text.config(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.config(state="disabled")

    def _show_toast(self, title, message, level="info", duration_ms=3500):
        try:
            toast = tk.Toplevel(self.root)
            toast.withdraw()
            toast.overrideredirect(True)
            toast.attributes('-topmost', True)
            colors = {
                "success": ("#2e7d32", "#e8f5e9", "✅"),
                "error": ("#c62828", "#ffebee", "❌"),
                "info": ("#1565c0", "#e3f2fd", "ℹ️"),
                "warning": ("#e65100", "#fff3e0", "⚠️"),
            }
            fg, bg, icon = colors.get(level, colors["info"])
            toast.configure(bg=bg)
            header = tk.Frame(toast, bg=bg)
            header.pack(fill=tk.X, padx=10, pady=8)
            tk.Label(header, text=f"{icon} {title}", font=("Microsoft YaHei UI", 11, "bold"),
                     fg=fg, bg=bg).pack(side=tk.LEFT)
            close_btn = tk.Label(header, text="✕", font=("Consolas", 10), fg="#999", bg=bg, cursor="hand2")
            close_btn.pack(side=tk.RIGHT)
            close_btn.bind("<Button-1>", lambda e: toast.destroy())
            tk.Label(toast, text=message, font=("Microsoft YaHei UI", 10),
                     fg="#333", bg=bg, wraplength=360, justify=tk.LEFT).pack(padx=12, pady=(4, 10), anchor=tk.W)
            toast.update_idletasks()
            w, h = toast.winfo_width(), toast.winfo_height()
            sx, sy = toast.winfo_screenwidth(), toast.winfo_screenheight()
            toast.geometry(f"+{sx - w - 20}+{sy - h - 60}")
            toast.deiconify()
            toast.after(duration_ms, toast.destroy)
        except Exception:
            pass


# ============================================================
# 入口
# ============================================================
def main():
    root = tk.Tk()
    try:
        style = ttk.Style()
        if "vista" in style.theme_names():
            style.theme_use("vista")
    except Exception:
        pass
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
