# -*- mode: python ; coding: utf-8 -*-
# PyInstaller recipe for Condenser.app (run by "Build Condenser.command").
import os
import shutil
import stat

import imageio_ffmpeg
from PyInstaller.utils.hooks import collect_all

HERE = os.path.abspath(SPECPATH)

# ffmpeg: a self-contained build for this Mac's chip, bundled inside the app
ff_src = imageio_ffmpeg.get_ffmpeg_exe()
ff_dir = os.path.join(HERE, "build", "ffbin")
os.makedirs(ff_dir, exist_ok=True)
ff = os.path.join(ff_dir, "ffmpeg")
shutil.copy2(ff_src, ff)
os.chmod(ff, os.stat(ff).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

datas = [(os.path.join(HERE, "app"), "app"), (os.path.join(HERE, "condenser.icns"), ".")]
if os.path.exists(os.path.join(HERE, "build_info.json")):
    datas.append((os.path.join(HERE, "build_info.json"), "."))
binaries = [(ff, ".")]
hiddenimports = ["qrcode", "AppKit", "Foundation", "WebKit", "PyObjCTools.AppHelper", "certifi"]
for pkg in ("webview", "pillow_heif", "pikepdf", "certifi"):
    try:
        __import__(pkg)
    except ImportError:
        continue  # pillow_heif is optional
    d, b, h = collect_all(pkg)
    datas += d; binaries += b; hiddenimports += h

a = Analysis(
    [os.path.join(HERE, "condenser.py")],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["tkinter", "numpy", "PyQt5", "PyQt6", "PySide2", "PySide6", "gi", "cefpython3",
              "clr", "clr_loader", "pythonnet", "webview.platforms.winforms",
              "webview.platforms.edgechromium", "webview.platforms.mshtml", "webview.platforms.android"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="Condenser",
          console=False, upx=False, argv_emulation=False)
coll = COLLECT(exe, a.binaries, a.datas, upx=False, name="Condenser")
app = BUNDLE(
    coll,
    name="Condenser.app",
    icon=os.path.join(HERE, "condenser.icns"),
    bundle_identifier="app.condenser.mac",
    info_plist={
        "CFBundleDisplayName": "Condenser",
        "CFBundleShortVersionString": os.environ.get("CONDENSER_VERSION", "2.0"),
        "NSHighResolutionCapable": True,
        "LSMinimumSystemVersion": "11.0",
        "NSLocalNetworkUsageDescription": "Condenser shares files with phones and computers on your Wi-Fi.",
    },
)
