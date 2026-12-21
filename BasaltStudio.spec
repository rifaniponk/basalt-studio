# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for building standalone Windows BasaltStudio.exe."""

from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_submodules

wv_datas, wv_bins, wv_hidden = collect_all("webview")
pn_datas, pn_bins, pn_hidden = collect_all("pythonnet")
clr_datas, clr_bins, clr_hidden = collect_all("clr_loader")

hiddenimports = (
    wv_hidden
    + pn_hidden
    + clr_hidden
    + collect_submodules("uvicorn")
    + collect_submodules("fastapi")
    + collect_submodules("starlette")
    + collect_submodules("anyio")
    + collect_submodules("backend")
    + ["httpx", "httpcore", "h11", "certifi", "tkinter", "tkinter.filedialog"]
)

datas = (
    wv_datas
    + pn_datas
    + clr_datas
    + collect_data_files("certifi")
    + [
        ("frontend", "frontend"),
        ("assets", "assets"),
    ]
)

binaries = wv_bins + pn_bins + clr_bins

a = Analysis(
    ["app.py"],
    pathex=["."],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["pytest", "numpy", "scipy", "matplotlib", "PIL", "cv2", "torch"],
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="BasaltStudio",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon="assets/basalt-studio.ico",
)
