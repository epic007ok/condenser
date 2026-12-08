"""CI check: press a real video, a song and a photo with the bundled ffmpeg.
Fails the build if anything errors or comes out bigger than the target."""
import importlib.machinery
import importlib.util
import os
import subprocess
import sys
import tempfile

import shutil

try:
    import imageio_ffmpeg
except ImportError:  # running outside CI
    imageio_ffmpeg = None

HERE = os.path.dirname(os.path.abspath(__file__))
src = os.path.join(HERE, "..", "condenser.py")
spec = importlib.util.spec_from_file_location("condenser", src, loader=importlib.machinery.SourceFileLoader("condenser", src))
c = importlib.util.module_from_spec(spec)
spec.loader.exec_module(c)

ff = os.environ.get("FFMPEG_EXE") or (imageio_ffmpeg.get_ffmpeg_exe() if imageio_ffmpeg else shutil.which("ffmpeg"))
e = c.Engine()
e.ffmpeg, e.ffprobe = ff, None
print("ffmpeg:", ff)
print("encoders in this ffmpeg:", {k: e.has_encoder(k) for k in ("h264_videotoolbox", "h264_amf", "h264_nvenc", "h264_qsv")})
print("hardware encoder that works here:", e.gpu() or "none (CPU will be used)")
print("H.265 for tight targets:", "libx265" if e.has_encoder("libx265") else "missing, H.264 is used instead")

d = tempfile.mkdtemp()
out = os.path.join(d, "out")
os.makedirs(out)

def make(name, args):
    p = os.path.join(d, name)
    subprocess.run([ff, "-hide_banner", "-loglevel", "error", "-y", *args, p], check=True)
    return p

clip = make("clip.mov", ["-f", "lavfi", "-i", "testsrc2=s=1920x1080:r=30:d=8", "-f", "lavfi", "-i",
                         "sine=f=440:d=8", "-c:v", "mjpeg", "-q:v", "3", "-c:a", "pcm_s16le"])
song = make("song.wav", ["-f", "lavfi", "-i", "sine=f=330:d=10", "-ac", "2"])
photo = make("photo.png", ["-f", "lavfi", "-i", "mandelbrot=s=2400x1600", "-frames:v", "1"])

failed = False

def run(path, **kw):
    global failed
    o = dict(level="Balanced", codec="libx264", max_res="auto", fps_cap=None, target_mb=0, out_dir=out,
             speed="instant", img_format="auto")
    o.update(kw)
    job = c.Job(path=path, kind=c.kind_of(path), size=os.path.getsize(path))
    try:
        r = e.condense(job, c.Options(**o), lambda *a, **k: None)
        size = os.path.getsize(r)
        ok = not o["target_mb"] or size <= o["target_mb"] * c.MB
        print(("OK  " if ok else "BIG "), os.path.basename(path), kw, c.fmt_size(job.size), "->", c.fmt_size(size))
        failed |= not ok
    except c.Skip as s:
        print("SKIP", os.path.basename(path), kw, s)
    except Exception as x:
        print("ERR ", os.path.basename(path), kw, repr(x))
        failed = True

run(clip)                                  # quality mode (hardware -q:v when available)
run(clip, target_mb=2)                     # fit a target
run(clip, target_mb=2, codec="libx265")    # H.265
run(clip, target_mb=2, speed="best")       # two-pass CPU
run(clip, target_mb=0.6, codec="auto")     # tight: Auto picks H.265 and two CPU passes
run(song)
run(photo, target_mb=0.5)
sys.exit(1 if failed else 0)
