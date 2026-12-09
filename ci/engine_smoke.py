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


def check(label, ok, detail=""):
    global failed
    print(("OK  " if ok else "FAIL"), label, detail)
    failed |= not ok


def length(path):
    r = subprocess.run([ff, "-hide_banner", "-i", path], capture_output=True, text=True)
    import re
    m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", r.stderr)
    return int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3]) if m else 0


O = lambda **k: c.Options(**{**dict(level="Balanced", codec="auto", max_res="auto", fps_cap=None, target_mb=0,
                                     out_dir=out, speed="instant", img_format="auto"), **k})
# trim: only 2 s to 5 s of the clip, fitted to a target
job = c.Job(path=clip, kind="Video", size=os.path.getsize(clip), trim=(2.0, 5.0))
r = e.condense(job, O(target_mb=1), lambda *a: None)
check("trimmed video", abs(length(r) - 3.0) < 0.3 and os.path.getsize(r) <= c.MB, f"{length(r):.2f} s, {c.fmt_size(os.path.getsize(r))}")
job = c.Job(path=song, kind="Audio", size=os.path.getsize(song), trim=(1.0, 4.0))
r = e.condense(job, O(), lambda *a: None)
check("trimmed song", abs(length(r) - 3.0) < 0.3, f"{length(r):.2f} s")
# the quality preview's 5-second sample
job = c.Job(path=clip, kind="Video", size=os.path.getsize(clip))
r = e._video(job, O(target_mb=0.6), lambda *a: None, sample=5)
check("5-second sample", abs(length(r) - 5.0) < 0.3, f"{length(r):.2f} s, plan {e.last_plan}")
os.remove(r)
# pictures for the trim window and the belt
check("filmstrip", bool(e.filmstrip(clip, 8.0)))
check("frame", bool(e.frame(clip, 3.0)))
m = e.motion(clip, "Video")
check("moving preview", bool(m), m and f"{m[1]}, {len(m[0])} bytes")
gif = make("spin.gif", ["-f", "lavfi", "-i", "testsrc2=s=200x150:r=10:d=2"])
check("GIF preview", bool(e.motion(gif, "Image")))

# the GIF and sticker maker: part of a video, squeezed under a limit
for fmt, limit in (("gif", 400 * 1024), ("sticker", 500 * 1024)):
    if fmt == "sticker" and not e.has_encoder("libwebp_anim"):
        print("INFO no libwebp_anim in this ffmpeg: stickers are unavailable, GIFs still work")
        continue
    dst = os.path.join(out, "clip." + ("webp" if fmt == "sticker" else "gif"))
    try:
        p, w, f = e.make_clip(clip, 1.0, 3.0, fmt, 480, 15, limit, dst, lambda *a: None)
        check(f"{fmt} maker", os.path.getsize(p) <= limit, f"{c.fmt_size(os.path.getsize(p))}, {w} px, {f} fps")
    except Exception as x:
        check(f"{fmt} maker", False, repr(x))

# PDFs: pictures inside get re-saved smaller, pages stay
if c.HAS_PDF:
    from PIL import Image
    big = Image.open(photo).convert("RGB")
    pdf = os.path.join(d, "scan.pdf")
    big.save(pdf, save_all=True, append_images=[big.rotate(90, expand=True)], quality=95)
    job = c.Job(path=pdf, kind=c.kind_of(pdf), size=os.path.getsize(pdf))
    try:
        r = e.condense(job, O(), lambda *a: None)
        with c.pikepdf.open(r) as chk:
            pages = len(chk.pages)
        check("PDF", job.kind == "PDF" and os.path.getsize(r) < job.size and pages == 2,
              f"{c.fmt_size(job.size)} -> {c.fmt_size(os.path.getsize(r))}, {pages} pages")
    except Exception as x:
        check("PDF", False, repr(x))
else:
    print("INFO pikepdf not installed: PDFs get zipped instead")

# iPhone photos (HEIC) come out as JPEG
try:
    import pillow_heif
    from PIL import Image, ImageFilter
    import random
    rnd = random.Random(1)
    noisy = Image.frombytes("RGB", (1200, 900), bytes(rnd.getrandbits(8) for _ in range(1200 * 900 * 3))).filter(ImageFilter.GaussianBlur(2))
    heic = os.path.join(d, "IMG_0001.HEIC")
    pillow_heif.from_pillow(noisy).save(heic, quality=90)
    job = c.Job(path=heic, kind=c.kind_of(heic), size=os.path.getsize(heic))
    r = e.condense(job, O(), lambda *a: None)
    check("HEIC photo", r.endswith(".jpg") and bool(e.thumbnail(heic, "Image")), os.path.basename(r))
except ImportError:
    print("INFO pillow-heif not installed: HEIC photos go through ffmpeg")
except Exception as x:
    check("HEIC photo", False, repr(x))

# the Convert, Fix and Clean tabs
def tab(path, **k):
    job = c.Job(path=path, kind=c.kind_of(path), size=os.path.getsize(path))
    try:
        return e.condense(job, O(**k), lambda *a: None), job
    except Exception as x:  # noqa: BLE001
        return repr(x), job

def streams(path):
    return [s.get("codec_name") for s in e.probe(path).get("streams", [])]

for fmt in ("mp4", "mkv"):
    r, j = tab(clip, mode="convert", conv_video=fmt)
    check(f"convert video to {fmt}", r.endswith("." + fmt) and "h264" in streams(r) or fmt == "mkv" and r.endswith(".mkv"), f"{r} {j.action}")
for fmt in ("mp3", "m4a", "wav"):
    r, j = tab(clip, mode="convert", conv_video=fmt)
    check(f"video sound to {fmt}", r.endswith("." + fmt) and len(streams(r)) == 1, r)
r, j = tab(song, mode="convert", conv_audio="flac")
check("song to flac", r.endswith(".flac"), r)
if e.has_encoder("libvpx-vp9"):
    r, j = tab(clip, mode="convert", conv_video="webm")
    check("convert video to webm", r.endswith(".webm") and "vp9" in streams(r), r)
else:
    print("INFO no libvpx-vp9 in this ffmpeg: WebM is unavailable")
r, j = tab(photo, mode="convert", conv_photo="jpg")
check("photo to jpg", r.endswith(".jpg"), r)
r, j = tab(clip, mode="fix", fix_rotate=90, fix_crop="9:16")
v = [s for s in e.probe(r)["streams"] if s.get("codec_type") == "video"][0] if r.endswith(".mp4") else {}
check("fix video: turn and crop", v.get("width", 0) < v.get("height", 0), f"{v.get('width')}x{v.get('height')} {j.action}")
r, j = tab(photo, mode="fix", fix_crop="1:1")
from PIL import Image
check("fix photo: square", r.endswith(".png") and Image.open(r).size[0] == Image.open(r).size[1], r)
tagged = make("tagged.mp4", ["-i", clip, "-t", "2", "-c:v", "libx264", "-c:a", "aac", "-metadata", "location=+40.7-074.0/",
                             "-metadata", "title=secret"])
r, j = tab(tagged, mode="clean")
tags = e.probe(r).get("format", {}).get("tags", {}) if r.endswith(".mp4") else {"error": r}
check("clean video", "location" not in tags and "title" not in tags, tags)
ex = Image.Exif(); ex[0x0112] = 6; ex[0x8825] = {1: "N", 2: (40.0, 0.0, 0.0)}
gpsjpg = os.path.join(d, "gps.jpg")
Image.open(photo).convert("RGB").save(gpsjpg, quality=85, exif=ex.tobytes())
r, j = tab(gpsjpg, mode="clean")
check("clean photo", r.endswith(".jpg") and dict(Image.open(r).getexif()) == {0x0112: 6}, r)

# Mac: the Finder Quick Action is a valid workflow that runs
if sys.platform == "darwin":
    services = tempfile.mkdtemp()
    marker = os.path.join(d, "qa.txt")
    c.mac_quick_action(True, None, services, command=f'for f in "$@"; do echo "$f" >> "{marker}"; done')
    wf = os.path.join(services, "Compress with Condenser.workflow")
    lint = subprocess.run(["plutil", "-lint", os.path.join(wf, "Contents", "Info.plist"),
                           os.path.join(wf, "Contents", "document.wflow")], capture_output=True, text=True)
    check("Quick Action plists", lint.returncode == 0, lint.stdout.strip())
    try:
        run_ = subprocess.run(["automator", "-i", photo, wf], capture_output=True, text=True, timeout=60)
        got = open(marker).read() if os.path.exists(marker) else ""
        print("INFO Quick Action run:", run_.returncode, (run_.stderr or "").strip()[-300:], "->", got.strip() or "(nothing)")
    except Exception as x:  # informational: automator may not run on CI machines
        print("INFO Quick Action run skipped:", x)
sys.exit(1 if failed else 0)
