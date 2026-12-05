# rename_by_mtime.pyw （含排序选项+可选编号格式）
import os
import re
import json
import logging
import shutil
from datetime import datetime
from pathlib import Path
from tkinter import *
from tkinter import messagebox, filedialog
import threading
import tkinter.ttk as ttk

# ==============================
# 配置与常量
# ==============================
SCRIPT_DIR = Path(os.path.abspath(os.path.dirname(__file__)))
SCRIPT_NAME = "rename_by_mtime"
CONFIG_DIR = SCRIPT_DIR / "json"
CONFIG_PATH = CONFIG_DIR / f"config_{SCRIPT_NAME}.json"
LOGS_DIR = CONFIG_DIR / "logs"
PROCESS_LOG_FILE = LOGS_DIR / f"log_{SCRIPT_NAME}.log"
DB_CONFIG_PATH = (SCRIPT_DIR.parent) / "json" / "DB_CONFIG.json"

# 创建目录
CONFIG_DIR.mkdir(exist_ok=True)
LOGS_DIR.mkdir(exist_ok=True)

# 日志配置
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    handlers=[
        logging.FileHandler(PROCESS_LOG_FILE, encoding='utf-8'),
    ]
)
logger = logging.getLogger()

# 默认配置
DEFAULT_CONFIG = {
    "target_dir": "",
    "sort_method": "mtime",  # 排序方式（mtime / ctime / exif / filename）
    "numbering_format": "0010",  # 编号格式：001（间隔1）或 0010（间隔10）
    "prefix": "",  # 文件名前缀，如 "艺术感-"
    "reverse": False  # 是否倒序编号
}

# 排序选项映射
SORT_OPTIONS = {
    "修改时间": "mtime",
    "创建时间": "ctime",
    "拍摄时间(EXIF)": "exif",
    "文件名": "filename"
}
REVERSE_SORT_MAP = {v: k for k, v in SORT_OPTIONS.items()}  # 反向映射
SORT_LABELS = {
    "mtime": "修改时间",
    "ctime": "创建时间",
    "exif": "拍摄时间(EXIF)",
    "filename": "文件名"
}

# 复合后缀：整体视为扩展名，避免 a.tar.gz 变成 0010.gz
COMPOUND_SUFFIXES = (".tar.gz", ".tar.bz2", ".tar.xz", ".tar.zst", ".tar.lz")
# 中断恢复清单文件名与临时目录标记
TEMP_MANIFEST = "_manifest.json"

# 编号格式选项映射
NUMBERING_OPTIONS = {
    "01, 02, 03...": "01",
    "001, 002, 003...": "001",
    "0010, 0020, 0030...": "0010"
}
REVERSE_NUMBERING_MAP = {v: k for k, v in NUMBERING_OPTIONS.items()}

# ==============================
# 排序工具
# ==============================
def natural_key(name: str):
    """自然排序键：把名字拆成 文本/数字 段，数字按数值比较（与资源管理器一致）"""
    parts = re.split(r"(\d+)", name.casefold())
    return tuple((1, int(p)) if p.isdigit() else (0, p) for p in parts)


def split_stem_suffix(name: str):
    """拆出主干与扩展名，复合后缀（.tar.gz）整体视为后缀"""
    lower = name.lower()
    for suffix in COMPOUND_SUFFIXES:
        if lower.endswith(suffix) and len(name) > len(suffix):
            return name[:-len(suffix)], name[-len(suffix):]
    return os.path.splitext(name)


def get_exif_time(path: Path):
    """读取 EXIF 拍摄时间戳，取不到返回 None（Pillow 不可用时同样返回 None）"""
    try:
        from PIL import Image
    except Exception:
        return None
    try:
        with Image.open(path) as img:
            exif = img.getexif()
            if not exif:
                return None
            try:
                sub = exif.get_ifd(0x8769) or {}
                values = [sub.get(36867), sub.get(36868)]  # DateTimeOriginal / DateTimeDigitized
            except Exception:
                values = []
            values.append(exif.get(306))  # DateTime
            for value in values:
                if not value:
                    continue
                try:
                    return datetime.strptime(str(value).strip(), "%Y:%m:%d %H:%M:%S").timestamp()
                except ValueError:
                    continue
    except Exception:
        return None
    return None


def sort_files(files, sort_method: str):
    """按指定方式排序；时间类排序用自然序做第二排序键，避免时间并列时顺序随机"""
    if sort_method == "filename":
        return sorted(files, key=lambda f: natural_key(f.name)), ""

    if sort_method not in ("mtime", "ctime", "exif"):
        raise ValueError(f"未知排序方式: {sort_method}")

    keyed = []
    missing_exif = 0
    for f in files:
        try:
            st = f.stat()
        except OSError:
            st = None
        if sort_method == "mtime":
            t = st.st_mtime if st else None
        elif sort_method == "ctime":
            t = getattr(st, "st_birthtime", None) if st else None
            if t is None and st is not None:
                t = st.st_ctime
        else:
            t = get_exif_time(f)
            if t is None:
                missing_exif += 1
                t = st.st_mtime if st else 0.0
        keyed.append((t if t is not None else 0.0, natural_key(f.name), f))

    keyed.sort(key=lambda item: (item[0], item[1]))
    note = ""
    if sort_method == "exif" and missing_exif:
        note = f"（{missing_exif} 个文件无 EXIF 拍摄时间，已回退为修改时间）"
    return [item[2] for item in keyed], note


def numbering_params(numbering_format: str):
    """返回 (步长, 补零宽度, 显示标签)"""
    if numbering_format == "01":
        return 1, 2, "01,02..."
    if numbering_format == "001":
        return 1, 3, "001,002..."
    return 10, 4, "0010,0020..."


# ==============================
# 重命名计划（只计算，不落盘）
# ==============================
def build_rename_plan(target_dir: Path, sort_method: str, numbering_format: str = "0010",
                      prefix: str = "", reverse: bool = False):
    """返回 (计划, 说明, 错误)，计划为 [(源路径, 目标路径)]"""
    if not target_dir.is_dir():
        return None, None, "目标路径不是有效文件夹"

    # 获取所有文件（排除子目录）
    files = [f for f in target_dir.iterdir() if f.is_file()]
    if not files:
        return None, None, "文件夹中没有文件"

    try:
        files, note = sort_files(files, sort_method)
    except ValueError as e:
        return None, None, str(e)
    if reverse:
        files.reverse()

    step, width, fmt_label = numbering_params(numbering_format)
    plan = []
    for i, file in enumerate(files, start=1):
        _stem, suffix = split_stem_suffix(file.name)
        plan.append((file, target_dir / f"{prefix}{(i * step):0{width}d}{suffix}"))

    sort_label = SORT_LABELS.get(sort_method, sort_method) + note
    if sort_method != "filename":
        sort_label += "，并列时按文件名自然序"
    reverse_label = "，倒序" if reverse else ""
    prefix_label = f'，前缀"{prefix}"' if prefix else ''
    summary = f"共 {len(files)} 个文件｜排序：{sort_label}{reverse_label}｜编号：{fmt_label}{prefix_label}"
    return plan, summary, None


def check_plan_conflicts(target_dir: Path, plan):
    """检查目标名冲突：本批次自己的旧名字不算冲突，支持对已编号目录重排"""
    errors = []
    src_keys = {os.path.normcase(str(src)) for src, _ in plan}
    seen = {}
    for src, dst in plan:
        key = os.path.normcase(str(dst))
        if key in seen and os.path.normcase(str(seen[key])) != os.path.normcase(str(src)):
            errors.append(f"两个文件会被改成同一个名字: {dst.name}")
        seen[key] = src
        if key in src_keys:
            continue  # 目标名属于本批次的其它文件，搬走后自然空出
        if dst.exists():
            errors.append(f"目标文件名已被文件夹里的其它文件占用: {dst.name}")
    return errors


# ==============================
# 执行 / 回滚 / 中断恢复
# ==============================
def temp_dir_for(target_dir: Path) -> Path:
    """临时目录放在目标目录同级，不会被文件扫描扫到，也不会跟着目标目录被清空"""
    return target_dir.parent / f".{target_dir.name}.rename_temp"


def write_manifest(temp_dir: Path, target_dir: Path, todo):
    """写入恢复清单，中断后可按它把文件搬回原名"""
    manifest = {
        "target_dir": str(target_dir),
        "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "items": [
            {"temp": f"t{i:06d}{split_stem_suffix(src.name)[1]}",
             "orig": src.name,
             "dst": dst.name}
            for i, (src, dst) in enumerate(todo, start=1)
        ],
    }
    with open(temp_dir / TEMP_MANIFEST, "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)
    return manifest


def rollback(target_dir: Path, done, moved):
    """把已改成目标名的文件改回原名，再把临时目录里剩下的搬回原目录"""
    restored, errors = 0, []
    for final_path, orig_name in reversed(done):
        try:
            if (target_dir / orig_name).exists():
                errors.append(f"回滚时原名已被占用: {orig_name}")
                continue
            os.replace(str(final_path), str(target_dir / orig_name))
            restored += 1
        except OSError as e:
            errors.append(f"回滚失败 {orig_name}: {e}")
    for temp_path, orig_name in reversed(moved):
        if not temp_path.exists():
            continue
        try:
            if (target_dir / orig_name).exists():
                errors.append(f"回滚时原名已被占用: {orig_name}")
                continue
            os.replace(str(temp_path), str(target_dir / orig_name))
            restored += 1
        except OSError as e:
            errors.append(f"回滚失败 {orig_name}: {e}")
    return restored, errors


def safe_cleanup(temp_dir: Path):
    """只在临时目录已清空时才删除，避免误删仍停留在里面的文件"""
    try:
        leftover = [p.name for p in temp_dir.iterdir() if p.name != TEMP_MANIFEST]
        if leftover:
            logger.warning(f"临时目录仍有 {len(leftover)} 个文件未归位，保留现场: {temp_dir}")
            return
        shutil.rmtree(temp_dir, ignore_errors=True)
    except OSError as e:
        logger.warning(f"清理临时目录失败: {e}")


def execute_rename_plan(target_dir: Path, plan):
    """按计划执行；任何一步失败都回滚还原，不会删除文件"""
    conflicts = check_plan_conflicts(target_dir, plan)
    if conflicts:
        return False, "\n".join(conflicts)

    todo = [(src, dst) for src, dst in plan
            if os.path.normcase(str(src)) != os.path.normcase(str(dst))]
    unchanged = len(plan) - len(todo)
    if not todo:
        return True, f"共 {len(plan)} 个文件，命名已符合规则，无需改动"

    temp_dir = temp_dir_for(target_dir)
    try:
        temp_dir.mkdir(parents=True, exist_ok=True)
        manifest = write_manifest(temp_dir, target_dir, todo)
    except OSError as e:
        return False, f"无法创建临时目录 {temp_dir}：{e}"

    moved, done = [], []
    try:
        # 第一阶段：全部搬到临时目录，腾空目标名
        for item, (src, _dst) in zip(manifest["items"], todo):
            temp_path = temp_dir / item["temp"]
            os.replace(str(src), str(temp_path))
            moved.append((temp_path, src.name))

        # 第二阶段：按序改成目标名
        for item, (src, dst) in zip(manifest["items"], todo):
            temp_path = temp_dir / item["temp"]
            if dst.exists():
                raise FileExistsError(f"目标文件已存在: {dst.name}")
            os.replace(str(temp_path), str(dst))
            done.append((dst, src.name))
            logger.info(f"重命名: {src.name} → {dst.name}")
    except Exception as e:
        logger.error(f"重命名过程中出错，开始回滚: {e}")
        restored, rb_errors = rollback(target_dir, done, moved)
        msg = f"{e}\n已回滚还原 {restored} 个文件"
        if rb_errors:
            msg += "，但有文件未能还原（请手动处理）:\n" + "\n".join(rb_errors)
            return False, msg
        safe_cleanup(temp_dir)
        return False, msg

    safe_cleanup(temp_dir)
    msg = f"成功重命名 {len(done)} 个文件"
    if unchanged:
        msg += f"（另有 {unchanged} 个文件命名已符合规则，未改动）"
    return True, msg


def find_stale_temp(target_dir: Path):
    """查找上次中断残留的临时目录，返回 (路径, 清单或 None)"""
    for path in (temp_dir_for(target_dir), target_dir / ".rename_temp"):
        if not path.is_dir():
            continue
        manifest_path = path / TEMP_MANIFEST
        if manifest_path.exists():
            try:
                with open(manifest_path, "r", encoding="utf-8") as f:
                    return path, json.load(f)
            except Exception as e:
                logger.error(f"读取恢复清单失败: {e}")
                return path, None
        try:
            if any(path.iterdir()):
                return path, None
            path.rmdir()  # 空目录直接清掉
        except OSError:
            return path, None
    return None, None


def recover_stale_temp(target_dir: Path, temp_dir: Path, manifest):
    """按清单把中断时留在临时目录里的文件搬回原名"""
    items = (manifest or {}).get("items") or []
    if not items:
        return False, (f"临时目录缺少恢复清单，无法自动还原：\n{temp_dir}\n"
                       "请手动把里面的文件移回目标文件夹后再执行。")

    restored, errors = 0, []
    for item in items:
        temp_path = temp_dir / item.get("temp", "")
        orig_name = item.get("orig")
        if not orig_name or not temp_path.exists():
            continue
        try:
            if (target_dir / orig_name).exists():
                errors.append(f"原名已存在，跳过: {orig_name}")
                continue
            os.replace(str(temp_path), str(target_dir / orig_name))
            restored += 1
            logger.info(f"恢复: {item['temp']} → {orig_name}")
        except OSError as e:
            errors.append(f"{orig_name}: {e}")

    msg = f"已还原 {restored} 个文件"
    if errors:
        return False, msg + "，但有以下文件未能还原:\n" + "\n".join(errors)
    safe_cleanup(temp_dir)
    return True, msg


def rename_files_by_mtime(target_dir: Path, sort_method: str, numbering_format: str = "0010",
                          prefix: str = "", reverse: bool = False):
    """兼容入口：先建计划再执行"""
    plan, summary, error = build_rename_plan(target_dir, sort_method, numbering_format, prefix, reverse)
    if error:
        return False, error
    success, msg = execute_rename_plan(target_dir, plan)
    if not success:
        return False, msg
    return True, f"{msg}（{summary}）"

# ==============================
# GUI 主类
# ==============================
class RenameByMtimeGUI:
    def __init__(self, root):
        self.root = root
        self.root.title("🔢 文件重命名（按修改/创建/拍摄时间、文件名 → 可选编号格式）")
        self.root.resizable(True, True)

        self.config = load_config()
        self.setup_ui()
        # 按实际内容高度定尺寸，避免对比区/日志区被挤压
        self.root.update_idletasks()
        need_h = self.root.winfo_reqheight() + 8
        max_h = self.root.winfo_screenheight() - 100
        self.root.geometry(f"640x{max(600, min(need_h, max_h))}")

    def setup_ui(self):
        # 目标文件夹选择
        dir_frame = LabelFrame(self.root, text="📂 选择要处理的文件夹", padx=10, pady=8)
        dir_frame.pack(fill=X, padx=10, pady=5)
        self.dir_var = StringVar(value=self.config["target_dir"])
        Entry(dir_frame, textvariable=self.dir_var, font=("Consolas", 9)).pack(side=LEFT, fill=X, expand=True)
        Button(dir_frame, text="📁 浏览", command=self.browse_dir).pack(side=RIGHT, padx=(5, 0))

        # 排序方式选择
        sort_frame = LabelFrame(self.root, text="🔄 排序方式", padx=10, pady=8)
        sort_frame.pack(fill=X, padx=10, pady=5)
        self.sort_var = StringVar(value=REVERSE_SORT_MAP.get(self.config.get("sort_method", "mtime"), "修改时间"))
        sort_combo = ttk.Combobox(sort_frame, textvariable=self.sort_var, values=list(SORT_OPTIONS.keys()), state="readonly", width=15)
        sort_combo.pack(side=LEFT)
        Label(sort_frame, text="（默认：修改时间；时间并列时按文件名自然序）", font=("Arial", 8), fg="gray").pack(side=LEFT, padx=(5, 0))
        self.reverse_var = BooleanVar(value=bool(self.config.get("reverse", False)))
        Checkbutton(sort_frame, text="倒序", variable=self.reverse_var).pack(side=RIGHT)

        # 前缀输入
        prefix_frame = LabelFrame(self.root, text="✏️ 文件名前缀（可选）", padx=10, pady=8)
        prefix_frame.pack(fill=X, padx=10, pady=5)
        self.prefix_var = StringVar(value=self.config.get("prefix", ""))
        Entry(prefix_frame, textvariable=self.prefix_var, font=("Consolas", 9), width=30).pack(side=LEFT)
        Label(prefix_frame, text="示例：艺术感-  →  艺术感-001.xxx", font=("Arial", 8), fg="gray").pack(side=LEFT, padx=(8, 0))

        # 编号格式选择
        num_frame = LabelFrame(self.root, text="🔢 编号格式", padx=10, pady=8)
        num_frame.pack(fill=X, padx=10, pady=5)
        default_num_label = REVERSE_NUMBERING_MAP.get(self.config.get("numbering_format", "0010"), "0010, 0020, 0030...")
        self.num_var = StringVar(value=default_num_label)
        num_combo = ttk.Combobox(num_frame, textvariable=self.num_var, values=list(NUMBERING_OPTIONS.keys()), state="readonly", width=20)
        num_combo.pack(side=LEFT)
        Label(num_frame, text="（默认：0010, 0020...）", font=("Arial", 8), fg="gray").pack(side=LEFT, padx=(5, 0))

        # 操作按钮
        btn_frame = Frame(self.root)
        btn_frame.pack(pady=8)
        self.start_btn = Button(btn_frame, text="▶️ 开始重命名", command=self.start_rename, bg="#4CAF50", fg="white", width=15, height=2)
        self.start_btn.pack()

        # 命名前后对比预览（只看前 15 条，足够确认顺序对不对）
        preview_frame = LabelFrame(self.root, text="🔍 命名对比预览（仅显示前 15 条）", padx=10, pady=8)
        preview_frame.pack(fill=X, padx=10, pady=5)
        self.compare_summary_var = StringVar(value="（点击「开始重命名」后显示前 15 条对比）")
        Label(preview_frame, textvariable=self.compare_summary_var, anchor=W, justify=LEFT,
              wraplength=570, font=("Arial", 8), fg="gray").pack(fill=X, pady=(0, 4))
        tree_box = Frame(preview_frame)
        tree_box.pack(fill=X)
        self.compare_tree = ttk.Treeview(tree_box, columns=("idx", "old", "new"), show="headings", height=8)
        self.compare_tree.heading("idx", text="#")
        self.compare_tree.heading("old", text="原文件名")
        self.compare_tree.heading("new", text="新文件名")
        self.compare_tree.column("idx", width=40, anchor=E, stretch=False)
        self.compare_tree.column("old", width=260, anchor=W)
        self.compare_tree.column("new", width=260, anchor=W)
        compare_scroll = ttk.Scrollbar(tree_box, orient=VERTICAL, command=self.compare_tree.yview)
        self.compare_tree.configure(yscrollcommand=compare_scroll.set)
        self.compare_tree.pack(side=LEFT, fill=BOTH, expand=True)
        compare_scroll.pack(side=RIGHT, fill=Y)

        # 日志显示
        log_frame = LabelFrame(self.root, text="📋 操作日志", padx=10, pady=8)
        log_frame.pack(fill=BOTH, expand=True, padx=10, pady=5)
        self.log_text = Text(log_frame, wrap=WORD, height=5, state=DISABLED, font=("Consolas", 9))
        self.log_text.pack(fill=BOTH, expand=True)
        log_scroll = Scrollbar(log_frame, orient=VERTICAL, command=self.log_text.yview)
        log_scroll.pack(side=RIGHT, fill=Y)
        self.log_text.config(yscrollcommand=log_scroll.set)

        # 状态栏
        self.status_var = StringVar(value="就绪")
        status_label = Label(self.root, textvariable=self.status_var, bd=1, relief=SUNKEN, anchor=W, fg="blue")
        status_label.pack(side=BOTTOM, fill=X)

    def parse_path(self, raw: str) -> Path:
        """解析路径，自动去除首尾引号/空格"""
        cleaned = raw.strip().strip('"').strip("'").strip()
        return Path(cleaned)

    def browse_dir(self):
        current = str(self.parse_path(self.dir_var.get()))
        folder = filedialog.askdirectory(title="选择要处理的文件夹", initialdir=current)
        if folder:
            self.dir_var.set(folder)

    def log_message(self, msg):
        self.log_text.config(state=NORMAL)
        self.log_text.insert(END, msg + "\n")
        self.log_text.see(END)
        self.log_text.config(state=DISABLED)
        logger.info(msg)

    def start_rename(self):
        raw_path = self.dir_var.get()
        target_dir = self.parse_path(raw_path)
        # 回写清洗后的路径到输入框
        self.dir_var.set(str(target_dir))
        sort_method = SORT_OPTIONS.get(self.sort_var.get(), "mtime")  # 映射到英文键
        numbering_format = NUMBERING_OPTIONS.get(self.num_var.get(), "0010")  # 映射到编号格式
        prefix = self.prefix_var.get().strip()
        reverse = bool(self.reverse_var.get())

        if not target_dir or not target_dir.exists():
            messagebox.showwarning("警告", "请选择一个有效的文件夹！")
            return

        # 保存配置（包含新增字段）
        current_config = {
            "target_dir": str(target_dir),
            "sort_method": sort_method,
            "numbering_format": numbering_format,
            "prefix": prefix,
            "reverse": reverse
        }
        save_config(current_config)

        # 上次中断残留的文件先处理掉，避免被覆盖或遗漏
        if not self.handle_stale_temp(target_dir):
            self.status_var.set("已中止")
            return

        # 先算好计划，确认后再动文件
        plan, summary, error = build_rename_plan(target_dir, sort_method, numbering_format, prefix, reverse)
        if error:
            self.render_compare_preview([])
            self.status_var.set("❌ 操作失败")
            self.log_message("❌ " + error)
            messagebox.showerror("错误", error)
            return

        self.render_compare_preview(plan, summary)
        self.log_message(f"开始处理文件夹: {target_dir}")
        self.log_message(summary)

        todo = [(s, d) for s, d in plan
                if os.path.normcase(str(s)) != os.path.normcase(str(d))]
        if not todo:
            self.status_var.set("✅ 无需处理")
            self.log_message(f"共 {len(plan)} 个文件，命名已符合规则，无需改动")
            messagebox.showinfo("提示", f"共 {len(plan)} 个文件，命名已符合规则，无需改动。")
            return

        if not self.show_preview(plan, summary):
            self.status_var.set("已取消")
            self.log_message("已取消：未确认预览结果")
            return

        # 禁用按钮，启动后台线程
        self.start_btn.config(state=DISABLED, text="🔄 处理中...")
        self.status_var.set("正在处理...")
        thread = threading.Thread(target=self.run_rename, args=(target_dir, plan), daemon=True)
        thread.start()

    def render_compare_preview(self, plan, summary="", limit=15):
        """刷新主窗口的命名前后对比，只显示前 limit 条"""
        self.compare_tree.delete(*self.compare_tree.get_children())
        if not plan:
            self.compare_summary_var.set("（点击「开始重命名」后显示前 15 条对比）")
            return
        for i, (src, dst) in enumerate(plan[:limit], start=1):
            self.compare_tree.insert("", END, values=(i, src.name, dst.name))
        tail = f"仅显示前 {limit} 条，完整清单见确认窗口" if len(plan) > limit else "已全部显示"
        self.compare_summary_var.set(f"{summary}｜{tail}" if summary else tail)

    def show_preview(self, plan, summary) -> bool:
        """重命名预览窗口，确认后才真正执行"""
        win = Toplevel(self.root)
        win.title("🔍 重命名预览（确认后才执行）")
        win.geometry("760x480")
        win.transient(self.root)
        win.grab_set()

        Label(win, text=summary, anchor=W, justify=LEFT, wraplength=730,
              font=("Microsoft YaHei", 9)).pack(fill=X, padx=10, pady=(10, 4))

        body = Frame(win)
        body.pack(fill=BOTH, expand=True, padx=10)
        tree = ttk.Treeview(body, columns=("idx", "old", "new"), show="headings")
        tree.heading("idx", text="#")
        tree.heading("old", text="原文件名")
        tree.heading("new", text="新文件名")
        tree.column("idx", width=50, anchor=E, stretch=False)
        tree.column("old", width=330, anchor=W)
        tree.column("new", width=330, anchor=W)
        vbar = ttk.Scrollbar(body, orient=VERTICAL, command=tree.yview)
        tree.configure(yscrollcommand=vbar.set)
        tree.pack(side=LEFT, fill=BOTH, expand=True)
        vbar.pack(side=RIGHT, fill=Y)
        for i, (src, dst) in enumerate(plan, start=1):
            tree.insert("", END, values=(i, src.name, dst.name))

        confirmed = {"ok": False}

        def on_ok():
            confirmed["ok"] = True
            win.destroy()

        btn_bar = Frame(win)
        btn_bar.pack(fill=X, pady=10)
        Button(btn_bar, text="✅ 确认执行", command=on_ok, bg="#4CAF50", fg="white", width=12).pack(side=RIGHT, padx=8)
        Button(btn_bar, text="取消", command=win.destroy, width=8).pack(side=RIGHT)
        win.protocol("WM_DELETE_WINDOW", win.destroy)
        self.root.wait_window(win)
        return confirmed["ok"]

    def handle_stale_temp(self, target_dir: Path) -> bool:
        """处理上次中断残留的临时目录，返回是否继续本次操作"""
        temp_dir, manifest = find_stale_temp(target_dir)
        if temp_dir is None:
            return True
        if manifest is None:
            self.log_message(f"⚠️ 发现无法自动恢复的临时目录: {temp_dir}")
            messagebox.showwarning(
                "发现残留文件",
                f"发现上次中断残留的临时目录：\n{temp_dir}\n\n"
                "里面可能还有未归位的文件。请先把它们移回目标文件夹并清空该目录，再重新运行。"
            )
            return False
        pending = sum(1 for item in manifest.get("items", [])
                      if (temp_dir / item.get("temp", "")).exists())
        if pending == 0:
            safe_cleanup(temp_dir)
            self.log_message("已清理上次残留的空临时目录")
            return True
        if not messagebox.askyesno(
            "发现上次未完成的文件",
            f"发现上次中断时留在临时目录里的 {pending} 个文件：\n{temp_dir}\n\n"
            "是否先把它们恢复成原来的文件名？\n（选择「否」将中止本次操作）"
        ):
            return False
        ok, msg = recover_stale_temp(target_dir, temp_dir, manifest)
        self.log_message(("✅ " if ok else "⚠️ ") + msg)
        if not ok:
            messagebox.showwarning("恢复未完全成功", msg)
        return True

    def run_rename(self, target_dir, plan):
        success, msg = execute_rename_plan(target_dir, plan)
        self.root.after(0, self.on_rename_complete, success, msg)

    def on_rename_complete(self, success, msg):
        self.start_btn.config(state=NORMAL, text="▶️ 开始重命名")
        if success:
            self.status_var.set("✅ 重命名完成！")
            self.log_message("✅ " + msg)
            messagebox.showinfo("成功", msg)
        else:
            self.status_var.set("❌ 操作失败")
            self.log_message("❌ " + msg)
            messagebox.showerror("错误", msg)

# ==============================
# 配置工具函数
# ==============================
def load_config():
    if CONFIG_PATH.exists():
        try:
            with open(CONFIG_PATH, 'r', encoding='utf-8') as f:
                cfg = json.load(f)
                for k, v in DEFAULT_CONFIG.items():
                    if k not in cfg:
                        cfg[k] = v
                return cfg
        except Exception as e:
            logger.error(f"加载配置失败: {e}")
    return DEFAULT_CONFIG.copy()

def save_config(config):
    try:
        with open(CONFIG_PATH, 'w', encoding='utf-8') as f:
            json.dump(config, f, ensure_ascii=False, indent=2)
        logger.info("配置已保存")
    except Exception as e:
        logger.error(f"保存配置失败: {e}")

# ==============================
# 主程序入口
# ==============================
if __name__ == "__main__":
    # 按要求引入 DB_CONFIG（即使不用）
    if DB_CONFIG_PATH.exists():
        try:
            with open(DB_CONFIG_PATH, 'r', encoding='utf-8') as f:
                _ = json.load(f)
        except:
            pass

    root = Tk()
    app = RenameByMtimeGUI(root)
    root.mainloop()
