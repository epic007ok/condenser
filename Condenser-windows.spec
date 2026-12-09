# -*- mode: python ; coding: utf-8 -*-
# PyInstaller recipe for the Windows app (run by .github/workflows/build.yml).
# ffmpeg: FFMPEG_EXE when set (a full build with NVIDIA/AMD/Intel encoders),
# otherwise the one from imageio-ffmpeg.
import os
import shutil

from PyInstaller.utils.hooks import collect_all

HERE = os.path.abspath(SPECPATH)

ff_src = os.environ.get("FFMPEG_EXE")
if not ff_src:
    import imageio_ffmpeg
    ff_src = imageio_ffmpeg.get_ffmpeg_exe()
ff_dir = os.path.join(HERE, "build", "ffbin")
os.makedirs(ff_dir, exist_ok=True)
ff = os.path.join(ff_dir, "ffmpeg.exe")
shutil.copy2(ff_src, ff)

datas = [(os.path.join(HERE, "app"), "app"), (os.path.join(HERE, "condenser.ico"), ".")]
if os.path.exists(os.path.join(HERE, "build_info.json")):
    datas.append((os.path.join(HERE, "build_info.json"), "."))
binaries = [(ff, ".")]
hiddenimports = ["qrcode", "clr_loader", "pythonnet", "certifi"]
for pkg in ("webview", "clr_loader", "pillow_heif", "pikepdf", "certifi"):
    try:
        __import__(pkg)
    except ImportError:
        continue
    d, b, h = collect_all(pkg)
    datas += d; binaries += b; hiddenimports += h

a = Analysis(
    [os.path.join(HERE, "condenser.py")],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["numpy", "pygame", "PIL.ImageQt", "tkinter", "PyQt5", "PyQt6", "PySide2", "PySide6", "gi",
              "cefpython3", "webview.platforms.cocoa", "webview.platforms.gtk", "webview.platforms.qt",
              "webview.platforms.android"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="Condenser", console=False, upx=False,
          icon=os.path.join(HERE, "condenser.ico"))
coll = COLLECT(exe, a.binaries, a.datas, upx=False, name="Condenser")
