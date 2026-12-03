# -*- coding: utf-8 -*-
"""病房订单打包 Web 服务 — FastAPI 入口，端口 8803。

业务实现全部在 order_packager_core（与门诊服务共用），本文件只做装配：
    profiles/ward.py   bash deploy.sh 流程、产物归位、旧包清理
    base_server.py     /api/* 路由与 SSE 进度推送

启动：python server.py  或双击 start.bat（Hub 托管时用 pythonw，不弹浏览器）
访问：http://127.0.0.1:8803
"""
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE_DIR.parent))          # py/local_services，用于 import 公共 core

from order_packager_core.base_server import create_app, run_server  # noqa: E402
from order_packager_core.profiles import ward as ward_profile       # noqa: E402
from order_packager_core.ward_upgrade import (WardUpgradeEngine,      # noqa: E402
                                              attach_ward_upgrade_routes)

DEFAULT_PORT = 8803

app = create_app(ward_profile.profile, BASE_DIR)

# 前端升级：独立引擎（与打包互不占用），本地解压 + SFTP 上传，路由 /api/upgrade/*
upgrade_engine = WardUpgradeEngine(ward_profile.profile, app.state.store)
attach_ward_upgrade_routes(app, ward_profile.profile, app.state.store, upgrade_engine)


@app.on_event("startup")
def _upgrade_startup():
    import asyncio
    upgrade_engine.set_loop(asyncio.get_running_loop())

if __name__ == "__main__":
    run_server(app, ward_profile.profile, BASE_DIR, DEFAULT_PORT)
