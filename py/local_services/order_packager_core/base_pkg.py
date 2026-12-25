# -*- coding: utf-8 -*-
"""门诊打包基础资源包获取：订单目录里没有 -FE.zip 时的两级兜底。

优先级（用户拍板规则，2026-12）：
  1. 订单目录内找（menz prefill 原逻辑，本模块不重复）
  2. 历史订单：同项目类型 + 只按医院名匹配（不带订单号），取时间最近且 zip 仍存在的一条
  3. 通用版 SVN：https://10.1.1.120/svn/智慧门诊/YM-801S/发版目录/1.迭代版本
     版本目录名必须恰好是本次分支推出来的版本号（1.5.6.02001 这类子版本目录不参与），
     其「前端」子目录下按类型前缀取 YM-801S-{TLSS|KIOSKS|OSCS}-V{version}.01001-FE.zip

约定：
- 历史包文件已不在本地 → 直接跳到通用版，不尝试远程补拉
- 下载落点是订单目录外的缓存目录（系统临时目录下 menz_base_pkg），打包结束即删
- 不自动取用：/api/base/source 只给出候选，页面弹窗由用户点确认后才 acquire
"""
import re
import shutil
import tempfile
from datetime import datetime
from pathlib import Path

from fastapi import HTTPException

from . import util, vcs
from .profiles.menz import BASE_ZIP_SUFFIX, PROJECT_KINDS, kind_rule

# 通用版基础包所在的 SVN 迭代版本根（svn 凭据走本机缓存，已实测可访问）
COMMON_ITER_URL = "https://10.1.1.120/svn/智慧门诊/YM-801S/发版目录/1.迭代版本"
CACHE_ROOT = Path(tempfile.gettempdir()) / "menz_base_pkg"

_ORDER_NO_RE = re.compile(r"^\d{4}-\d{3,}")


def hospital_of(text):
    """「2026-2484广西壮族自治区南溪山医院」→「广西壮族自治区南溪山医院」。"""
    return _ORDER_NO_RE.sub("", str(text or "").strip()).strip()


def _name_match(a, b):
    a, b = (a or "").lower(), (b or "").lower()
    return bool(a) and bool(b) and (a == b or a in b or b in a)


def _frontend_url(raw_dir):
    """raw_dir 是迭代版本目录的原始名（可能带后缀，如 1.5.1(25010887)）。"""
    return "%s/%s/前端" % (COMMON_ITER_URL, raw_dir)


def _pick_common(entries, version, prefix):
    """从迭代版本目录名里挑版本目录（恰好等于本次版本号优先，否则取最大的纯版本号目录），
    再在该目录的「前端」下按类型前缀找基础包。

    目录名形如「1.5.4/」或「1.5.1(25010887)/」；带括号后缀的，URL 必须用原始名。
    1.5.6.02001 这类子版本目录（四段号）不参与。
    返回 (version_str, exact, pkg_name, pkg_url)；找不到时后两位为 ("", "")。
    """
    cands = []   # (version_str, raw_dir)
    for name in entries:
        m = re.match(r"^(\d+\.\d+\.\d+)(\(.*\))?/$", name)
        if m:
            cands.append((m.group(1), m.group(0).rstrip("/")))

    def _key(v):
        return tuple(int(x) for x in v.split("."))

    exact = any(v == version for v, _ in cands)
    if exact:
        picked = next(rd for v, rd in cands if v == version)
        vstr = version
    else:
        best = max(cands, key=lambda t: _key(t[0])) if cands else None
        vstr, picked = (best if best else ("", ""))
    if not picked:
        return "", False, "", ""

    files = vcs.svn_list_remote(_frontend_url(picked)) or []
    want = "%sV%s" % (prefix, vstr)
    hits = [f for f in files
            if f.startswith(prefix) and f.endswith(BASE_ZIP_SUFFIX) and want in f]
    if not hits:
        hits = [f for f in files
                if f.startswith(prefix) and f.endswith(BASE_ZIP_SUFFIX)]
    pkg = hits[0] if hits else ""
    pkg_url = "%s/%s" % (_frontend_url(picked), pkg) if pkg else ""
    return vstr, exact, pkg, pkg_url


def _history_source(store, kind, hospital, prefix):
    """历史里同类型 + 同医院（只按医院名，不带订单号）、时间最近的一条，
    拿那次提交的成品包（output_dir/package_name）作为本次基础包；
    成品包不存在则退而用那条记录当时的 base_zip_path；两者都不在就跳过。"""
    for r in store.history():          # 已按时间倒序，首条即最近
        if r.get("project_kind") != kind:
            continue
        if not _name_match(hospital, hospital_of(r.get("order_info"))):
            continue
        cands = []
        if r.get("output_dir") and r.get("package_name"):
            cands.append(Path(r["output_dir"]) / r["package_name"])
        if r.get("base_zip_path"):
            cands.append(Path(r["base_zip_path"]))
        for zp in cands:
            zp = str(zp)
            if zp.lower().endswith(BASE_ZIP_SUFFIX.lower()) and Path(zp).is_file() \
                    and Path(zp).name.startswith(prefix):
                return {"zip_path": zp, "zip_name": Path(zp).name,
                        "order_info": r.get("order_info", ""),
                        "timestamp": r.get("timestamp", "")}
    return {}


def locate_source(cfg, store, params):
    """给出基础包候选：先历史后通用版（通用版要 svn list 两次，历史命中就不查了）。"""
    kind = params.get("project_kind") or next(iter(PROJECT_KINDS))
    rule = kind_rule(kind)
    prefix = rule["zip_prefix"]
    hospital = hospital_of(params.get("order_info")) or hospital_of(params.get("keyword"))
    version = str(params.get("version") or "").strip()

    history = _history_source(store, kind, hospital, prefix)
    common = {}
    if not history:
        try:
            entries = vcs.svn_list_remote(COMMON_ITER_URL)
        except Exception:
            entries = None
        if entries is None:
            common = {"error": "无法访问通用版目录（svn list 失败，检查网络/凭据）：%s"
                              % COMMON_ITER_URL}
        else:
            picked, exact, pkg, pkg_url = _pick_common(entries, version, prefix)
            if not picked:
                common = {"error": "通用版没有 %s 版本目录（子版本目录不参与），"
                                   "请手动选择基础包" % (version or "(未填版本)")}
            elif not pkg:
                common = {"error": "通用版 %s/前端 下没有 %s****%s 基础包"
                          % (picked, prefix, BASE_ZIP_SUFFIX),
                          "version": picked, "version_exact": exact}
            else:
                common = {"svn_url": pkg_url, "name": pkg, "version": picked,
                          "version_exact": exact}
    has = "history" if history else ("common" if common.get("svn_url") else "none")
    return {"kind": kind, "zip_prefix": prefix, "hospital": hospital,
            "version": version, "history": history, "common": common, "has": has}


def acquire(svn_url, name):
    """svn export 通用版基础包到缓存目录（订单目录外），返回本地路径与大小。"""
    if not svn_url or not name:
        raise HTTPException(400, "缺少通用版包地址")
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    dest_dir = CACHE_ROOT / ts
    dest_dir.mkdir(parents=True, exist_ok=True)
    target = dest_dir / name
    try:
        rc, _out, err = util.run_capture(["svn", "export", "--force", svn_url, str(target)],
                                         timeout=600)
    except Exception as e:
        shutil.rmtree(str(dest_dir), ignore_errors=True)
        raise HTTPException(400, "svn export 异常：%s" % e)
    if rc != 0 or not target.is_file():
        shutil.rmtree(str(dest_dir), ignore_errors=True)
        raise HTTPException(400, "svn export 下载失败：%s%s"
                            % (svn_url, ("（%s）" % err) if err else ""))
    size = target.stat().st_size
    return {"zip_path": str(target), "zip_name": name, "size": size,
            "size_str": util.human_size(size), "from": "common", "cached": True}


def cleanup(zip_path):
    """打包结束后删除缓存里用过的基础包（只动缓存目录内的文件，父目录空了顺手删）。"""
    try:
        p = Path(zip_path or "")
        if not p.is_file() or CACHE_ROOT not in p.parents:
            return False
        p.unlink()
        parent = p.parent
        if parent != CACHE_ROOT and not any(parent.iterdir()):
            parent.rmdir()
        return True
    except Exception:
        return False


def attach_base_pkg_routes(app, profile, store):
    """仅门诊挂载：/api/base/source 查候选，/api/base/acquire 确认后才下载。"""

    @app.post("/api/base/source")
    def base_source(data: dict):
        cfg = store.load()
        return locate_source(cfg, store, data or {})

    @app.post("/api/base/acquire")
    def base_acquire(data: dict):
        return acquire((data or {}).get("svn_url", ""), (data or {}).get("name", ""))
