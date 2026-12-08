# -*- mode: python ; coding: utf-8 -*-
# PyInstaller onedir spec（照抄 msui 仓 examples/minimal/app.spec，只改入口
# 与 name）。关键点：对 msui 的资源与元数据**零配置**——tokens.css /
# base.css / tokens-light.css / theme.js / runlog.js / dist-info 全由 msui 包自带的 pyinstaller40
# hook 收齐。
# datas 只声明自己持有的页面目录。
# name 必须是 Tool_Counter：产物目录 dist/Tool_Counter/ 与 miniprog.toml
# 的 entry = "Tool_Counter.exe" 都钉在这个名字上（接入契约 §2）。
import os
from PyInstaller.utils.hooks import copy_metadata

a = Analysis(
    [os.path.join(SPECPATH, "counter.py")],
    pathex=[],
    binaries=[],
    datas=[(os.path.join(SPECPATH, "pages"), "pages"), (os.path.join(SPECPATH, "pyproject.toml"), ".")] + copy_metadata("mskit"),
    hiddenimports=[],
    hookspath=[],
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)

# 开发机上冒烟落地过的 tokens.css / base.css / tokens-light.css / theme.js / runlog.js 副本
# （gitignored、但在盘上）会被 pages/ 整目录收集顺手带进产物——纯冗余：运行时
# copy_assets 每次启动都无条件覆盖，产物里那几份副本永远不会被用到。按目的地
# 路径剔掉；CI 的干净 checkout 本来就没有它们，此过滤不改变 CI 产物。
def _is_landed_asset(dest: str) -> bool:
    parts = dest.replace("\\", "/").split("/")
    return parts[0] == "pages" and parts[-1] in (
        "tokens.css", "base.css", "tokens-light.css", "theme.js", "runlog.js", "zoom.js", "ui.js",
    )

a.datas = [entry for entry in a.datas if not _is_landed_asset(entry[0])]

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Tool_Counter",
    debug=False,
    strip=False,
    upx=False,
    console=False,  # 窗口程序；冒烟只看退出码，不需要控制台
    # 任务栏/资源管理器/标题栏图标（全家风格约定：品牌红底板 + 白简笔符号，
    # 生成脚本 assets/make_icon.py 可整份照抄、只改 draw_symbol，
    # 约定见 msui README「图标」一节）。
    icon=os.path.join(SPECPATH, "assets", "icon.ico"),
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="Tool_Counter",
)
