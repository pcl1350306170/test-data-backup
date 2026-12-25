# -*- coding: utf-8 -*-
"""
语音速记本 - 本地 JSON 快照（手动保存 / 只读读取）
- 固定保存到 voice_notes/backup/voice_notes.json（在仓库内，可提交；内容为 AES-GCM 密文）
- 加密格式与静态页 / ghsync 完全一致：{enc:'v1', alg:'AES-GCM', iterations, salt, iv, data}
- 加密口令复用 config.json → github.password
- 数据以 MySQL 为准；快照只是某一次的手动导出，读取不会写库
"""
import base64
import datetime
import json
import os

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

import db
import ghsync

BASE = os.path.dirname(os.path.abspath(__file__))
BACKUP_DIR = os.path.join(BASE, "backup")
BACKUP_PATH = os.path.join(BACKUP_DIR, "voice_notes.json")
PBKDF2_ITER = 150000


def _b64e(b):
    return base64.b64encode(b).decode("ascii")


def _password():
    """加密口令：沿用 GitHub 同步的加密口令（config.json → github.password）。"""
    return ((db.load_config().get("github") or {}).get("password") or "").strip()


def encrypt_payload(payload, password):
    salt, iv = os.urandom(16), os.urandom(12)
    key = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt,
                     iterations=PBKDF2_ITER).derive(password.encode("utf-8"))
    ct = AESGCM(key).encrypt(iv, json.dumps(payload, ensure_ascii=False).encode("utf-8"), None)
    return {"enc": "v1", "alg": "AES-GCM", "iterations": PBKDF2_ITER,
            "salt": _b64e(salt), "iv": _b64e(iv), "data": _b64e(ct)}


def save_snapshot():
    """把数据库全量导出并加密写入 backup/voice_notes.json（原子写入）。"""
    pwd = _password()
    if not pwd:
        raise ghsync.SyncError("未配置加密口令（config.json → github.password），无法加密保存快照")
    data = db.export_all()
    env = encrypt_payload(data, pwd)
    body = json.dumps(env, ensure_ascii=False, indent=2)
    os.makedirs(BACKUP_DIR, exist_ok=True)
    tmp = BACKUP_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(body)
    os.replace(tmp, BACKUP_PATH)
    notes = data.get("notes") or []
    return {"ok": True, "saved_at": data.get("exported_at") or db.now(), "path": BACKUP_PATH,
            "size": len(body.encode("utf-8")), "notes": len(notes),
            "categories": len(data.get("categories") or []), "tags": len(data.get("tags") or []),
            "encrypted": True}


def load_snapshot():
    """读取本地快照并解密（明文快照也兼容），返回 {saved_at, file_mtime, size, encrypted, path, data}。"""
    if not os.path.exists(BACKUP_PATH):
        raise ghsync.SyncError("尚未保存 JSON 快照，请先点击「保存 JSON 快照」")
    try:
        with open(BACKUP_PATH, "r", encoding="utf-8") as f:
            env = json.load(f)
    except Exception as e:
        raise ghsync.SyncError("快照文件读取失败：%s" % e)
    encrypted = isinstance(env, dict) and env.get("enc") == "v1"
    if encrypted:
        pwd = _password()
        if not pwd:
            raise ghsync.SyncError("未配置加密口令（config.json → github.password），无法解密快照")
        try:
            data = ghsync.decrypt_env(env, pwd)
        except ghsync.SyncError:
            raise ghsync.SyncError("快照解密失败：口令错误或文件已损坏")
    else:
        data = env
    mtime = datetime.datetime.fromtimestamp(os.path.getmtime(BACKUP_PATH)).strftime("%Y-%m-%d %H:%M:%S")
    saved_at = data.get("exported_at") if isinstance(data, dict) else ""
    return {"saved_at": saved_at or mtime, "file_mtime": mtime, "size": os.path.getsize(BACKUP_PATH),
            "encrypted": encrypted, "path": BACKUP_PATH, "data": data}
