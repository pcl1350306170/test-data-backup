# -*- coding: utf-8 -*-
"""clinic-qccp-platform 开发模式构建脚本（由 Hub 的「编译并重启」调用）。

与 IDEA 里跑 QccpApplication-local 等价：mvn 把各模块编译到 target/classes，
再生成 java @argfile，启动时用 `java -cp ... com.yarward.QccpApplication` 直接跑
编译产物，不打 war 包。

为什么用 argfile：多模块依赖 jar 有上百个，classpath 拼进命令行会超 Windows
8191 字符上限；argfile 里路径统一写正斜杠，规避 argfile 把反斜杠当转义符。

产物：clinic-qccp-main/target/qccp-dev.argfile
"""
import os
import shutil
import subprocess
import sys

PROJECT = r"D:\CODE\Yarward\server\801S\clinic-qccp-platform"
MAIN_MODULE = "clinic-qccp-main"
MAIN_CLASS = "com.yarward.QccpApplication"
PROFILE = "local"

TARGET = os.path.join(PROJECT, MAIN_MODULE, "target")
CP_FILE = os.path.join(TARGET, "runtime-classpath.txt")
ARGFILE = os.path.join(TARGET, "qccp-dev.argfile")

# 同步等待型子进程不能叠 DETACHED_PROCESS，否则 .cmd 的输出会被丢成 0 字节
SYNC_FLAGS = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP


def log(msg):
    print(msg, flush=True)


def module_classes():
    """收集所有模块（含子模块）的 target/classes，排在 classpath 最前。

    本地仓库里没有装兄弟模块，reactor 内解析出来的就是这些目录；显式前置是为了
    让最新编译产物优先于仓库里可能存在的旧 jar。
    """
    found = []
    for root, dirs, _ in os.walk(PROJECT):
        if "target" not in dirs:
            continue
        dirs.remove("target")
        cand = os.path.join(root, "target", "classes")
        if os.path.isdir(cand):
            found.append(cand)
    return sorted(found)


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except AttributeError:
        pass

    mvn = shutil.which("mvn")
    if not mvn:
        log("[ERROR] 找不到 mvn，请确认已安装并加入 PATH")
        return 1

    # outputFile 用相对路径：-am 下每个模块各写自己 target 下的文件，
    # 于是 clinic-qccp-main/target/runtime-classpath.txt 一定是主模块的 classpath。
    args = ["-pl", MAIN_MODULE, "-am", "-DskipTests",
            "compile", "dependency:build-classpath",
            "-Dmdep.outputFile=target/runtime-classpath.txt",
            "-Dmdep.includeScope=runtime"]
    log("[1/3] mvn %s" % " ".join(args))
    proc = subprocess.run([mvn] + args, cwd=PROJECT, creationflags=SYNC_FLAGS)
    if proc.returncode != 0:
        log("[ERROR] mvn 退出码 %d，未生成 argfile" % proc.returncode)
        return proc.returncode

    if not os.path.isfile(CP_FILE):
        log("[ERROR] 没有生成 %s" % CP_FILE)
        return 1
    with open(CP_FILE, "r", encoding="utf-8") as f:
        raw = f.read().strip()
    if "clinic-qccp-boss-rest" not in raw:
        log("[ERROR] %s 不像主模块的 classpath（缺少 clinic-qccp-boss-rest），"
            "请检查 reactor 顺序" % CP_FILE)
        return 1

    log("[2/3] 组装 classpath")
    entries, seen = [], set()
    for p in module_classes() + [x for x in raw.split(os.pathsep) if x.strip()]:
        norm = os.path.normpath(p.strip())
        key = norm.lower()
        if key in seen:
            continue
        seen.add(key)
        entries.append(norm.replace("\\", "/"))
    log("      模块 classes %d 个，classpath 共 %d 项"
        % (len(module_classes()), len(entries)))

    log("[3/3] 写入 %s" % ARGFILE)
    with open(ARGFILE, "w", encoding="utf-8", newline="\n") as f:
        f.write("-cp\n")
        f.write('"%s"\n' % ";".join(entries))
        f.write("%s\n" % MAIN_CLASS)
        f.write("--spring.profiles.active=%s\n" % PROFILE)
    log("[OK] 编译完成，可用 java @%s 启动" % ARGFILE)
    return 0


if __name__ == "__main__":
    sys.exit(main())
