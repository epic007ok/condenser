"""
Condenser - a lightweight file shrinker.

  Videos  -> re-encoded to MP4 (H.264 or H.265) with ffmpeg
  Audio   -> re-encoded to AAC (.m4a)
  Images  -> re-saved as JPEG (or WebP when the image has transparency)
  PDFs    -> pictures inside re-saved smaller (pikepdf), streams recompressed
  Anything else -> zipped at maximum compression

Originals are never touched. If a result is not smaller than the original,
it is thrown away and the original is kept.

Share drawer: send files to phones/computers on the same Wi-Fi (link + QR
code, works both ways), Bluetooth (Windows) / AirDrop (Mac), or Google Drive.

The window is HTML/CSS/JS (app/) shown in Edge WebView2 through pywebview;
this file does all the work and talks to the page through the Api class.
"""

import os
import re
import sys
import html
import json
import time
import shutil
import queue
import socket
import secrets
import zipfile
import tempfile
import mimetypes
import threading
import subprocess
import collections
import webbrowser
import http.server
import urllib.parse
from dataclasses import dataclass

import webview
from webview.dom import DOMEventHandler

try:  # optional: better image handling (respects phone photo rotation)
    from PIL import Image, ImageOps
    HAS_PIL = True
except Exception:
    HAS_PIL = False

try:  # optional: iPhone HEIC/HEIF photos (pip install pillow-heif)
    from pillow_heif import register_heif_opener
    register_heif_opener()
except Exception:
    pass

try:  # optional: shrinking PDFs (pip install pikepdf)
    import pikepdf
    HAS_PDF = True
except Exception:
    HAS_PDF = False

try:  # optional: QR code in the Share window (pip install qrcode)
    import qrcode
    HAS_QR = True
except Exception:
    HAS_QR = False


# ----------------------------------------------------------------- settings --

APP_NAME = "Condenser"
MAX_INPUT_MB = 5000                      # per-file limit
MB = 1024 * 1024

VIDEO_EXTS = {
    ".mp4", ".m4v", ".mov", ".mkv", ".avi", ".wmv", ".flv", ".f4v", ".webm",
    ".mpg", ".mpeg", ".mpe", ".m2v", ".mp2", ".3gp", ".3g2", ".ts", ".mts",
    ".m2ts", ".vob", ".ogv", ".asf", ".divx", ".xvid", ".rm", ".rmvb",
    ".mxf", ".dv", ".y4m", ".hevc", ".h264", ".h265", ".264", ".265",
    ".qt", ".amv", ".nut", ".dav", ".mjpeg", ".mjpg",
}
AUDIO_EXTS = {
    ".wav", ".mp3", ".flac", ".m4a", ".aac", ".ogg", ".oga", ".opus", ".wma",
    ".aif", ".aiff", ".alac", ".ape", ".wv", ".ac3", ".eac3", ".dts", ".amr",
    ".mka", ".caf",
}
IMAGE_EXTS = {".jpg", ".jpeg", ".jfif", ".png", ".webp", ".bmp", ".tif", ".tiff",
              ".heic", ".heif", ".avif", ".gif"}

LEVELS = {
    #             CPU CRF          GPU quantizer   audio kbps            image quality
    "Light":    dict(x264=23, x265=26, hwq=22, audio=192, music=256, jpg=88, webp=88, avif=72, ffq=2, img_long=None),
    "Balanced": dict(x264=26, x265=28, hwq=26, audio=160, music=192, jpg=80, webp=80, avif=60, ffq=4, img_long=4096),
    "Maximum":  dict(x264=30, x265=32, hwq=31, audio=128, music=128, jpg=68, webp=68, avif=46, ffq=7, img_long=2560),
}
SPEEDS = ("instant", "best")
UNITS = {"KB": 1 / 1024, "MB": 1, "GB": 1024}   # target size units, as MB
PREF_DEFAULTS = {
    "sound": True, "volume": 70, "accent": "theme", "ui_scale": 100, "motion": "full",
    "tips": True, "tip_delay": 600, "suffix": "_condensed", "open_when_done": False,
    "thumbs": True, "confirm_clear": True, "auto_update": True, "guide_done": False,
    "theme": "foundry", "context_menu": True, "motion_previews": True,
}
ACCENTS = ("theme", "yellow", "orange", "lime", "cyan", "pink")
# theme -> (window background, title bar, title text, dark). The page has the full palettes
THEME_CHROME = {
    "foundry": ("#24272b", "#1a1c1f", "#f1efe8", True), "midnight": ("#10172e", "#0a0f1f", "#e9efff", True),
    "synthwave": ("#1c0d30", "#13081f", "#fde9ff", True), "blueprint": ("#0f3a66", "#0b2b4c", "#f3f8ff", True),
    "toxic": ("#0c110a", "#060905", "#ecffe2", True), "copper": ("#22170f", "#181009", "#fff0e4", True),
    "carbon": ("#070707", "#000000", "#ffffff", True), "daylight": ("#eceae4", "#f9f8f4", "#1c1b18", False),
    "arctic": ("#e6edf4", "#f6f9fc", "#14202e", False), "sakura": ("#fbecf1", "#fff8fa", "#3b1b2a", False),
}
THEMES = tuple(THEME_CHROME)
IMG_FORMATS = ("auto", "webp", "avif")
# what the press does: the tabs above the settings
MODES = ("compress", "convert", "fix", "clean")
CONVERT_VIDEO = ("mp4", "mov", "mkv", "webm", "mp3", "m4a", "wav")   # the last three keep only the sound
CONVERT_AUDIO = ("mp3", "m4a", "wav", "flac")
CONVERT_PHOTO = ("jpg", "png", "webp")
FIX_ROTATE = (0, 90, 180, 270)            # degrees clockwise
FIX_CROP = ("", "9:16", "1:1", "4:5", "16:9")
CLEAN_WHAT = ("all", "location")
LEVEL_HELP = {
    "Light": "Best quality, smaller savings",
    "Balanced": "Good quality, big savings",
    "Maximum": "Smallest files, visible quality loss",
}
CODECS = {
    "Auto - H.265 when the target is tight": "auto",
    "H.264 - plays everywhere": "libx264",
    "H.265 - ~40% smaller, slower": "libx265",
}
RESOLUTIONS = {
    "Auto": "auto",
    "Keep original": None,
    "1440p": 1440,
    "1080p": 1080,
    "720p": 720,
    "480p": 480,
}

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
IS_MAC = sys.platform == "darwin"


# ------------------------------------------------------------------ helpers --

def fmt_size(n):
    n = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{int(n)} B" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


def fmt_dur(sec):
    sec = int(sec)
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02}:{s:02}" if h else f"{m}:{s:02}"


def to_float(v):
    try:
        f = float(v)
        return f if f > 0 else 0.0
    except (TypeError, ValueError):
        return 0.0


def to_rate(v):
    try:
        num, _, den = str(v).partition("/")
        return float(num) / float(den or 1)
    except (ValueError, ZeroDivisionError):
        return 0.0


def kind_of(path):
    ext = os.path.splitext(path)[1].lower()
    if ext in VIDEO_EXTS:
        return "Video"
    if ext in AUDIO_EXTS:
        return "Audio"
    if ext in IMAGE_EXTS:
        return "Image"
    if ext == ".pdf":
        return "PDF"
    return "File"


def find_tool(name):
    exe = name + (".exe" if os.name == "nt" else "")
    here = [os.path.dirname(os.path.abspath(sys.argv[0])), getattr(sys, "_MEIPASS", "")]
    if IS_MAC and getattr(sys, "frozen", False):
        contents = os.path.dirname(os.path.dirname(os.path.abspath(sys.executable)))
        here += [os.path.join(contents, "Resources"), os.path.join(contents, "Frameworks")]
    for d in here:
        if d:
            for p in (os.path.join(d, exe), os.path.join(d, "bin", exe)):
                if os.path.isfile(p):
                    return p
    found = shutil.which(name)
    if not found and IS_MAC:  # apps opened from Finder don't see Homebrew's PATH
        for d in ("/opt/homebrew/bin", "/usr/local/bin"):
            if os.path.isfile(os.path.join(d, name)):
                return os.path.join(d, name)
    return found


def _looks_flat(im):
    """True for screenshots, UI and drawings: long runs of identical pixels.
    Photos almost never repeat a pixel exactly, thanks to sensor noise."""
    from PIL import ImageChops
    if im.width < 8 or im.height < 8 or im.width * im.height > 60_000_000:
        return False
    rgb = im.convert("RGB")
    diff = ImageChops.difference(rgb, ImageChops.offset(rgb, 1, 0)).convert("L")
    return diff.histogram()[0] / (im.width * im.height) >= 0.5


def _pil_can(fmt):
    try:
        from PIL import features
        return bool(features.check(fmt.lower()))
    except Exception:
        return fmt in Image.SAVE


def reveal(path):
    if os.name == "nt":
        if os.path.isfile(path):
            subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
        else:
            os.startfile(path)
    elif IS_MAC:
        subprocess.Popen(["open", "-R", path] if os.path.isfile(path) else ["open", path])
    else:
        subprocess.Popen(["xdg-open", path if os.path.isdir(path) else os.path.dirname(path)])


@dataclass
class Options:
    level: str
    codec: str
    max_res: int | str | None
    fps_cap: int | None
    target_mb: float
    out_dir: str | None
    speed: str = "instant"
    img_format: str = "auto"
    mode: str = "compress"
    conv_video: str = "mp4"
    conv_audio: str = "mp3"
    conv_photo: str = "jpg"
    fix_rotate: int = 0
    fix_flip: bool = False
    fix_crop: str = ""
    clean_what: str = "all"


@dataclass
class Job:
    path: str
    kind: str
    size: int
    iid: str = ""
    state: str = "queued"
    out_path: str = ""
    new_size: int = 0
    message: str = ""
    trim: tuple | None = None   # (start, end) in seconds: press only that part of a video or song
    dest: str | None = None     # where the result goes when Save to is "next to originals" (pasted pictures)
    action: str = ""            # what was done, for Convert/Fix/Clean ("Now MP3", "Turned 90°")


class Cancelled(Exception):
    pass


class Skip(Exception):
    pass


# ------------------------------------------------------------------- engine --

class Engine:
    def __init__(self):
        self.ffmpeg = find_tool("ffmpeg")
        self.ffprobe = find_tool("ffprobe")
        self.cancel_event = threading.Event()
        self.current_out = None
        self._proc = None
        self._encoders = None
        self._gpu = None
        self._gpu_lock = threading.Lock()
        self.suffix = "_condensed"
        self.last_plan = {}

    # -- ffmpeg plumbing

    def has_encoder(self, name):
        if self._encoders is None:
            try:
                self._encoders = subprocess.run(
                    [self.ffmpeg, "-hide_banner", "-encoders"],
                    capture_output=True, text=True, encoding="utf-8",
                    errors="replace", creationflags=NO_WINDOW).stdout
            except OSError:
                self._encoders = ""
        return f" {name} " in self._encoders

    GPU_FAMILIES = (
        ("NVIDIA", "h264_nvenc", "hevc_nvenc"),
        ("AMD", "h264_amf", "hevc_amf"),
        ("Intel", "h264_qsv", "hevc_qsv"),
        ("Apple", "h264_videotoolbox", "hevc_videotoolbox"),
    )

    def gpu(self):
        """The first hardware encoder family that actually works on this PC,
        as {"name", "h264", "hevc"}, or {} when there is none. Cached."""
        with self._gpu_lock:
            if self._gpu is not None:
                return self._gpu
            self._gpu = {}
            if self.ffmpeg:
                for name, h264, hevc in self.GPU_FAMILIES:
                    if not self.has_encoder(h264):
                        continue
                    try:
                        r = subprocess.run(
                            [self.ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                             "-i", "color=black:s=320x240:r=30:d=0.4", "-pix_fmt", "nv12",
                             "-c:v", h264, "-f", "null", "-"],
                            capture_output=True, timeout=20, creationflags=NO_WINDOW)
                    except (OSError, subprocess.TimeoutExpired):
                        continue
                    if r.returncode == 0:
                        self._gpu = {"name": name, "h264": h264,
                                     "hevc": hevc if self.has_encoder(hevc) else None}
                        break
            return self._gpu

    def probe(self, path):
        if not self.ffprobe:
            return self._probe_with_ffmpeg(path)
        r = subprocess.run(
            [self.ffprobe, "-v", "error", "-print_format", "json",
             "-show_format", "-show_streams", path],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            creationflags=NO_WINDOW)
        if r.returncode != 0:
            msg = (r.stderr or "").strip().splitlines()
            raise RuntimeError(msg[-1] if msg else "Could not read this file")
        return json.loads(r.stdout or "{}")

    def _probe_with_ffmpeg(self, path):
        """Read stream info from `ffmpeg -i` (used when ffprobe isn't around).
        Returns the same shape as ffprobe's JSON, for the fields we use."""
        if not self.ffmpeg:
            raise RuntimeError("ffmpeg not found")
        r = subprocess.run(
            [self.ffmpeg, "-hide_banner", "-nostdin", "-i", path],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            creationflags=NO_WINDOW)
        text = r.stderr or ""
        if "Input #0" not in text:
            lines = [l for l in text.strip().splitlines() if l.strip()]
            raise RuntimeError(lines[-1] if lines else "Could not read this file")
        info = {"format": {}, "streams": []}
        m = re.search(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)", text)
        if m:
            h, mi, s = m.groups()
            info["format"]["duration"] = str(int(h) * 3600 + int(mi) * 60 + float(s))
        m = re.search(r"Duration:.*?bitrate: (\d+) kb/s", text)
        if m:
            info["format"]["bit_rate"] = str(int(m.group(1)) * 1000)
        for line in text.splitlines():
            m = re.match(r"\s*Stream #\d+:\d+\S*: (Video|Audio|Subtitle|Data|Attachment): (\w+)(.*)", line)
            if not m:
                continue
            kind, codec, rest = m.groups()
            s = {"codec_type": kind.lower(), "codec_name": codec}
            br = re.search(r"(\d+) kb/s", rest)
            if br:
                s["bit_rate"] = str(int(br.group(1)) * 1000)
            if kind == "Audio":
                ch = re.search(r"\b(mono|stereo|[1-9]\.[01](?:\(\w+\))?|quad)\b", rest)
                if ch:
                    t = ch.group(1)
                    s["channels"] = 1 if t == "mono" else 2 if t == "stereo" else 4 if t == "quad" \
                        else sum(int(x) for x in re.findall(r"\d", t.split("(")[0]))
            if kind == "Video":
                if "(attached pic)" in rest:
                    s["disposition"] = {"attached_pic": 1}
                fps = re.search(r"([\d.]+) fps", rest) or re.search(r"([\d.]+) tbr", rest)
                if fps:
                    s["avg_frame_rate"] = fps.group(1)
                size = re.search(r"\b(\d{2,5})x(\d{2,5})\b", rest)
                if size:
                    s["width"], s["height"] = int(size.group(1)), int(size.group(2))
                # pixel format = 2nd top-level comma field, e.g. "h264 (High), yuv420p(tv), 1920x1080"
                parts, depth, cur = [], 0, ""
                for ch in codec + rest:
                    depth += (ch == "(") - (ch == ")")
                    if ch == "," and depth == 0:
                        parts.append(cur)
                        cur = ""
                    else:
                        cur += ch
                parts.append(cur)
                if len(parts) > 1:
                    s["pix_fmt"] = parts[1].strip().split("(")[0]
            info["streams"].append(s)
        return info

    def run_ffmpeg(self, args, duration, report, span=(0.0, 1.0), cwd=None, project=False):
        """Run ffmpeg, calling report(fraction, projected_bytes). When `project`
        is set, projected_bytes estimates the finished file from what has been
        written so far (None until there's enough to go on)."""
        cmd = [self.ffmpeg, "-hide_banner", "-nostdin", "-y", "-loglevel", "error",
               "-progress", "pipe:1", "-nostats", *args]
        errors = collections.deque(maxlen=20)
        proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            encoding="utf-8", errors="replace", creationflags=NO_WINDOW, cwd=cwd)
        self._proc = proc
        drain = threading.Thread(
            target=lambda: [errors.append(l.rstrip()) for l in proc.stderr],
            daemon=True)
        drain.start()
        a, b = span
        block = {}
        for line in proc.stdout:
            if self.cancel_event.is_set():
                break
            key, _, val = line.strip().partition("=")
            if key != "progress":
                block[key] = val
                continue
            # end of one progress block
            t = block.get("out_time_us") or block.get("out_time_ms") or ""
            if duration and t.isdigit():
                frac = min(int(t) / 1e6 / duration, 1.0)
                projected = None
                written = block.get("total_size", "")
                if project and written.isdigit() and frac > 0.04 and int(written) > 0:
                    projected = int(int(written) / frac)
                report(a + frac * (b - a), projected)
            block = {}
        if self.cancel_event.is_set() and proc.poll() is None:
            proc.kill()
        proc.wait()
        drain.join(timeout=2)
        self._proc = None
        if self.cancel_event.is_set():
            raise Cancelled()
        if proc.returncode != 0:
            msg = list(dict.fromkeys(e.strip() for e in errors if e.strip()))
            raise RuntimeError(" / ".join(msg[-2:]) if msg else f"ffmpeg failed ({proc.returncode})")

    def cancel(self):
        self.cancel_event.set()
        p = self._proc
        if p and p.poll() is None:
            try:
                p.kill()
            except OSError:
                pass

    def out_path(self, job, opts, ext, suffix=None, keep_ext=False):
        suffix = self.suffix if suffix is None else suffix
        folder = opts.out_dir or job.dest or os.path.dirname(job.path)
        name = os.path.basename(job.path)
        base = name if keep_ext else os.path.splitext(name)[0] + suffix
        path = os.path.join(folder, base + ext)
        n = 2
        while os.path.exists(path):
            path = os.path.join(folder, f"{base} ({n}){ext}")
            n += 1
        self.current_out = path
        return path

    # -- dispatch

    def condense(self, job, opts, report):
        self.current_out = None
        if job.kind not in ("File", "PDF") and not self.ffmpeg \
                and not (job.kind == "Image" and HAS_PIL):
            raise RuntimeError("ffmpeg is not installed")
        if opts.mode == "convert":
            return self._convert(job, opts, report)
        if opts.mode == "fix":
            return self._fix(job, opts, report)
        if opts.mode == "clean":
            return self._clean(job, opts, report)
        if job.kind == "Video":
            return self._video(job, opts, report)
        if job.kind == "Audio":
            return self._audio(job, opts, report)
        if job.kind == "Image":
            return self._image(job, opts, report)
        if job.kind == "PDF":
            return self._pdf(job, opts, report)
        return self._zip(job, opts, report)

    # -- video

    def _audio_plan(self, streams, kbps, mono=False):
        """ffmpeg args for the audio tracks plus the total kbps they will use.
        Tracks that are already AAC/MP3 at or under the wanted rate are
        copied untouched, so they lose nothing."""
        if not streams:
            return [], 0
        args, total = [], 0
        for i, a in enumerate(streams):
            ch = a.get("channels") or 2
            one = mono or ch < 2
            want = kbps if not one or mono else max(32, int(kbps * 0.7) // 16 * 16)
            src = int(to_float(a.get("bit_rate")) / 1000)
            if a.get("codec_name") in ("aac", "mp3") and 0 < src <= want * 1.1 and (ch < 2 or not mono):
                args += [f"-c:a:{i}", "copy"]
                total += src
            else:
                args += [f"-c:a:{i}", "aac", f"-b:a:{i}", f"{want}k"]
                if mono and ch > 1:
                    args += [f"-ac:a:{i}", "1"]
                elif ch > 2:
                    args += [f"-ac:a:{i}", "2"]
                total += want
        return args, total

    # bits per pixel per frame each encoder needs, used to pick the size. Measured with VMAF on
    # grainy, detailed 1080p60 footage: a bigger picture with some softness beats a tiny sharp one
    BPP = {"libx264": 0.030, "libx265": 0.018, "h264_hw": 0.045, "hevc_hw": 0.030}
    RUNGS = (2160, 1440, 1080, 900, 720, 576, 540, 480, 432, 360, 288, 240)

    @staticmethod
    def _span(job, duration, sample=None):
        """The part of the file to press: (start, length, trimmed). A sample is a short
        piece from the middle of that part, used by the quality preview."""
        t0, t1 = 0.0, duration
        if job.trim and duration:
            t0 = max(0.0, min(float(job.trim[0]), duration))
            t1 = max(t0, min(float(job.trim[1]), duration))
        length = t1 - t0
        if sample and length > sample:
            return t0 + (length - sample) / 2, float(sample), True
        return t0, length, bool(job.trim) or bool(sample)

    @staticmethod
    def _src(path, start, length, cut):
        """ffmpeg input args for the part being pressed."""
        return ([*(["-ss", f"{start:.3f}"] if start > 0 else []), "-i", path,
                 *(["-t", f"{length:.3f}"] if cut else [])])

    def _video(self, job, opts, report, sample=None):
        """Press a video. With `sample` (seconds), press only that long a piece from the
        middle with the settings the whole video would get, into a temp file."""
        if opts.target_mb and job.size <= opts.target_mb * MB and not job.trim and not sample:
            raise Skip("Already under target size")
        info = self.probe(job.path)
        streams = info.get("streams", [])
        vids = [s for s in streams if s.get("codec_type") == "video"
                and not s.get("disposition", {}).get("attached_pic")]
        if not vids:
            raise RuntimeError("No video track found")
        v = vids[0]
        auds = [s for s in streams if s.get("codec_type") == "audio"]
        duration = to_float(info.get("format", {}).get("duration")) or to_float(v.get("duration"))
        start, length, cut = self._span(job, duration, sample)
        if job.trim and duration:
            duration = max(0.1, min(duration, job.trim[1]) - max(0.0, job.trim[0]))  # the budget is for the kept part
        lvl = LEVELS[opts.level]
        w, h = int(v.get("width") or 0), int(v.get("height") or 0)
        fps = to_rate(v.get("avg_frame_rate")) or to_rate(v.get("r_frame_rate")) or 30.0
        fps_out = opts.fps_cap if opts.fps_cap and fps > opts.fps_cap + 0.5 else fps
        target = opts.target_mb * MB if opts.target_mb else 0
        short = min(w, h) if w and h else 0

        # bitrate budget (target mode)
        v_kbps, tight = 0, False
        if target:
            if not duration:
                raise RuntimeError("Can't read video length for target size")
            total_kbps = target * 8 / 1000 * 0.955 / duration  # room for the container
            if total_kbps < 160:
                a_want = 32
            elif total_kbps < 300:
                a_want = 48
            elif total_kbps < 600:
                a_want = 64
            else:
                a_want = int(min(lvl["audio"], max(64, total_kbps * 0.12)))
            audio, a_kbps = self._audio_plan(auds, a_want, mono=total_kbps < 160)
            v_kbps = int(total_kbps - a_kbps)
            if v_kbps < 60:
                raise RuntimeError(f"{fmt_size(opts.target_mb * MB)} is too small for a {fmt_dur(duration)} video")
            # tight: the budget can't feed the original picture, so every bit has to count
            tight = bool(w and h and v_kbps * 1000 / (w * h * fps_out) < 0.10)
            # very tight: even a 540p picture would starve, so halve 60 fps to give each frame twice
            # the bits (measured: +15 VMAF at 10 min in 30 MB). With more room, keep the smooth motion
            if tight and fps_out > 31:
                k = min(short, 540) / short  # the picture scaled to 540p
                if v_kbps * 1000 / (w * k * h * k * fps_out) < 0.02:
                    half = fps_out / 2
                    fps_out = half if 23 < half <= 31 else 30.0
        else:
            audio, a_kbps = self._audio_plan(auds, lvl["audio"])

        # codec: Auto goes to H.265 when the budget is tight, where it looks far better
        want = opts.codec if opts.codec in ("libx264", "libx265") else ("libx265" if tight else "libx264")
        cpu_codec = want if self.has_encoder(want) else "libx264"
        family = "hevc" if want == "libx265" else "h264"
        if cpu_codec == "libx264":
            family = "hevc" if family == "hevc" and self.gpu().get("hevc") else "h264"
        # graphics chips go blocky at low bitrates: tight budgets always use the CPU, in two passes
        gpu = self.gpu().get(family) if opts.speed == "instant" and not tight else None
        two_pass = bool(target) and (tight or opts.speed == "best")

        # resolution: "auto" picks the largest size the bitrate can feed well
        cap = opts.max_res
        if cap == "auto":
            cap = None
            if target and short:
                bpp = self.BPP[cpu_codec] if not gpu else self.BPP[family + "_hw"]
                for c in self.RUNGS:
                    if c > short:
                        continue
                    sw, sh = (w * c / short, h * c / short)
                    if v_kbps * 1000 / (sw * sh * fps_out) >= bpp or c == self.RUNGS[-1]:
                        cap = c if c < short else None
                        break
            elif short > 1080 and opts.level != "Light":
                cap = 1080
        scale_needed = bool(cap and short > cap)
        k = cap / short if scale_needed else 1
        self.last_plan = {"codec": "H.265" if (gpu or cpu_codec) in ("libx265",) or str(gpu).startswith("hevc") else "H.264",
                          "width": int(round(w * k / 2) * 2), "height": int(round(h * k / 2) * 2),
                          "fps": round(fps_out, 2), "passes": 2 if two_pass and not gpu else 1,
                          "gpu": bool(gpu), "video_kbps": v_kbps, "duration": duration,
                          "start": start, "length": length}
        src = self._src(job.path, start, length, cut)
        if sample:
            fd, out = tempfile.mkstemp(prefix="condenser_sample_", suffix=".mp4")
            os.close(fd)
            self.current_out = out
        else:
            out = self.out_path(job, opts, ".mp4")
        maps = ["-map", "0:v:0"] + (["-map", "0:a?"] if auds else [])
        tail = ["-map_metadata", "0", "-sn", "-dn", "-movflags", "+faststart", out]

        # shortcut: the video track already fits, so only the audio/container changes
        src_v = int(to_float(v.get("bit_rate")) / 1000)
        if target and not scale_needed and fps_out == fps and v.get("codec_name") in ("h264", "hevc") \
                and 0 < src_v <= v_kbps and not cut:
            tag = ["-tag:v", "hvc1"] if v.get("codec_name") == "hevc" else []
            self.run_ffmpeg(["-i", job.path, *maps, "-c:v", "copy", *tag, *audio, *tail],
                            duration, report, project=True)
            if os.path.getsize(out) <= target:
                return out
            os.remove(out)

        vf = []
        if scale_needed:
            vf.append(f"scale='if(gt(iw,ih),-2,{cap})':'if(gt(iw,ih),{cap},-2)':flags=lanczos")
        else:
            vf.append("scale=trunc(iw/2)*2:trunc(ih/2)*2")
        if fps_out != fps:
            vf.append(f"fps={fps_out:.6g}")
        gop = max(1, round(fps_out * 10))  # a keyframe every 10 s: fewer bits spent on refreshes
        min_gop = max(1, round(fps_out))
        hw_decode = [True]

        def encode(codec, kbps, span=(0.0, 1.0)):
            hw = codec.endswith(("_amf", "_nvenc", "_qsv", "_videotoolbox"))
            pre = ["-hwaccel", "auto"] if hw_decode[0] and short > 1080 else []
            args = ["-vf", ",".join(vf + ["format=nv12" if hw else "format=yuv420p"]), "-c:v", codec]
            x265 = ["log-level=error"]
            if codec.startswith("hevc") or codec == "libx265":
                args += ["-tag:v", "hvc1"]
            if codec == "libx264":
                args += ["-profile:v", "high", "-aq-mode", "3", "-g", str(gop), "-keyint_min", str(min_gop)]
            if codec == "libx265":
                x265 += ["aq-mode=3", f"keyint={gop}", f"min-keyint={min_gop}"]
            if kbps and two_pass and not hw:
                # two passes: the most accurate size and the best looking
                # small outputs encode fast, so tight budgets can afford the slower presets
                slow = opts.speed == "best"
                preset = ({"libx264": "veryslow", "libx265": "medium"} if slow and tight else
                          {"libx264": "slow", "libx265": "fast"}).get(codec, "medium")
                with tempfile.TemporaryDirectory(prefix="condenser_", ignore_cleanup_errors=True) as td:
                    if codec == "libx265":
                        p = ["-x265-params", ":".join(x265 + ["pass=1", "stats=pass.log"])]
                        q = ["-x265-params", ":".join(x265 + ["pass=2", "stats=pass.log"])]
                    else:
                        p = ["-pass", "1", "-passlogfile", "pass"]
                        q = ["-pass", "2", "-passlogfile", "pass"]
                    mid = span[0] + (span[1] - span[0]) * 0.4
                    self.run_ffmpeg([*pre, *src, "-map", "0:v:0", *args, "-preset", preset,
                                     "-b:v", f"{kbps}k", *p, "-an", "-f", "null", os.devnull],
                                    length, report, span=(span[0], mid), cwd=td)
                    self.run_ffmpeg([*pre, *src, *maps, *args, "-preset", preset,
                                     "-b:v", f"{kbps}k", *q, *audio, *tail],
                                    length, report, span=(mid, span[1]), cwd=td, project=True)
                return
            if codec == "libx265":
                args += ["-x265-params", ":".join(x265)]
            if kbps:
                rate = ["-b:v", f"{kbps}k", "-maxrate", f"{int(kbps * 1.3)}k", "-bufsize", f"{kbps * 2}k"]
                if codec.endswith("_amf"):
                    args += ["-quality", "balanced", "-rc", "vbr_peak", *rate]
                elif codec.endswith("_nvenc"):
                    args += ["-preset", "p5", "-rc", "vbr", "-spatial-aq", "1", *rate]
                elif codec.endswith("_qsv"):
                    args += ["-preset", "medium", *rate]
                elif codec.endswith("_videotoolbox"):
                    args += ["-realtime", "0", *rate]
                else:
                    args += ["-preset", "fast", *rate]
            else:
                q = lvl["hwq"]
                if codec.endswith("_amf"):
                    args += ["-quality", "balanced", "-rc", "cqp", "-qp_i", str(q), "-qp_p", str(q + 1), "-qp_b", str(q + 3)]
                elif codec.endswith("_nvenc"):
                    args += ["-preset", "p5", "-rc", "vbr", "-cq", str(q), "-b:v", "0", "-spatial-aq", "1"]
                elif codec.endswith("_qsv"):
                    args += ["-preset", "medium", "-global_quality", str(q)]
                elif codec.endswith("_videotoolbox"):
                    # constant quality (Apple Silicon): quantizer 22/26/31 -> 68/58/46 on its 1-100 scale
                    args += ["-realtime", "0", "-q:v", str(round(max(30, min(80, 123 - q * 2.5))))]
                else:
                    crf = lvl["x264"] if codec == "libx264" else lvl["x265"]
                    args += ["-preset", "medium" if opts.speed == "best" else "fast", "-crf", str(crf)]
            self.run_ffmpeg([*pre, *src, *maps, *args, *audio, *tail],
                            length, report, span=span, project=True)

        def encode_safely(codec, kbps, span=(0.0, 1.0)):
            try:
                encode(codec, kbps, span)
            except RuntimeError:
                if not (hw_decode[0] and short > 1080) or self.cancel_event.is_set():
                    raise
                hw_decode[0] = False  # the graphics chip couldn't decode this file: decode on the CPU
                encode(codec, kbps, span)

        codec = gpu or cpu_codec
        try:
            encode_safely(codec, v_kbps)
        except RuntimeError:
            if codec == cpu_codec or self.cancel_event.is_set():
                raise
            codec = cpu_codec  # the GPU refused this file: do it on the CPU instead
            encode_safely(codec, v_kbps)

        self.last_plan["gpu"] = codec != cpu_codec
        if sample:
            return out
        # encoders can land a little high: tighten and redo
        budget = v_kbps
        for attempt in range(5):
            size = os.path.getsize(out)
            if not target or size <= target or self.cancel_event.is_set():
                break
            tighter = int(v_kbps * target / size * 0.96)
            if codec != cpu_codec and (attempt >= 2 or tighter < 50):
                # graphics chips have a bitrate floor they won't go under: let the CPU finish it
                codec, v_kbps = cpu_codec, int(budget * 0.97)
            elif tighter < 50:
                break
            else:
                v_kbps = tighter
            encode_safely(codec, v_kbps, span=(0.92, 1.0))
        return out

    # -- audio

    def _audio(self, job, opts, report):
        info = self.probe(job.path)
        auds = [s for s in info.get("streams", []) if s.get("codec_type") == "audio"]
        if not auds:
            raise RuntimeError("No audio track found")
        duration = to_float(info.get("format", {}).get("duration"))
        start, length, cut = self._span(job, duration)
        a = auds[0]
        ch = a.get("channels") or 2
        kbps = LEVELS[opts.level]["music"]
        if ch == 1:
            kbps = max(64, int(kbps * 0.7) // 16 * 16)
        src = int(to_float(a.get("bit_rate") or info.get("format", {}).get("bit_rate")) / 1000)
        if a.get("codec_name") in ("aac", "mp3", "opus", "vorbis") and 0 < src <= kbps * 1.1 and not cut:
            raise Skip("Already compact, original kept")
        out = self.out_path(job, opts, ".m4a")
        self.run_ffmpeg([*self._src(job.path, start, length, cut), "-map", "0:a:0", "-vn", "-c:a", "aac",
                         "-b:a", f"{kbps}k", *(["-ac", "2"] if ch > 2 else []),
                         "-map_metadata", "0", "-movflags", "+faststart", out],
                        length, report, project=True)
        return out

    # -- images

    def _image(self, job, opts, report):
        lvl = LEVELS[opts.level]
        target = opts.target_mb * MB if opts.target_mb else 0
        if target and job.size <= target:
            raise Skip("Already under target size")
        im = None
        if HAS_PIL:
            try:
                with Image.open(job.path) as src:
                    if getattr(src, "n_frames", 1) > 1:
                        raise Skip("Animated image - skipped")
                    im = ImageOps.exif_transpose(src)  # keep phone photos upright
                    im.load()
            except (Skip, Cancelled):
                raise
            except Exception:
                im = None
                if not self.ffmpeg:
                    raise
        if im is not None:
            return self._image_pil(job, opts, im, lvl, target, report)

        # formats Pillow can't read: let ffmpeg do a plain conversion
        info = self.probe(job.path)
        vids = [s for s in info.get("streams", []) if s.get("codec_type") == "video"]
        pix = vids[0].get("pix_fmt", "") if vids else ""
        alpha = any(t in pix for t in ("rgba", "bgra", "argb", "abgr", "ya", "yuva", "gbrap", "pal8"))
        if alpha and self.has_encoder("libwebp"):
            out = self.out_path(job, opts, ".webp")
            args = ["-i", job.path, "-frames:v", "1", "-c:v", "libwebp",
                    "-quality", str(lvl["webp"]), "-compression_level", "6", out]
        elif alpha:
            out = self.out_path(job, opts, ".png")
            args = ["-i", job.path, "-frames:v", "1", "-c:v", "png",
                    "-compression_level", "9", "-update", "1", out]
        else:
            out = self.out_path(job, opts, ".jpg")
            args = ["-i", job.path, "-frames:v", "1", "-c:v", "mjpeg",
                    "-q:v", str(lvl["ffq"]), "-update", "1", out]
        self.run_ffmpeg(args, 0, report)
        report(1.0, None)
        return out

    def _image_pil(self, job, opts, im, lvl, target, report):
        import io
        alpha = im.mode in ("RGBA", "LA", "PA") or (im.mode == "P" and "transparency" in im.info)
        im = im.convert("RGBA" if alpha else "RGB")
        if alpha and im.getchannel("A").getextrema()[0] == 255:
            alpha, im = False, im.convert("RGB")  # an alpha channel nobody uses
        report(0.1, None)

        # size: Auto trims huge photos a little; a chosen resolution caps the short side
        w, h = im.size
        if opts.max_res == "auto" and lvl["img_long"] and max(w, h) > lvl["img_long"]:
            k = lvl["img_long"] / max(w, h)
            im = im.resize((round(w * k), round(h * k)), Image.LANCZOS)
        elif isinstance(opts.max_res, int) and min(w, h) > opts.max_res:
            k = opts.max_res / min(w, h)
            im = im.resize((round(w * k), round(h * k)), Image.LANCZOS)

        # screenshots and graphics stay crisp as a reduced-palette PNG
        graphic = opts.img_format == "auto" and _looks_flat(im)

        fmt = opts.img_format
        if fmt == "auto":
            fmt = "webp" if alpha else "jpeg"
        if fmt == "avif" and not _pil_can("AVIF"):
            fmt = "webp"
        top_q = {"jpeg": lvl["jpg"], "webp": lvl["webp"], "avif": lvl["avif"]}[fmt]
        ext = {"jpeg": ".jpg", "webp": ".webp", "avif": ".avif"}[fmt]

        def encode(img, q):
            if self.cancel_event.is_set():
                raise Cancelled()
            buf = io.BytesIO()
            if fmt == "jpeg":
                img.save(buf, "JPEG", quality=q, optimize=True, progressive=True,
                         subsampling=0 if q >= 90 else 2)
            elif fmt == "webp":
                img.save(buf, "WEBP", quality=q, method=4)
            else:
                img.save(buf, "AVIF", quality=q, speed=7)
            return buf.getvalue()

        data = None
        if graphic:
            colors = 256 if opts.level != "Maximum" else 128
            pal = im.quantize(colors=colors, method=Image.Quantize.FASTOCTREE if alpha else Image.Quantize.MEDIANCUT,
                              dither=Image.Dither.NONE)
            buf = io.BytesIO()
            pal.save(buf, "PNG", optimize=True)
            if not target or buf.tell() <= target:
                data, ext = buf.getvalue(), ".png"
        report(0.3, None)

        if data is None and not target:
            data = encode(im, top_q)
        elif data is None:
            # find the best quality that fits; shrink the picture only if it must
            img = im
            for _ in range(5):
                lo, hi, best = 20, top_q, None
                while lo <= hi:
                    mid = (lo + hi) // 2
                    d = encode(img, mid)
                    if len(d) <= target * 0.985:
                        best, lo = d, mid + 1
                    else:
                        hi = mid - 1
                if best is not None:
                    data = best
                    break
                floor = len(encode(img, 20))
                k = max(0.3, (target * 0.9 / floor) ** 0.5)
                img = img.resize((max(16, round(img.width * k)), max(16, round(img.height * k))), Image.LANCZOS)
                report(0.6, None)
            if data is None:
                raise RuntimeError(f"Couldn't get this image under {fmt_size(opts.target_mb * MB)}")
        report(0.95, None)
        out = self.out_path(job, opts, ext)
        with open(out, "wb") as f:
            f.write(data)
        report(1.0, None)
        return out

    # -- previews

    def thumbnail(self, path, kind, edge=480):
        """A small JPEG of the picture (or a frame of the video), or None."""
        import io
        if kind == "Image" and HAS_PIL:
            try:
                with Image.open(path) as src:
                    im = ImageOps.exif_transpose(src)
                    im.thumbnail((edge, edge))
                    if im.mode in ("RGBA", "LA", "PA", "P"):
                        im = im.convert("RGBA")
                        bg = Image.new("RGB", im.size, (241, 239, 232))
                        bg.paste(im, mask=im.getchannel("A"))
                        im = bg
                    buf = io.BytesIO()
                    im.convert("RGB").save(buf, "JPEG", quality=80)
                    return buf.getvalue()
            except Exception:
                pass
        if not self.ffmpeg or kind not in ("Video", "Audio", "Image"):
            return None
        for seek in (["-ss", "1.5"], []) if kind == "Video" else ([],):
            try:
                r = subprocess.run(
                    [self.ffmpeg, "-hide_banner", "-loglevel", "error", *seek, "-i", path,
                     "-map", "0:v:0", "-frames:v", "1", "-vf", f"scale='min({edge},iw)':-2",
                     "-f", "image2pipe", "-c:v", "mjpeg", "-q:v", "5", "pipe:1"],
                    capture_output=True, timeout=20, creationflags=NO_WINDOW)
            except (OSError, subprocess.TimeoutExpired):
                return None
            if r.returncode == 0 and r.stdout:
                return r.stdout
        return None

    def motion(self, path, kind, edge=320, seconds=3.0):
        """A short looping clip of a video or animated GIF, as (bytes, mime), or None.
        Animated WebP where ffmpeg has it (small and sharp), otherwise an animated GIF."""
        if not self.ffmpeg:
            return None
        start = 0.0
        if kind == "Video":
            try:
                info = self.probe(path)
                dur = to_float(info.get("format", {}).get("duration"))
            except Exception:  # noqa: BLE001
                dur = 0
            if dur and dur < 1:
                return None
            start = min(dur * 0.1, 30.0) if dur > seconds + 1 else 0.0
        elif not path.lower().endswith(".gif"):
            return None
        size = f"scale='if(gt(iw,ih),min({edge},iw),-2)':'if(gt(iw,ih),-2,min({edge},ih))':flags=bicubic"
        if self.has_encoder("libwebp_anim"):
            vf, enc, mime = [f"fps=12,{size}"], ["-c:v", "libwebp_anim", "-lossless", "0", "-q:v", "55",
                                                  "-compression_level", "3", "-loop", "0", "-f", "webp"], "image/webp"
        else:
            vf = [f"fps=10,{size},split[a][b];[a]palettegen=max_colors=96[p];[b][p]paletteuse=dither=bayer"]
            enc, mime = ["-loop", "0", "-f", "gif"], "image/gif"
        try:
            r = subprocess.run(
                [self.ffmpeg, "-hide_banner", "-loglevel", "error",
                 *(["-ss", f"{start:.2f}"] if start else []), "-t", f"{seconds:.2f}", "-i", path,
                 "-map", "0:v:0", "-an", "-vf", vf[0], *enc, "pipe:1"],
                capture_output=True, timeout=60, creationflags=NO_WINDOW)
        except (OSError, subprocess.TimeoutExpired):
            return None
        if r.returncode != 0 or not r.stdout:
            return None
        return r.stdout, mime

    def frame(self, path, t, width=640, accurate=True):
        """One JPEG frame at t seconds, `width` pixels wide (upscaled too), or None."""
        if not self.ffmpeg:
            return None
        seek = ["-ss", f"{max(0.0, t):.3f}"] + ([] if accurate else ["-noaccurate_seek"])
        try:
            r = subprocess.run(
                [self.ffmpeg, "-hide_banner", "-loglevel", "error", *seek, "-i", path,
                 "-map", "0:v:0", "-frames:v", "1", "-vf", f"scale={width}:-2:flags=lanczos,format=yuvj420p",
                 "-f", "image2pipe", "-c:v", "mjpeg", "-q:v", "3", "pipe:1"],
                capture_output=True, timeout=30, creationflags=NO_WINDOW)
        except (OSError, subprocess.TimeoutExpired):
            return None
        return r.stdout if r.returncode == 0 and r.stdout else None

    def filmstrip(self, path, duration, n=12, height=64):
        """n frames spread over the video, side by side in one JPEG, or None."""
        if not self.ffmpeg or not duration:
            return None
        ins, chains = [], []
        for i in range(n):
            ins += ["-ss", f"{duration * (i + 0.5) / n:.3f}", "-noaccurate_seek", "-i", path]
            chains.append(f"[{i}:v:0]scale=-2:{height},setsar=1,trim=end_frame=1,setpts=0[f{i}]")
        graph = ";".join(chains) + ";" + "".join(f"[f{i}]" for i in range(n)) + f"hstack=inputs={n},format=yuvj420p"
        try:
            r = subprocess.run(
                [self.ffmpeg, "-hide_banner", "-loglevel", "error", *ins, "-filter_complex", graph,
                 "-frames:v", "1", "-f", "image2pipe", "-c:v", "mjpeg", "-q:v", "5", "pipe:1"],
                capture_output=True, timeout=60, creationflags=NO_WINDOW)
        except (OSError, subprocess.TimeoutExpired):
            return None
        return r.stdout if r.returncode == 0 and r.stdout else None

    # -- GIFs and stickers

    STICKER_EDGE = 512   # WhatsApp wants animated stickers exactly 512 x 512

    def make_clip(self, src, start, length, fmt, width, fps, target, out, report):
        """A looping GIF (fmt "gif") or animated WebP sticker (fmt "sticker") of `length`
        seconds of a video from `start`. Gets smaller (frame rate, size, quality) until it
        fits `target` bytes, if there is one. Returns (path, width, fps)."""
        if not self.ffmpeg:
            raise RuntimeError("ffmpeg is not installed")
        sticker = fmt == "sticker"
        if sticker and not self.has_encoder("libwebp_anim"):
            raise RuntimeError("This copy of ffmpeg can't make WebP stickers. Pick GIF instead.")
        self.current_out = out
        colors, quality = 256, 75
        if sticker:
            width = self.STICKER_EDGE
        seek = ["-ss", f"{max(0.0, start):.3f}", "-t", f"{length:.3f}", "-i", src, "-map", "0:v:0", "-an"]
        for attempt in range(7):
            report(0.0, attempt)
            if sticker:
                e = self.STICKER_EDGE
                vf = (f"fps={fps},scale={e}:{e}:force_original_aspect_ratio=decrease:flags=lanczos,"
                      f"pad={e}:{e}:(ow-iw)/2:(oh-ih)/2:color=black@0,format=yuva420p")
                args = [*seek, "-vf", vf, "-c:v", "libwebp_anim", "-lossless", "0", "-q:v", str(quality),
                        "-compression_level", "3", "-loop", "0", "-f", "webp", out]
            else:
                vf = (f"fps={fps},scale='min({width},iw)':-2:flags=lanczos,split[a][b];"
                      f"[a]palettegen=max_colors={colors}:stats_mode=diff[p];"
                      f"[b][p]paletteuse=dither=bayer:bayer_scale=4:diff_mode=rectangle")
                args = [*seek, "-vf", vf, "-loop", "0", "-f", "gif", out]
            self.run_ffmpeg(args, length, lambda f, _p: report(f, attempt))
            size = os.path.getsize(out)
            if not target or size <= target:
                report(1.0, attempt)
                return out, width, fps
            r = target / size
            if sticker:   # the size is fixed, so give up quality, then smoothness
                if quality > 35:
                    quality = max(30, quality - (25 if r < 0.6 else 15))
                elif fps > 8:
                    fps = max(8, int(fps * max(0.6, r)))
                else:
                    break
            else:
                if fps > 12 and r < 0.7:
                    fps = 12
                elif colors > 128 and r > 0.8:
                    colors = 128
                else:
                    width = max(120, int(width * min(0.92, max(0.5, r ** 0.5 * 0.94))))
                    if width == 120:
                        break
        os.remove(out)
        raise RuntimeError(f"Couldn't fit this under {fmt_size(target)}. Pick a shorter part.")

    # -- PDFs

    PDF_PLANS = {   # JPEG quality and longest picture edge (pixels) for pictures inside a PDF
        "Light": (85, 3000), "Balanced": (72, 2000), "Maximum": (55, 1400),
    }

    def _pdf(self, job, opts, report):
        if not HAS_PDF:
            raise Skip("PDF shrinking isn't available in this copy")
        target = opts.target_mb * MB if opts.target_mb else 0
        if target and job.size <= target:
            raise Skip("Already under target size")
        q, edge = self.PDF_PLANS[opts.level]
        plans = [(q, edge)]
        if target:  # harder steps, only used until it fits
            plans += [p for p in ((62, 1600), (50, 1300), (40, 1050), (32, 850), (25, 650)) if p[0] < q]
        best = None
        for n, (q, edge) in enumerate(plans):
            span = (n / len(plans), (n + 1) / len(plans)) if target else (0.0, 1.0)
            data, pictures = self._pdf_pass(job.path, q, edge, report, span)
            if best is None or len(data) < len(best):
                best = data
            if not target or len(best) <= target or not pictures:
                break
        out = self.out_path(job, opts, ".pdf")
        with open(out, "wb") as f:
            f.write(best)
        report(1.0, None)
        return out

    def _pdf_pass(self, path, quality, edge, report, span):
        """The PDF with its pictures re-saved, as bytes, plus how many pictures it has."""
        import io
        try:
            pdf = pikepdf.open(path)
        except pikepdf.PasswordError:
            raise Skip("Password-protected PDF, left as it is") from None
        with pdf:
            pics = [o for o in pdf.objects
                    if isinstance(o, pikepdf.Stream) and o.get("/Subtype") == "/Image"]
            masks = {o.SMask.objgen for o in pics if isinstance(o.get("/SMask"), pikepdf.Stream)}
            a, b = span
            for i, obj in enumerate(pics):
                if self.cancel_event.is_set():
                    raise Cancelled()
                report(a + (b - a) * 0.85 * i / len(pics), None)
                if obj.objgen not in masks:
                    self._pdf_picture(obj, quality, edge)
            try:
                pdf.remove_unreferenced_resources()
            except Exception:  # noqa: BLE001 - only a clean-up
                pass
            report(a + (b - a) * 0.9, None)
            buf = io.BytesIO()
            pdf.save(buf, compress_streams=True, recompress_flate=True,
                     object_stream_mode=pikepdf.ObjectStreamMode.generate)
            return buf.getvalue(), len(pics)

    @staticmethod
    def _pdf_picture(obj, quality, edge):
        """Re-save one picture inside a PDF as a smaller JPEG. Leaves anything unusual alone."""
        import io
        if obj.get("/ImageMask", False) or "/Mask" in obj or "/Decode" in obj:
            return False
        try:
            raw = len(obj.read_raw_bytes())
        except Exception:  # noqa: BLE001
            return False
        if raw < 16_000 or int(obj.get("/BitsPerComponent", 8)) == 1:
            return False
        filt = obj.get("/Filter")
        filters = {str(f) for f in filt} if isinstance(filt, pikepdf.Array) else {str(filt)} if filt else set()
        if filters & {"/JBIG2Decode", "/CCITTFaxDecode", "/JPXDecode"}:
            return False
        try:
            im = pikepdf.PdfImage(obj).as_pil_image()
        except Exception:  # noqa: BLE001 - colour spaces Pillow can't show
            return False
        if im.mode == "1":
            return False
        if im.mode not in ("RGB", "L"):
            im = im.convert("L" if im.mode in ("LA", "I", "I;16", "F") else "RGB")
        w, h = im.size
        if max(w, h) > edge:
            k = edge / max(w, h)
            im = im.resize((max(1, round(w * k)), max(1, round(h * k))), Image.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=quality, optimize=True)
        data = buf.getvalue()
        if len(data) >= raw * 0.9:
            return False
        obj.write(data, filter=pikepdf.Name.DCTDecode)
        obj.Width, obj.Height, obj.BitsPerComponent = im.width, im.height, 8
        obj.ColorSpace = pikepdf.Name.DeviceGray if im.mode == "L" else pikepdf.Name.DeviceRGB
        if "/DecodeParms" in obj:
            del obj["/DecodeParms"]
        return True

    # -- everything else

    # -- convert, fix and clean

    def _media(self, job, need_video=True):
        """Probe a video or song: (video stream or None, audio streams, duration, start, length, cut)."""
        info = self.probe(job.path)
        streams = info.get("streams", [])
        vids = [s for s in streams if s.get("codec_type") == "video"
                and not s.get("disposition", {}).get("attached_pic")]
        if need_video and not vids:
            raise RuntimeError("No video track found")
        v = vids[0] if vids else None
        auds = [s for s in streams if s.get("codec_type") == "audio"]
        duration = to_float(info.get("format", {}).get("duration")) or to_float((v or {}).get("duration"))
        start, length, cut = self._span(job, duration)
        return v, auds, duration, start, length, cut

    @staticmethod
    def _turned(v):
        """Is this video stored sideways, with a flag telling players to turn it (phone footage)?"""
        rot = 0
        for sd in v.get("side_data_list") or []:
            if "rotation" in sd:
                rot = int(to_float(sd.get("rotation")))
        rot = rot or int(to_float((v.get("tags") or {}).get("rotate")))
        return abs(rot) % 180 == 90

    @staticmethod
    def _crop_box(w, h, ratio, even=False):
        """Centred (x, y, width, height) of the largest `ratio` ("9:16") box inside w x h."""
        a, b = (int(x) for x in ratio.split(":"))
        if w * b > h * a:
            cw, ch = h * a / b, h
        else:
            cw, ch = w, w * b / a
        cw, ch = int(round(cw)), int(round(ch))
        if even:
            cw, ch = cw // 2 * 2, ch // 2 * 2
        return (w - cw) // 2, (h - ch) // 2, cw, ch

    def _convert(self, job, opts, report):
        ext = os.path.splitext(job.path)[1].lower().lstrip(".")
        ext = "jpg" if ext in ("jpeg", "jfif") else ext
        if job.kind == "Image":
            fmt = opts.conv_photo
            if ext == fmt:
                raise Skip(f"It's already {fmt.upper()}")
            job.action = f"Now {fmt.upper()}"
            return self._photo_out(job, opts, fmt, report, "", quality=93)
        if job.kind == "Video":
            fmt = opts.conv_video
            if fmt in ("mp3", "m4a", "wav"):
                job.action = f"Sound as {fmt.upper()}"
                return self._sound_out(job, opts, fmt, report)
            job.action = f"Now {'WebM' if fmt == 'webm' else fmt.upper()}"
            return self._video_as(job, opts, fmt, ext, report)
        if job.kind == "Audio":
            fmt = opts.conv_audio
            if ext == fmt:
                raise Skip(f"It's already {fmt.upper()}")
            job.action = f"Now {fmt.upper()}"
            return self._sound_out(job, opts, fmt, report)
        raise Skip("Convert works on videos, photos and songs")

    # what each container takes as it is; anything else is re-encoded (None: anything)
    KEEP_VIDEO = {"mp4": {"h264"}, "mov": {"h264", "hevc", "prores", "mjpeg"}, "webm": {"vp8", "vp9", "av1"}, "mkv": None}
    KEEP_AUDIO = {"mp4": {"aac", "mp3"}, "mov": {"aac", "mp3", "alac", "pcm_s16le", "pcm_s24le"},
                  "webm": {"opus", "vorbis"}, "mkv": None}

    def _video_as(self, job, opts, fmt, ext, report):
        v, auds, _, start, length, cut = self._media(job)
        vc = v.get("codec_name")
        keep_v = self.KEEP_VIDEO[fmt] is None or vc in self.KEEP_VIDEO[fmt]
        keep_a = self.KEEP_AUDIO[fmt] is None or {a.get("codec_name") for a in auds} <= self.KEEP_AUDIO[fmt]
        if ext == fmt and keep_v and keep_a and not cut:
            raise Skip(f"It's already {'WebM' if fmt == 'webm' else fmt.upper()}")
        if fmt == "webm" and not keep_v and not self.has_encoder("libvpx-vp9"):
            raise RuntimeError("This copy of ffmpeg can't make WebM videos")
        out = self.out_path(job, opts, "." + fmt, suffix="")
        args = [*self._src(job.path, start, length, cut), "-map", "0:v:0", "-map", "0:a?"]
        if fmt == "mkv":
            args += ["-map", "0:s?", "-c:s", "copy"]
        if keep_v and not cut:   # just a new box around the same picture: instant and lossless
            args += ["-c:v", "copy"]
            if vc == "hevc" and fmt in ("mp4", "mov"):
                args += ["-tag:v", "hvc1"]
        elif fmt == "webm":
            args += ["-c:v", "libvpx-vp9", "-crf", "31", "-b:v", "0", "-deadline", "realtime",
                     "-cpu-used", "8", "-row-mt", "1", "-tile-columns", "2", "-pix_fmt", "yuv420p"]
        else:
            args += ["-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2", "-c:v", "libx264", "-crf", "19",
                     "-preset", "fast", "-pix_fmt", "yuv420p"]
        if auds:
            if keep_a and not cut:
                args += ["-c:a", "copy"]
            elif fmt == "webm":
                args += ["-c:a", "libopus", "-b:a", "160k", "-ac", "2"]
            else:
                args += ["-c:a", "aac", "-b:a", "192k"]
        if fmt in ("mp4", "mov"):
            args += ["-movflags", "+faststart"]
        self.run_ffmpeg([*args, "-map_metadata", "0", out], length, report)
        return out

    def _sound_out(self, job, opts, fmt, report):
        """Save the sound of a video or song as MP3, M4A, WAV or FLAC."""
        _, auds, _, start, length, cut = self._media(job, need_video=False)
        if not auds:
            raise RuntimeError("This video has no sound" if job.kind == "Video" else "No audio track found")
        a = auds[0]
        ac, ch = a.get("codec_name"), a.get("channels") or 2
        out = self.out_path(job, opts, "." + fmt, suffix="")
        args = [*self._src(job.path, start, length, cut), "-map", "0:a:0", "-vn", "-sn", "-dn"]
        if fmt == "mp3":
            args += (["-c:a", "copy"] if ac == "mp3" and not cut else
                     ["-c:a", "libmp3lame", "-q:a", "2", *(["-ac", "2"] if ch > 2 else [])])
            args += ["-id3v2_version", "3"]
        elif fmt == "m4a":
            args += ["-c:a", "copy"] if ac == "aac" and not cut else ["-c:a", "aac", "-b:a", "256k"]
            args += ["-movflags", "+faststart"]
        elif fmt == "wav":
            args += ["-c:a", "pcm_s16le"]
        else:
            args += ["-c:a", "flac"]
        self.run_ffmpeg([*args, "-map_metadata", "0", out], length, report)
        return out

    def _photo_out(self, job, opts, fmt, report, suffix, change=None, quality=93, exif_mode="keep"):
        """Save a picture as JPG, PNG or WebP, upright, after an optional change (turn, crop).
        exif_mode: keep the camera info, drop only its location, or drop it all."""
        if not HAS_PIL:
            raise RuntimeError("Pictures need Pillow (pip install pillow)")
        src_ext = os.path.splitext(job.path)[1].lower()
        with Image.open(job.path) as src:
            if getattr(src, "n_frames", 1) > 1:
                raise Skip("Moving pictures are left as they are")
            exif = src.getexif()
            icc = src.info.get("icc_profile")
            im = ImageOps.exif_transpose(src)
            im.load()
        report(0.3, None)
        if change:
            im = change(im)
        report(0.6, None)
        if exif_mode == "none":
            exif = Image.Exif()
        elif exif_mode == "location" and 0x8825 in exif:
            exif.get_ifd(0x8825)
            del exif[0x8825]
        if 0x0112 in exif:
            exif[0x0112] = 1   # the picture itself is upright now
        kw = {"exif": exif.tobytes()} if len(exif) else {}
        if icc:
            kw["icc_profile"] = icc
        alpha = im.mode in ("RGBA", "LA", "PA") or (im.mode == "P" and "transparency" in im.info)
        out = self.out_path(job, opts, "." + fmt, suffix=suffix)
        if fmt == "jpg":
            if alpha:
                rgba = im.convert("RGBA")
                bg = Image.new("RGB", rgba.size, (255, 255, 255))
                bg.paste(rgba, mask=rgba.getchannel("A"))
                im = bg
            im.convert("RGB").save(out, "JPEG", quality=quality, optimize=True, **kw)
        elif fmt == "png":
            if im.mode not in ("RGB", "RGBA", "L", "LA", "P", "I;16"):
                im = im.convert("RGBA" if alpha else "RGB")
            im.save(out, "PNG", compress_level=6, **kw)
        else:
            lossless = src_ext in (".png", ".bmp", ".gif", ".tif", ".tiff")
            im.convert("RGBA" if alpha else "RGB").save(
                out, "WEBP", quality=quality, lossless=lossless, method=4, **kw)
        report(1.0, None)
        return out

    def _fix(self, job, opts, report):
        r, flip, crop = opts.fix_rotate, opts.fix_flip, opts.fix_crop
        job.action = " · ".join(x for x in (
            f"Turned {r}°" if r in (90, 270) else ("Upside down" if r == 180 else ""),
            "Mirrored" if flip else "", f"Cropped {crop}" if crop else "") if x)
        if job.kind == "Image":
            ext = os.path.splitext(job.path)[1].lower().lstrip(".")
            fmt = ext if ext in ("png", "webp") else "jpg"

            def change(im):
                if r:
                    im = im.transpose({90: Image.Transpose.ROTATE_270, 180: Image.Transpose.ROTATE_180,
                                       270: Image.Transpose.ROTATE_90}[r])
                if flip:
                    im = im.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
                if crop:
                    x, y, cw, ch = self._crop_box(im.width, im.height, crop)
                    im = im.crop((x, y, x + cw, y + ch))
                return im
            return self._photo_out(job, opts, fmt, report, "_fixed", change, quality=95)
        if job.kind != "Video":
            raise Skip("Fix works on videos and photos")
        v, auds, _, start, length, cut = self._media(job)
        w, h = int(v.get("width") or 0), int(v.get("height") or 0)
        if self._turned(v):
            w, h = h, w          # ffmpeg turns it upright before our filters run
        vf = []
        if r == 90:
            vf.append("transpose=clock")
        elif r == 270:
            vf.append("transpose=cclock")
        elif r == 180:
            vf.append("hflip,vflip")
        if r in (90, 270):
            w, h = h, w
        if flip:
            vf.append("hflip")
        if crop and w and h:
            x, y, cw, ch = self._crop_box(w, h, crop, even=True)
            vf.append(f"crop={cw}:{ch}:{x}:{y}")
        vf.append("scale=trunc(iw/2)*2:trunc(ih/2)*2")
        out = self.out_path(job, opts, ".mp4", suffix="_fixed")
        keep_a = {a.get("codec_name") for a in auds} <= {"aac", "mp3"} and not cut
        self.run_ffmpeg([*self._src(job.path, start, length, cut), "-map", "0:v:0", "-map", "0:a?",
                         "-vf", ",".join(vf), "-c:v", "libx264", "-crf", "18", "-preset", "fast",
                         "-pix_fmt", "yuv420p", *(["-c:a", "copy"] if keep_a else ["-c:a", "aac", "-b:a", "192k"]),
                         "-map_metadata", "0", "-movflags", "+faststart", out], length, report)
        return out

    def _clean(self, job, opts, report):
        loc = opts.clean_what == "location"
        ext = os.path.splitext(job.path)[1].lower()
        job.action = "Location removed" if loc else "Hidden info removed"
        if job.kind == "Image":
            if ext in (".jpg", ".jpeg", ".jfif"):
                return self._clean_jpeg(job, opts, loc, report)
            if ext == ".png":
                return self._clean_png(job, opts, loc, report)
            if ext == ".webp":
                return self._clean_webp(job, opts, loc, report)
            if ext in (".heic", ".heif", ".tif", ".tiff", ".avif"):
                job.action += ", saved as JPG"
                return self._photo_out(job, opts, "jpg", report, "_clean", quality=95,
                                       exif_mode="location" if loc else "none")
            raise Skip("This kind of picture holds no hidden info")
        if job.kind in ("Video", "Audio"):
            return self._clean_media(job, opts, loc, ext, report)
        if job.kind == "PDF":
            if loc:
                raise Skip("PDFs don't hold a location")
            if not HAS_PDF:
                raise RuntimeError("Cleaning PDFs needs pikepdf")
            try:
                with pikepdf.open(job.path) as pdf:
                    had = "/Info" in pdf.trailer or "/Metadata" in pdf.Root
                    if not had:
                        raise Skip("No hidden info found")
                    if "/Info" in pdf.trailer:
                        del pdf.trailer["/Info"]
                    if "/Metadata" in pdf.Root:
                        del pdf.Root["/Metadata"]
                    out = self.out_path(job, opts, ".pdf", suffix="_clean")
                    pdf.save(out)
            except pikepdf.PasswordError:
                raise Skip("This PDF is locked with a password") from None
            report(1.0, None)
            return out
        raise Skip("Clean works on photos, videos, songs and PDFs")

    @staticmethod
    def _exif_body(raw, loc, orientation_only=False):
        """A new Exif block (with its "Exif\\0\\0" header) from `raw`: without the location,
        or with nothing but which way up the picture goes. None when nothing should stay."""
        ex = Image.Exif()
        ex.load(raw if raw.startswith(b"Exif\x00\x00") else b"Exif\x00\x00" + raw)
        if orientation_only:
            o = ex.get(0x0112, 1)
            if o in (None, 1):
                return None
            ex = Image.Exif()
            ex[0x0112] = o
        elif 0x8825 in ex:
            ex.get_ifd(0x8825)
            del ex[0x8825]
        data = ex.tobytes()
        return data if data.startswith(b"Exif") else b"Exif\x00\x00" + data

    @staticmethod
    def _has_gps(raw):
        try:
            ex = Image.Exif()
            ex.load(raw if raw.startswith(b"Exif\x00\x00") else b"Exif\x00\x00" + raw)
            return 0x8825 in ex
        except Exception:  # noqa: BLE001
            return False

    def _clean_done(self, job, opts, ext, data, report):
        out = self.out_path(job, opts, ext, suffix="_clean")
        with open(out, "wb") as f:
            f.write(data)
        report(1.0, None)
        return out

    def _clean_jpeg(self, job, opts, loc, report):
        """Take the hidden blocks out of a JPEG without touching the picture itself."""
        with open(job.path, "rb") as f:
            data = f.read()
        if data[:2] != b"\xff\xd8":
            raise RuntimeError("This isn't really a JPEG file")
        parts, i, found = [b"\xff\xd8"], 2, False
        while i + 4 <= len(data):
            if data[i] != 0xFF:
                raise RuntimeError("This JPEG looks damaged")
            m = data[i + 1]
            if m == 0xFF:
                i += 1
                continue
            if m == 0xDA:                           # the picture starts: keep the rest as it is
                break
            if 0xD0 <= m <= 0xD7 or m == 0x01:
                parts.append(data[i:i + 2])
                i += 2
                continue
            n = int.from_bytes(data[i + 2:i + 4], "big")
            seg, body = data[i:i + 2 + n], data[i + 4:i + 2 + n]
            i += 2 + n
            if m == 0xE1 and body.startswith(b"Exif\x00\x00"):
                if loc and not self._has_gps(body):
                    parts.append(seg)
                    continue
                new = self._exif_body(body, loc, orientation_only=not loc)
                found = True
                if new:
                    parts.append(b"\xff\xe1" + (len(new) + 2).to_bytes(2, "big") + new)
            elif m in (0xE1, 0xED):                 # XMP and IPTC: names, places, edit history
                found = True
            elif not loc and (m == 0xFE or 0xE3 <= m <= 0xED or m == 0xEF):   # comments, maker blocks
                found = True
            else:
                parts.append(seg)                   # JFIF, colour profile, Adobe colour, tables
        if not found:
            raise Skip("No location found" if loc else "No hidden info found")
        parts.append(data[i:])
        return self._clean_done(job, opts, ".jpg" if job.path.lower().endswith(".jpg") else
                                os.path.splitext(job.path)[1].lower(), b"".join(parts), report)

    def _clean_png(self, job, opts, loc, report):
        import zlib
        with open(job.path, "rb") as f:
            data = f.read()
        if data[:8] != b"\x89PNG\r\n\x1a\n":
            raise RuntimeError("This isn't really a PNG file")
        parts, i, found = [data[:8]], 8, False
        while i + 8 <= len(data):
            n = int.from_bytes(data[i:i + 4], "big")
            kind = data[i + 4:i + 8]
            chunk, body = data[i:i + 12 + n], data[i + 8:i + 8 + n]
            i += 12 + n
            if kind == b"eXIf":
                if loc and not self._has_gps(body):
                    parts.append(chunk)
                    continue
                found = True
                if loc:
                    new = self._exif_body(body, True)[6:]
                    parts.append(len(new).to_bytes(4, "big") + b"eXIf" + new
                                 + zlib.crc32(b"eXIf" + new).to_bytes(4, "big"))
            elif kind in (b"tEXt", b"zTXt", b"iTXt", b"tIME") and (
                    not loc or body.startswith(b"XML:com.adobe.xmp")):
                found = True
            else:
                parts.append(chunk)
            if kind == b"IEND":
                break
        if not found:
            raise Skip("No location found" if loc else "No hidden info found")
        return self._clean_done(job, opts, ".png", b"".join(parts), report)

    def _clean_webp(self, job, opts, loc, report):
        with open(job.path, "rb") as f:
            data = f.read()
        if data[:4] != b"RIFF" or data[8:12] != b"WEBP":
            raise RuntimeError("This isn't really a WebP file")
        chunks, i, found = [], 12, False
        while i + 8 <= len(data):
            kind, n = data[i:i + 4], int.from_bytes(data[i + 4:i + 8], "little")
            body = data[i + 8:i + 8 + n]
            i += 8 + n + (n & 1)
            if kind == b"EXIF":
                if loc and not self._has_gps(body):
                    chunks.append([kind, body])
                    continue
                found = True
                if loc:
                    chunks.append([kind, self._exif_body(body, True)[6:]])
            elif kind == b"XMP ":
                found = True
            else:
                chunks.append([kind, body])
        if not found:
            raise Skip("No location found" if loc else "No hidden info found")
        kinds = {k for k, _ in chunks}
        out = b""
        for kind, body in chunks:
            if kind == b"VP8X":   # the header's flags say which extra blocks follow
                flags = body[0] & ~0x0C | (0x08 if b"EXIF" in kinds else 0) | (0x04 if b"XMP " in kinds else 0)
                body = bytes([flags]) + body[1:]
            out += kind + len(body).to_bytes(4, "little") + body + (b"\x00" if len(body) & 1 else b"")
        return self._clean_done(job, opts, ".webp", b"RIFF" + (len(out) + 4).to_bytes(4, "little") + b"WEBP" + out,
                                report)

    def _clean_media(self, job, opts, loc, ext, report):
        """Copy a video or song into a new file without its hidden tags. The picture and
        sound are copied as they are, so nothing is lost and it takes seconds."""
        duration = to_float(self.probe(job.path).get("format", {}).get("duration"))
        maps = ["-map", "0:v?", "-map", "0:a?"]
        if job.kind == "Audio" and not loc:
            maps = ["-map", "0:a"]           # the cover picture goes too
        if ext in (".mkv", ".webm", ".mka"):
            maps += ["-map", "0:s?"]
        if loc:
            meta = ["-map_metadata", "0", "-metadata", "location=", "-metadata", "location-eng=",
                    "-metadata", "com.apple.quicktime.location.ISO6709="]
        else:
            meta = ["-map_metadata", "-1", "-map_metadata:s:v", "-1", "-map_metadata:s:a", "-1",
                    "-map_chapters", "-1", "-fflags", "+bitexact"]
        out = self.out_path(job, opts, ext, suffix="_clean")
        self.run_ffmpeg(["-i", job.path, *maps, "-c", "copy", *meta, out], duration, report)
        return out

    def _zip(self, job, opts, report):
        out = self.out_path(job, opts, ".zip", keep_ext=True)
        done = 0
        total = max(job.size, 1)
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
            with open(job.path, "rb") as src, \
                    zf.open(os.path.basename(job.path), "w", force_zip64=True) as dst:
                while chunk := src.read(4 * MB):
                    if self.cancel_event.is_set():
                        raise Cancelled()
                    dst.write(chunk)
                    done += len(chunk)
                    report(done / total, None)
        return out


# ------------------------------------------------------------------ sharing --
#
# Share by code: the sender gets a 6-digit code. Another Condenser finds the
# sender on the local network from that code alone (UDP broadcast, then a quick
# scan of the subnet), and phones get a web page with a thumbnail and a download
# button for every file. Everything stays on the local network.

SHARE_HTTP_PORTS = (8765, 8766, 8767, 8780)
DISCOVERY_PORT = 8764
CODE_LEN = 6

_PAGE_HEAD = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="color-scheme" content="dark"><title>__TITLE__</title>
<style>
:root{--bg:#16181a;--panel:#212428;--field:#2b2f34;--rule:#33373d;--text:#f1efe8;--muted:#a3a7ad;--yellow:#ffc400;--ink:#17191b}
*{box-sizing:border-box}
html{-webkit-text-size-adjust:100%}
body{margin:0;background:var(--bg);color:var(--text);font:16px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;-webkit-tap-highlight-color:transparent}
main{max-width:860px;margin:0 auto;padding:max(18px,env(safe-area-inset-top)) 16px 48px}
.brand{display:flex;align-items:center;gap:10px;font:800 15px/1 "DIN Alternate","Bahnschrift",system-ui,sans-serif;letter-spacing:.18em;color:var(--yellow);margin:2px 0 18px}
h1{font:800 26px/1.15 "DIN Alternate","Bahnschrift",system-ui,sans-serif;margin:0 0 4px}
.sub{color:var(--muted);margin:0 0 18px;font-size:15px}
.btn{display:inline-flex;align-items:center;justify-content:center;gap:6px;min-height:44px;border:0;border-radius:10px;padding:0 16px;
 background:var(--yellow);color:var(--ink);font:700 16px system-ui,-apple-system,sans-serif;text-decoration:none;cursor:pointer;white-space:nowrap}
.btn.ghost{background:var(--field);color:var(--text)}
.btn:active{transform:translateY(1px)}
</style></head><body><main><div class="brand">CONDENSER</div>
"""

CODE_PAGE = _PAGE_HEAD.replace("__TITLE__", "Condenser · enter code") + """
<h1>Enter the share code</h1>
<p class="sub">It's the 6-digit code showing on __HOST__.</p>
<form id="f" autocomplete="off">
<input id="code" inputmode="numeric" pattern="[0-9 ]*" maxlength="7" placeholder="000 000" aria-label="Share code" autofocus
 style="width:100%;max-width:340px;font:800 40px/1 'DIN Alternate','Bahnschrift',system-ui,sans-serif;letter-spacing:.12em;text-align:center;
 background:var(--panel);color:var(--text);border:2px solid var(--rule);border-radius:12px;padding:14px 10px;outline:none">
<p id="msg" class="sub" style="min-height:22px;margin:10px 0"></p>
<button class="btn" style="width:100%;max-width:340px">Show the files</button>
</form>
<script>
const f=document.getElementById("f"),c=document.getElementById("code"),m=document.getElementById("msg");
c.addEventListener("input",()=>{const d=c.value.replace(/\\D/g,"").slice(0,6);c.value=d.length>3?d.slice(0,3)+" "+d.slice(3):d;c.style.borderColor="var(--rule)";m.textContent="";if(d.length===6)go()});
f.addEventListener("submit",e=>{e.preventDefault();go()});
async function go(){const d=c.value.replace(/\\D/g,"");if(d.length!==6){m.textContent="The code has 6 digits.";return}
 m.textContent="Checking\\u2026";
 try{const r=await fetch("/c/"+d+"/ping",{cache:"no-store"});
  if(r.ok){location.href="/c/"+d+"/";return}
  m.textContent=r.status===429?"Too many wrong tries. Wait a few minutes.":"That code doesn't match. Check it and try again.";c.style.borderColor="#e0563b"}
 catch(e){m.textContent="Lost the connection to __HOST__."}}
</script></main></body></html>"""

FILES_PAGE = _PAGE_HEAD.replace("__TITLE__", "Files from __HOST__") + """
<style>
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(160px,1fr));gap:12px}
.card{background:var(--panel);border-radius:12px;overflow:hidden;display:flex;flex-direction:column}
.pic{aspect-ratio:4/3;background:var(--field) center/cover no-repeat;position:relative;display:grid;place-items:center;color:var(--muted);font:700 13px system-ui;letter-spacing:.12em;text-decoration:none}
.pic .tag{position:absolute;left:8px;bottom:8px;background:rgba(0,0,0,.62);color:#fff;border-radius:6px;padding:3px 7px;font:700 11px system-ui;letter-spacing:.08em}
.meta{padding:10px 12px 12px;display:flex;flex-direction:column;gap:8px;flex:1}
.nm{font-weight:650;font-size:14px;overflow-wrap:anywhere;line-height:1.3}
.sz{color:var(--muted);font-size:13px;margin-top:-4px}
.meta .btn{margin-top:auto;min-height:40px;font-size:15px}
.empty{color:var(--muted);background:var(--panel);border-radius:12px;padding:22px 16px}
section.up{margin-top:28px;background:var(--panel);border-radius:12px;padding:16px}
section.up h2{font-size:16px;margin:0 0 4px}
input[type=file]{display:none}
.u{margin-top:12px;font-size:14px}.u progress{width:100%;height:6px;accent-color:var(--yellow)}
.u .s{color:var(--muted);font-size:13px}
</style>
<h1>Files from __HOST__</h1>
<p class="sub" id="count">Loading&hellip;</p>
<div class="grid" id="grid"></div>
<section class="up"><h2>Send files back</h2><p class="sub" style="margin:0 0 12px">They go to __HOST__'s Received folder. Up to __MAXMB__ MB each.</p>
<label class="btn ghost">Choose files<input id="pick" type="file" multiple></label><div id="ups"></div></section>
<script>
const fmt=n=>{const u=["B","KB","MB","GB"];let i=0;while(n>=1024&&i<3){n/=1024;i++}return (i?n.toFixed(1):n)+" "+u[i]};
const E=(t,c,x)=>{const e=document.createElement(t);if(c)e.className=c;if(x!=null)e.textContent=x;return e};
let last="";
async function load(){
 try{const r=await fetch("list",{cache:"no-store"});if(r.status===404){location.href="/";return}if(!r.ok)return;
  const txt=await r.text();if(txt===last)return;last=txt;
  const files=JSON.parse(txt),g=document.getElementById("grid");g.replaceChildren();
  document.getElementById("count").textContent=files.length?files.length+(files.length>1?" files":" file")+" \\u00b7 tap Download to save":"";
  if(!files.length){g.append(E("p","empty","Nothing is shared right now. This page updates by itself."));return}
  for(const f of files){
   const card=E("div","card"),pic=E("a","pic");
   pic.href="f/"+f.id+"?view=1";pic.target="_blank";pic.rel="noopener";
   if(f.thumb)pic.style.backgroundImage="url(t/"+f.id+")";else pic.textContent=f.kind.toUpperCase();
   if(f.kind==="Video")pic.append(E("span","tag","VIDEO"));
   const meta=E("div","meta"),a=E("a","btn","Download");a.href="f/"+f.id;a.setAttribute("download",f.name);
   meta.append(E("div","nm",f.name),E("div","sz",fmt(f.size)),a);card.append(pic,meta);g.append(card)}
 }catch(e){}}
load();setInterval(load,4000);
document.getElementById("pick").addEventListener("change",e=>{for(const f of e.target.files)upload(f);e.target.value=""});
function upload(file){const w=E("div","u"),p=E("progress"),s=E("div","s","Sending\\u2026");p.max=1;p.value=0;
 w.append(E("div",null,file.name),p,s);document.getElementById("ups").prepend(w);
 if(file.size>__MAX__){s.textContent="Too big. The limit is __MAXMB__ MB.";return}
 const x=new XMLHttpRequest();x.open("POST","upload?name="+encodeURIComponent(file.name));
 x.upload.onprogress=e=>{if(e.lengthComputable){p.value=e.loaded/e.total;s.textContent=fmt(e.loaded)+" of "+fmt(e.total)}};
 x.onload=()=>{if(x.status===200){p.value=1;s.textContent="Sent \\u2713"}else s.textContent="Failed: "+(x.responseText||x.status)};
 x.onerror=()=>{s.textContent="Failed: connection lost"};x.send(file)}
</script></main></body></html>"""

_BAD_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


def safe_filename(name):
    name = os.path.basename(name.replace("\\", "/"))
    name = _BAD_CHARS.sub("_", name).strip(" .")
    if not name:
        name = "file"
    if os.path.splitext(name)[0].upper() in _RESERVED:
        name = "_" + name
    stem, ext = os.path.splitext(name)
    return stem[:150] + ext[:20]


def unique_in(folder, name):
    stem, ext = os.path.splitext(name)
    path, n = os.path.join(folder, name), 2
    while os.path.exists(path) or os.path.exists(path + ".part"):
        path = os.path.join(folder, f"{stem} ({n}){ext}")
        n += 1
    return path


def lan_ip():
    """The address other devices on this network can reach us at.
    (Connecting a UDP socket sends nothing; it just picks the route.)"""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.254.254.254", 1))
        return s.getsockname()[0]
    except OSError:
        try:
            return socket.gethostbyname(socket.gethostname())
        except OSError:
            return "127.0.0.1"
    finally:
        s.close()


def clean_code(code):
    digits = re.sub(r"\D", "", str(code or ""))
    return digits if len(digits) == CODE_LEN else None


def nice_code(code):
    return f"{code[:3]} {code[3:]}"


def downloads_dir():
    if os.name == "nt":
        try:
            import ctypes
            guid = ctypes.c_ubyte * 16
            # FOLDERID_Downloads {374DE290-123F-4565-9164-39C4925E467B}
            fid = guid(*bytes.fromhex("90e24d373f126545916439c4925e467b"))
            out = ctypes.c_wchar_p()
            if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(fid), 0, None, ctypes.byref(out)) == 0:
                path = out.value
                ctypes.windll.ole32.CoTaskMemFree(out)
                if path:
                    return path
        except Exception:
            pass
    return os.path.join(os.path.expanduser("~"), "Downloads")


def google_drive_folder():
    """'My Drive' folder of Google Drive for desktop, if it's installed."""
    candidates = []
    if os.name == "nt":
        candidates += [f"{c}:\\My Drive" for c in "GHIJKLMNOPQRSTUVWXYZDEF"]
    home = os.path.expanduser("~")
    if IS_MAC:
        import glob
        candidates += sorted(glob.glob(os.path.join(home, "Library", "CloudStorage", "GoogleDrive-*", "My Drive")))
        candidates += ["/Volumes/GoogleDrive/My Drive"]
    candidates += [os.path.join(home, "My Drive"), os.path.join(home, "Google Drive", "My Drive"),
                   os.path.join(home, "Google Drive")]
    for c in candidates:
        try:
            if os.path.isdir(c):
                return c
        except OSError:
            pass
    return None


class _ExclusiveHTTPServer(http.server.ThreadingHTTPServer):
    """Python's default lets a second server on Windows bind a port that's
    already taken, and then it never gets any traffic. Claim ports exclusively."""
    allow_reuse_address = os.name != "nt"

    def server_bind(self):
        if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


class ShareServer:
    """A tiny web server for the local network. Whoever has the 6-digit code
    can see and download the shared files and send files to receive_dir."""

    MAX_FAILS = 10          # wrong codes per address ...
    FAIL_WINDOW = 300       # ... within this many seconds locks that address out

    def __init__(self, receive_dir, log, thumbnail=None):
        self.receive_dir = receive_dir
        self.log = log                      # thread-safe callable(str)
        self.thumbnail = thumbnail          # callable(path, kind) -> jpeg bytes | None
        self.code = f"{secrets.randbelow(10 ** CODE_LEN):0{CODE_LEN}d}"
        self.host = socket.gethostname().removesuffix(".local")
        self._files = {}                    # id -> path
        self._next_id = 1
        self._lock = threading.Lock()
        self._thumbs = {}                   # (path, mtime) -> bytes | None
        self._fails = collections.defaultdict(list)
        self.httpd = None
        self._udp = None

    # -- files

    def set_files(self, paths):
        with self._lock:
            keep = {p: i for i, p in self._files.items() if p in paths}
            self._files = {}
            for p in paths:
                i = keep.get(p)
                if i is None:
                    i, self._next_id = self._next_id, self._next_id + 1
                self._files[i] = p

    def files(self):
        with self._lock:
            return dict(self._files)

    def listing(self):
        items = []
        for i, p in self.files().items():
            try:
                kind = kind_of(p)
                items.append({"id": i, "name": os.path.basename(p), "size": os.path.getsize(p), "kind": kind,
                              "thumb": kind in ("Image", "Video") and self.thumbnail is not None})
            except OSError:
                pass
        return items

    def thumb_for(self, path):
        try:
            key = (path, os.path.getmtime(path))
        except OSError:
            return None
        if key not in self._thumbs:
            data = None
            try:
                data = self.thumbnail(path, kind_of(path), 360) if self.thumbnail else None
            except Exception:
                pass
            self._thumbs[key] = data
        return self._thumbs[key]

    # -- code checks

    def blocked(self, ip):
        now = time.time()
        self._fails[ip] = [t for t in self._fails[ip] if now - t < self.FAIL_WINDOW]
        return len(self._fails[ip]) >= self.MAX_FAILS

    def check_code(self, ip, code):
        if secrets.compare_digest(str(code).encode(), self.code.encode()):
            return True
        self._fails[ip].append(time.time())
        return False

    # -- life

    def start(self):
        handler = type("Handler", (ShareHandler,), {"share": self})
        last_err = None
        for port in (*SHARE_HTTP_PORTS, 0):
            try:
                self.httpd = _ExclusiveHTTPServer(("0.0.0.0", port), handler)
                break
            except OSError as e:
                last_err = e
        if not self.httpd:
            raise last_err or OSError("No free port")
        self.httpd.daemon_threads = True
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self._start_discovery()

    def _start_discovery(self):
        """Answer 'CONDENSER?<code>' broadcasts so other Condensers find us by code."""
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind(("0.0.0.0", DISCOVERY_PORT))
        except OSError:
            return  # another sender on this PC has the port; the subnet scan still finds us
        self._udp = s

        def serve():
            while self._udp is s:
                try:
                    data, addr = s.recvfrom(256)
                except OSError:
                    break
                msg = data.decode("ascii", "ignore").strip()
                if msg.startswith("CONDENSER?") and secrets.compare_digest(
                        msg[len("CONDENSER?"):].encode(), self.code.encode()):
                    reply = json.dumps({"app": "Condenser", "port": self.port, "host": self.host})
                    try:
                        s.sendto(reply.encode(), addr)
                    except OSError:
                        pass
        threading.Thread(target=serve, daemon=True).start()

    @property
    def port(self):
        return self.httpd.server_address[1]

    @property
    def base_url(self):
        return f"http://{lan_ip()}:{self.port}"

    @property
    def url(self):
        return f"{self.base_url}/c/{self.code}/"

    def stop(self):
        udp, self._udp = self._udp, None
        if udp:
            try:
                udp.close()
            except OSError:
                pass
        if self.httpd:
            httpd, self.httpd = self.httpd, None
            threading.Thread(target=lambda: (httpd.shutdown(), httpd.server_close()), daemon=True).start()


class ShareHandler(http.server.BaseHTTPRequestHandler):
    share: ShareServer = None
    server_version = "Condenser"
    sys_version = ""

    def log_message(self, *args):
        pass

    def _route(self):
        """/c/<code>/rest... -> (rest parts, query); sends the error itself and
        returns (None, None) when the code is wrong or this address is locked out."""
        parsed = urllib.parse.urlsplit(self.path)
        parts = [urllib.parse.unquote(p) for p in parsed.path.split("/")[1:]]
        query = urllib.parse.parse_qs(parsed.query)
        if parts in ([], [""]) or parts == ["favicon.ico"]:
            return parts, query
        ip = self.client_address[0]
        if len(parts) < 2 or parts[0] != "c":
            self.send_error(404)
            return None, None
        if self.share.blocked(ip):
            self._send(429, "Too many wrong codes. Wait a few minutes.")
            return None, None
        if not self.share.check_code(ip, parts[1]):
            self._send(404, "Wrong code")
            return None, None
        return ["c", *parts[2:]], query

    def _send(self, code, body, ctype="text/plain; charset=utf-8", cache=False):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "max-age=600" if cache else "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _page(self, template):
        host = html.escape(self.share.host)
        page = (template.replace("__HOST__", host).replace("__MAXMB__", f"{MAX_INPUT_MB:,}")
                .replace("__MAX__", str(MAX_INPUT_MB * MB)))
        self._send(200, page, "text/html; charset=utf-8")

    def do_GET(self):
        parts, query = self._route()
        if parts is None:
            return
        if parts in ([], [""]):
            return self._page(CODE_PAGE)
        if parts == ["favicon.ico"]:
            return self.send_error(404)
        rest = parts[1:]
        if rest == []:                      # /c/123456  ->  /c/123456/
            self.send_response(301)
            self.send_header("Location", f"/c/{self.share.code}/")
            self.send_header("Content-Length", "0")
            self.end_headers()
        elif rest == [""]:
            self._page(FILES_PAGE)
        elif rest == ["ping"]:
            self._send(200, json.dumps({"app": "Condenser", "host": self.share.host}), "application/json")
        elif rest == ["list"]:
            self._send(200, json.dumps(self.share.listing()), "application/json")
        elif len(rest) == 2 and rest[0] in ("f", "t") and rest[1].isdigit():
            path = self.share.files().get(int(rest[1]))
            if rest[0] == "t":
                data = self.share.thumb_for(path) if path else None
                if data:
                    self._send(200, data, "image/jpeg", cache=True)
                else:
                    self.send_error(404)
            else:
                self._download(path, inline="view" in query)
        else:
            self.send_error(404)

    def _download(self, path, inline=False):
        if not path or not os.path.isfile(path):
            self.send_error(404, "That file is no longer shared")
            return
        name = os.path.basename(path)
        size = os.path.getsize(path)
        ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(size))
        self.send_header("Content-Disposition",
                         ("inline" if inline else "attachment") + "; filename*=UTF-8''" + urllib.parse.quote(name))
        self.end_headers()
        if not inline:
            self.share.log(f"Sending {name} to {self.client_address[0]}…")
        try:
            with open(path, "rb") as f:
                shutil.copyfileobj(f, self.wfile, 1024 * 1024)
            if not inline:
                self.share.log(f"Sent {name} ({fmt_size(size)}) to {self.client_address[0]}")
        except (ConnectionError, OSError):
            if not inline:
                self.share.log(f"Stopped sending {name} (the other device disconnected)")

    def do_POST(self):
        parts, query = self._route()
        if parts is None:
            return
        if parts[1:] != ["upload"]:
            self.send_error(404)
            return
        name = safe_filename((query.get("name") or ["file"])[0])
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            self._send(411, "Missing file size")
            return
        if length > MAX_INPUT_MB * MB:
            self._send(413, f"Too big - the limit is {MAX_INPUT_MB:,} MB")
            return
        os.makedirs(self.share.receive_dir, exist_ok=True)
        dest = unique_in(self.share.receive_dir, name)
        part = dest + ".part"
        self.share.log(f"Receiving {name} from {self.client_address[0]}…")
        left = length
        try:
            with open(part, "wb") as f:
                while left > 0:
                    chunk = self.rfile.read(min(left, 1024 * 1024))
                    if not chunk:
                        break
                    f.write(chunk)
                    left -= len(chunk)
        except OSError:
            pass
        if left > 0:
            try:
                os.remove(part)
            except OSError:
                pass
            self.share.log(f"Didn't finish receiving {name} (connection lost)")
            try:
                self._send(400, "Upload interrupted")
            except OSError:
                pass
            return
        os.replace(part, dest)
        self.share.log(f"Received {os.path.basename(dest)} ({fmt_size(length)})", received=dest)
        self._send(200, "ok")


# ----------------------------------------------------------------- receiving --

def _http_json(url, timeout=4):
    import urllib.request
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def find_sender(code, wait=1.6):
    """Find the Condenser sharing `code` on this network.
    Returns (base_url, host name) or None. Tries a UDP broadcast first, then
    asks every address on the local /24 subnet directly."""
    ip = lan_ip()
    targets = ["255.255.255.255", "127.0.0.1"]
    if ip.count(".") == 3 and not ip.startswith("127."):
        targets.append(ip.rsplit(".", 1)[0] + ".255")
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        s.settimeout(0.3)
        msg = f"CONDENSER?{code}".encode()
        end = time.time() + wait
        next_send = 0
        while time.time() < end:
            if time.time() >= next_send:
                for t in targets:
                    try:
                        s.sendto(msg, (t, DISCOVERY_PORT))
                    except OSError:
                        pass
                next_send = time.time() + 0.5
            try:
                data, addr = s.recvfrom(512)
            except (socket.timeout, OSError):
                continue
            try:
                info = json.loads(data.decode("utf-8"))
                if info.get("app") == "Condenser":
                    host_ip = ip if addr[0].startswith("127.") and not ip.startswith("127.") else addr[0]
                    return f"http://{host_ip}:{int(info['port'])}", info.get("host") or host_ip
            except (ValueError, KeyError, TypeError):
                continue
    finally:
        s.close()

    # Broadcasts can be blocked (guest Wi-Fi, some routers): ask each address directly.
    from concurrent.futures import ThreadPoolExecutor
    hosts = ["127.0.0.1"]
    if ip.count(".") == 3 and not ip.startswith("127."):
        prefix = ip.rsplit(".", 1)[0]
        hosts = [ip] + [f"{prefix}.{i}" for i in range(1, 255) if f"{prefix}.{i}" != ip]

    def probe(target):
        h, port = target
        try:
            with socket.create_connection((h, port), timeout=0.5):
                pass
        except OSError:
            return None
        try:
            info = _http_json(f"http://{h}:{port}/c/{code}/ping", timeout=2)
            if info.get("app") == "Condenser":
                return f"http://{h}:{port}", info.get("host") or h
        except Exception:
            return None
        return None

    with ThreadPoolExecutor(max_workers=96) as pool:
        for found in pool.map(probe, [(h, p) for p in SHARE_HTTP_PORTS[:3] for h in hosts]):
            if found:
                pool.shutdown(wait=False, cancel_futures=True)
                return found
    return None


# ------------------------------------------------------------------ updates --

UPDATE_REPO = "epic007ok/condenser"
UPDATE_BASE = f"https://github.com/{UPDATE_REPO}/releases/download/latest/"


def build_info():
    """Version stamped in by the GitHub build; {"build": 0} when run from source."""
    try:
        with open(os.path.join(app_dir(), "build_info.json"), encoding="utf-8") as f:
            info = json.load(f)
        return {"build": int(info.get("build", 0)), "version": str(info.get("version", "dev"))}
    except (OSError, ValueError, TypeError):
        return {"build": 0, "version": "dev"}


def _web(url, timeout=10):
    import ssl
    import urllib.request
    try:
        import certifi
        ctx = ssl.create_default_context(cafile=certifi.where())
    except Exception:
        ctx = ssl.create_default_context()
    req = urllib.request.Request(url, headers={"User-Agent": "Condenser-updater"})
    return urllib.request.urlopen(req, timeout=timeout, context=ctx)


def update_asset_name():
    if IS_MAC:
        import platform
        return "Condenser-mac-apple-silicon.zip" if platform.machine() == "arm64" else "Condenser-mac-intel.zip"
    if os.name == "nt":
        return "Condenser-windows.zip"
    return None


def install_target():
    """What an update replaces: the .app on a Mac, the app folder on Windows.
    None when running from source or from somewhere that doesn't look like ours."""
    if not getattr(sys, "frozen", False):
        return None
    exe = os.path.abspath(sys.executable)
    if IS_MAC:
        app = os.path.dirname(os.path.dirname(os.path.dirname(exe)))
        return app if app.endswith(".app") else None
    if os.name == "nt":
        d = os.path.dirname(exe)
        if os.path.basename(exe).lower() == "condenser.exe" and os.path.isdir(os.path.join(d, "_internal")):
            return d
    return None


def _ps_quote(text):
    return "'" + text.replace("'", "''") + "'"


def launch_swap(target, new, tmp):
    """Start a helper that waits for this process to quit, swaps in the new
    version (keeping the old one if anything fails) and reopens the app."""
    pid = os.getpid()
    if IS_MAC:
        import shlex
        sh = os.path.join(tmp, "swap.sh")
        with open(sh, "w", encoding="utf-8", newline="\n") as f:
            f.write(f"""#!/bin/bash
APP={shlex.quote(target)}; NEW={shlex.quote(new)}; TMP={shlex.quote(tmp)}
while kill -0 {pid} 2>/dev/null; do sleep 0.25; done
sleep 0.4
OLD="$APP.old-$$"
if mv "$APP" "$OLD"; then
  if ditto "$NEW" "$APP"; then rm -rf "$OLD"; else rm -rf "$APP"; mv "$OLD" "$APP"; fi
fi
xattr -dr com.apple.quarantine "$APP" 2>/dev/null
open "$APP"
rm -rf "$TMP"
""")
        subprocess.Popen(["/bin/bash", sh], start_new_session=True, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return
    ps1 = os.path.join(tmp, "swap.ps1")
    with open(ps1, "w", encoding="utf-8-sig") as f:
        f.write(f"""$ErrorActionPreference = 'Stop'
$dir = {_ps_quote(target)}; $new = {_ps_quote(new)}; $tmp = {_ps_quote(tmp)}
while (Get-Process -Id {pid} -ErrorAction SilentlyContinue) {{ Start-Sleep -Milliseconds 250 }}
Start-Sleep -Milliseconds 500
$cur = Join-Path $dir '_internal'
$old = Join-Path $dir ('_internal.old-' + [guid]::NewGuid().ToString('N'))
try {{
  Move-Item -LiteralPath $cur -Destination $old
  Copy-Item -Path (Join-Path $new '*') -Destination $dir -Recurse -Force
  Remove-Item -LiteralPath $old -Recurse -Force -ErrorAction SilentlyContinue
}} catch {{
  if (Test-Path -LiteralPath $old) {{
    Remove-Item -LiteralPath $cur -Recurse -Force -ErrorAction SilentlyContinue
    Move-Item -LiteralPath $old -Destination $cur
  }}
}}
Start-Process -FilePath (Join-Path $dir 'Condenser.exe')
Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue
""")
    flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | NO_WINDOW
    subprocess.Popen(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden",
                      "-File", ps1], creationflags=flags, close_fds=True,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


# ---------------------------------------------------------------------- app --

def app_dir():
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    if IS_MAC and not os.path.isdir(os.path.join(base, "app")):
        res = os.path.join(os.path.dirname(base), "Resources")   # .app bundle: Contents/Resources
        if os.path.isdir(os.path.join(res, "app")):
            return res
    return base


def settings_file():
    if IS_MAC:
        base = os.path.join(os.path.expanduser("~"), "Library", "Application Support")
    else:
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
    return os.path.join(base, APP_NAME, "settings.json")


DEFAULT_SETTINGS = {
    "target_mb": "", "level": "Balanced", "codec": "auto", "codec_rev": 1, "max_res": "auto",
    "speed": "instant", "img_format": "auto", "fps_cap": False, "out_dir": None, "receive_dir": None, "auto_add": False,
    "target_unit": "MB", "prefs": dict(PREF_DEFAULTS),
    "stats": {"saved": 0, "files": 0},   # all-time space saved, shown on the main screen
    "mode": "compress", "conv_video": "mp4", "conv_audio": "mp3", "conv_photo": "jpg",
    "fix_rotate": 0, "fix_flip": False, "fix_crop": "", "clean_what": "all",
}


def clean_prefs(raw, base=None):
    """Keep known preference keys with sane values."""
    out = dict(base or PREF_DEFAULTS)
    if not isinstance(raw, dict):
        return out
    for k, v in raw.items():
        if k not in PREF_DEFAULTS:
            continue
        d = PREF_DEFAULTS[k]
        if isinstance(d, bool):
            out[k] = bool(v)
        elif k == "volume":
            out[k] = max(0, min(100, int(v))) if isinstance(v, (int, float)) else d
        elif k == "ui_scale":
            out[k] = max(85, min(120, int(v))) if isinstance(v, (int, float)) else d
        elif k == "tip_delay":
            out[k] = max(150, min(2000, int(v))) if isinstance(v, (int, float)) else d
        elif k == "accent":
            out[k] = v if v in ACCENTS else d
        elif k == "theme":
            out[k] = v if v in THEMES else d
        elif k == "motion":
            out[k] = v if v in ("full", "calm") else d
        elif k == "suffix":
            v = _BAD_CHARS.sub("", str(v or "")).strip()[:30]
            out[k] = v or d
    return out


MODE_KEYS = {"mode": MODES, "conv_video": CONVERT_VIDEO, "conv_audio": CONVERT_AUDIO,
             "conv_photo": CONVERT_PHOTO, "fix_rotate": FIX_ROTATE, "fix_flip": (False, True),
             "fix_crop": FIX_CROP, "clean_what": CLEAN_WHAT}


def mode_options(raw):
    """The tab settings (Convert, Fix, Clean) from the page or a settings file, with sane values."""
    raw = raw if isinstance(raw, dict) else {}
    out = {}
    for k, ok in MODE_KEYS.items():
        v = raw.get(k)
        if k == "fix_rotate" and isinstance(v, (int, float, str)) and str(v).lstrip("-").isdigit():
            v = int(v) % 360
        if k == "fix_flip":
            out[k] = v if isinstance(v, bool) else False
        else:
            out[k] = v if v in ok and not isinstance(v, bool) else DEFAULT_SETTINGS[k]
    return out


def load_settings():
    s = dict(DEFAULT_SETTINGS)
    try:
        with open(settings_file(), encoding="utf-8") as f:
            saved = json.load(f)
        s.update({k: v for k, v in saved.items() if k in DEFAULT_SETTINGS})
        if "speed" not in saved:  # settings from before Speed existed: move to the new defaults
            s["max_res"] = "auto"
        if saved.get("codec_rev", 0) < 1 and s["codec"] == "libx264":
            s["codec"] = "auto"  # H.264 was only the old default: let Auto pick from now on
        old = saved.get("prefs")
        if isinstance(old, dict) and "theme" not in old and old.get("accent") == "yellow":
            old["accent"] = "theme"  # yellow was only the old default: follow the theme from now on
    except (OSError, ValueError, AttributeError):
        pass
    if s["level"] not in LEVELS:
        s["level"] = "Balanced"
    if s["codec"] not in CODECS.values():
        s["codec"] = "auto"
    s["codec_rev"] = 1
    if s["max_res"] not in RESOLUTIONS.values():
        s["max_res"] = "auto"
    if s["speed"] not in SPEEDS:
        s["speed"] = "instant"
    if s["img_format"] not in IMG_FORMATS:
        s["img_format"] = "auto"
    if s["target_unit"] not in UNITS:
        s["target_unit"] = "MB"
    s["prefs"] = clean_prefs(s.get("prefs"))
    s.update(mode_options(s))
    st = s.get("stats") if isinstance(s.get("stats"), dict) else {}
    s["stats"] = {k: max(0, int(st[k])) if isinstance(st.get(k), (int, float)) else 0 for k in ("saved", "files")}
    return s


def set_clipboard(text):
    """Put text on the clipboard."""
    if IS_MAC:
        try:
            subprocess.run(["pbcopy"], input=text.encode("utf-8"), timeout=5)
            return True
        except Exception:
            return False
    if os.name != "nt":
        return False
    import ctypes
    from ctypes import wintypes
    u, k = ctypes.windll.user32, ctypes.windll.kernel32
    k.GlobalAlloc.restype = wintypes.HGLOBAL
    k.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    k.GlobalLock.restype = ctypes.c_void_p
    k.GlobalLock.argtypes = [wintypes.HGLOBAL]
    k.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    u.OpenClipboard.argtypes = [wintypes.HWND]
    u.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    u.SetClipboardData.restype = wintypes.HANDLE
    data = text.encode("utf-16-le") + b"\0\0"
    h = k.GlobalAlloc(0x0002, len(data))
    ptr = k.GlobalLock(h)
    ctypes.memmove(ptr, data, len(data))
    k.GlobalUnlock(h)
    for _ in range(20):
        if u.OpenClipboard(None):
            break
        time.sleep(0.03)
    else:
        return False
    try:
        u.EmptyClipboard()
        u.SetClipboardData(13, h)  # CF_UNICODETEXT
    finally:
        u.CloseClipboard()
    return True


def copy_files(paths):
    """Put files on the clipboard the way Explorer / Finder copy does, so pasting
    into Discord, WhatsApp, an email or a folder attaches the files themselves."""
    paths = [os.path.abspath(p) for p in paths if p and os.path.isfile(p)]
    if not paths:
        return False
    if IS_MAC:
        try:
            from AppKit import NSPasteboard
            from Foundation import NSURL
            pb = NSPasteboard.generalPasteboard()
            pb.clearContents()
            return bool(pb.writeObjects_([NSURL.fileURLWithPath_(p) for p in paths]))
        except Exception:  # noqa: BLE001 - no PyObjC: AppleScript can copy one file
            try:
                p = paths[0].replace("\\", "\\\\").replace('"', '\\"')
                r = subprocess.run(["osascript", "-e", f'set the clipboard to (POSIX file "{p}")'],
                                   capture_output=True, timeout=5)
                return r.returncode == 0
            except Exception:  # noqa: BLE001
                return False
    if os.name != "nt":
        return False
    import ctypes
    import struct
    from ctypes import wintypes
    u, k = ctypes.windll.user32, ctypes.windll.kernel32
    k.GlobalAlloc.restype = wintypes.HGLOBAL
    k.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    k.GlobalLock.restype = ctypes.c_void_p
    k.GlobalLock.argtypes = [wintypes.HGLOBAL]
    k.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    k.GlobalFree.argtypes = [wintypes.HGLOBAL]
    u.OpenClipboard.argtypes = [wintypes.HWND]
    u.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    u.SetClipboardData.restype = wintypes.HANDLE
    u.RegisterClipboardFormatW.argtypes = [wintypes.LPCWSTR]
    u.RegisterClipboardFormatW.restype = wintypes.UINT

    def put(fmt, blob):
        h = k.GlobalAlloc(0x0042, len(blob))  # GMEM_MOVEABLE | GMEM_ZEROINIT
        if not h:
            return False
        ptr = k.GlobalLock(h)
        ctypes.memmove(ptr, blob, len(blob))
        k.GlobalUnlock(h)
        if not u.SetClipboardData(fmt, h):
            k.GlobalFree(h)
            return False
        return True

    # DROPFILES header (offset to the list, point, non-client flag, wide chars) + a double-NUL list
    drop = struct.pack("<IiiII", 20, 0, 0, 0, 1) + ("\0".join(paths) + "\0\0").encode("utf-16-le")
    for _ in range(20):
        if u.OpenClipboard(None):
            break
        time.sleep(0.03)
    else:
        return False
    try:
        u.EmptyClipboard()
        ok = put(15, drop)  # CF_HDROP
        put(u.RegisterClipboardFormatW("Preferred DropEffect"), struct.pack("<I", 1))  # copy, not move
    finally:
        u.CloseClipboard()
    return ok


_MAC_DRAG_SOURCE = None


def start_file_drag(window, paths):
    """Start a real operating-system drag of these files, the same kind Explorer or Finder
    starts, so they can be dropped into Discord, an email or a folder. Call it while the
    mouse button is held down. Returns {"ok": ...} or {"error": ...}."""
    paths = [os.path.abspath(p) for p in paths if p and os.path.isfile(p)]
    native = getattr(window, "native", None)
    if not paths or native is None:
        return {"error": "Nothing to drag."}
    try:
        if os.name == "nt":
            return _drag_windows(native, paths)
        if IS_MAC:
            return _drag_mac(native, paths)
    except Exception as e:  # noqa: BLE001 - the page falls back to Copy
        return {"error": repr(e)}
    return {"error": "Dragging files out isn't supported here."}


def _mouse_held():
    """Is the main mouse button down right now? A drag started after it's let go would
    drop the files wherever the pointer goes next."""
    if os.name == "nt":
        import ctypes
        u = ctypes.windll.user32
        vk = 0x02 if u.GetSystemMetrics(23) else 0x01   # SM_SWAPBUTTON: left-handed mouse
        return bool(u.GetAsyncKeyState(vk) & 0x8000)
    if IS_MAC:
        from AppKit import NSEvent
        return bool(NSEvent.pressedMouseButtons() & 1)
    return False


def _drag_windows(form, paths):
    from System import Action, Array, String
    from System.Windows.Forms import DataFormats, DataObject, DragDropEffects
    out = {}

    def go():   # on the window's own thread; returns when the files are dropped (or the drag is cancelled)
        if not _mouse_held():
            out["released"] = True
            return
        try:
            data = DataObject(DataFormats.FileDrop, Array[String](paths))
            effect = form.DoDragDrop(data, DragDropEffects.Copy)
            out["ok"] = True
            out["dropped"] = str(effect) != "None"
        except Exception as e:  # noqa: BLE001
            out["error"] = repr(e)

    form.Invoke(Action(go))
    return out


def _drag_mac(nswindow, paths):
    global _MAC_DRAG_SOURCE
    import objc
    from AppKit import NSApp, NSDraggingItem, NSEvent, NSObject, NSWorkspace
    from Foundation import NSURL, NSProcessInfo
    from PyObjCTools import AppHelper

    if _MAC_DRAG_SOURCE is None:
        class CondenserDragSource(NSObject, protocols=[objc.protocolNamed("NSDraggingSource")]):
            def draggingSession_sourceOperationMaskForDraggingContext_(self, session, context):
                return 1   # NSDragOperationCopy

        _MAC_DRAG_SOURCE = CondenserDragSource.alloc().init()

    out, ready = {}, threading.Event()

    def go():
        try:
            if not _mouse_held():
                out["released"] = True
                return
            view = nswindow.contentView()
            at = nswindow.mouseLocationOutsideOfEventStream()
            ev = NSApp.currentEvent()
            if ev is None or ev.type() not in (1, 6):   # not a left mouse down / drag: make one
                ev = NSEvent.mouseEventWithType_location_modifierFlags_timestamp_windowNumber_context_eventNumber_clickCount_pressure_(
                    6, at, 0, NSProcessInfo.processInfo().systemUptime(), nswindow.windowNumber(), None, 0, 1, 1.0)
            loc = view.convertPoint_fromView_(at, None)
            items = []
            for i, p in enumerate(paths):
                icon = NSWorkspace.sharedWorkspace().iconForFile_(p)
                icon.setSize_((64, 64))
                item = NSDraggingItem.alloc().initWithPasteboardWriter_(NSURL.fileURLWithPath_(p))
                k = min(i, 6)
                item.setDraggingFrame_contents_(((loc.x - 32 + 6 * k, loc.y - 32 - 6 * k), (64, 64)), icon)
                items.append(item)
            view.beginDraggingSessionWithItems_event_source_(items, ev, _MAC_DRAG_SOURCE)
            out["ok"] = True
        except Exception as e:  # noqa: BLE001
            out["error"] = repr(e)
        finally:
            ready.set()

    AppHelper.callAfter(go)
    ready.wait(5)
    return out or {"error": "The window didn't answer."}


def pasted_dir():
    """Where pictures pasted into the app are kept while they wait to be pressed."""
    return os.path.join(os.path.dirname(settings_file()), "Pasted")


def tidy_pasted(days=3):
    folder = pasted_dir()
    try:
        names = os.listdir(folder)
    except OSError:
        return
    old = time.time() - days * 86400
    for n in names:
        p = os.path.join(folder, n)
        try:
            if os.path.isfile(p) and os.path.getmtime(p) < old:
                os.remove(p)
        except OSError:
            pass


def read_clipboard():
    """What's on the clipboard: ("files", [paths]), ("picture", PIL image) or (None, None)."""
    try:
        from PIL import ImageGrab
        got = ImageGrab.grabclipboard()
    except Exception:  # noqa: BLE001 - nothing readable there
        got = None
    if isinstance(got, list):
        files = [p for p in got if isinstance(p, str) and os.path.exists(p)]
        if files:
            return "files", files
    elif HAS_PIL and isinstance(got, Image.Image):
        return "picture", got
    return None, None


# ------------------------------------------------------ right-click and launches --

MENU_LABEL = "Compress with Condenser"


def _app_exe():
    """The installed app's program, or None when running from source."""
    return os.path.abspath(sys.executable) if getattr(sys, "frozen", False) else None


def shell_menu(on, exe=None, base=r"Software\Classes", services=None):
    """Add or remove "Compress with Condenser" on right-click: File Explorer (this user
    only, no admin needed) or a Finder Quick Action. False when there's no app to point at."""
    exe = exe or _app_exe()
    if IS_MAC:
        return mac_quick_action(on, exe, services)
    if os.name != "nt":
        return False
    import winreg
    keys = [rf"{base}\SystemFileAssociations\{e}\shell\Condenser"
            for e in sorted(VIDEO_EXTS | AUDIO_EXTS | IMAGE_EXTS)] + [rf"{base}\Directory\shell\Condenser"]
    HK = winreg.HKEY_CURRENT_USER
    changed = False
    if on and not exe:
        return False
    for k in keys:
        if on:
            cmd = f'"{exe}" "%1"'
            try:
                with winreg.OpenKey(HK, k + r"\command") as h:
                    if winreg.QueryValueEx(h, "")[0] == cmd:
                        continue
            except OSError:
                pass
            with winreg.CreateKey(HK, k) as h:
                winreg.SetValueEx(h, "", 0, winreg.REG_SZ, MENU_LABEL)
                winreg.SetValueEx(h, "Icon", 0, winreg.REG_SZ, f"{exe},0")
                winreg.SetValueEx(h, "MultiSelectModel", 0, winreg.REG_SZ, "Player")
            with winreg.CreateKey(HK, k + r"\command") as h:
                winreg.SetValueEx(h, "", 0, winreg.REG_SZ, cmd)
            changed = True
        else:
            for sub in (k + r"\command", k):
                try:
                    winreg.DeleteKey(HK, sub)
                    changed = True
                except OSError:
                    pass
    if changed:
        try:
            import ctypes
            ctypes.windll.shell32.SHChangeNotify(0x08000000, 0, None, None)  # menus changed
        except Exception:
            pass
    return True


def mac_quick_action(on, exe, services=None, command=None):
    """A Finder Quick Action (~/Library/Services) that opens the files in Condenser."""
    import plistlib
    import uuid
    folder = os.path.join(services or os.path.expanduser("~/Library/Services"), f"{MENU_LABEL}.workflow")
    if not on:
        shutil.rmtree(folder, ignore_errors=True)
        return True
    if not command:
        app = os.path.dirname(os.path.dirname(os.path.dirname(exe))) if exe else ""
        if not app.endswith(".app"):
            return False
        # -n starts a fresh copy, which hands the files to the open window and quits
        command = f'open -n -a "{app}" --args "$@"'
    contents = os.path.join(folder, "Contents")
    os.makedirs(contents, exist_ok=True)
    info = {"NSServices": [{
        "NSMenuItem": {"default": MENU_LABEL},
        "NSMessage": "runWorkflowAsService",
        "NSRequiredContext": {"NSApplicationIdentifier": "com.apple.finder"},
        "NSSendFileTypes": ["public.item"],
    }]}
    ids = [str(uuid.uuid4()).upper() for _ in range(3)]
    action = {
        "AMAccepts": {"Container": "List", "Optional": True, "Types": ["com.apple.cocoa.string"]},
        "AMActionVersion": "2.0.3",
        "AMApplication": ["Automator"],
        "AMParameterProperties": {k: {} for k in ("COMMAND_STRING", "CheckedForUserDefaultShell",
                                                   "inputMethod", "shell", "source")},
        "AMProvides": {"Container": "List", "Types": ["com.apple.cocoa.string"]},
        "ActionBundlePath": "/System/Library/Automator/Run Shell Script.action",
        "ActionName": "Run Shell Script",
        "ActionParameters": {"COMMAND_STRING": command, "CheckedForUserDefaultShell": True,
                             "inputMethod": 1, "shell": "/bin/bash", "source": ""},
        "BundleIdentifier": "com.apple.RunShellScript",
        "CFBundleVersion": "2.0.3",
        "CanShowSelectedItemsWhenRun": False,
        "CanShowWhenRun": True,
        "Category": ["AMCategoryUtilities"],
        "Class Name": "RunShellScriptAction",
        "InputUUID": ids[0], "OutputUUID": ids[1], "UUID": ids[2],
        "Keywords": ["Shell", "Script", "Command", "Run", "Unix"],
        "UnlocalizedApplications": ["Automator"],
        "isViewVisible": 1,
        "location": "309.000000:253.000000",
        "nibPath": "/System/Library/Automator/Run Shell Script.action/Contents/Resources/Base.lproj/main.nib",
    }
    flow = {
        "AMApplicationBuild": "523", "AMApplicationVersion": "2.10", "AMDocumentVersion": "2",
        "actions": [{"action": action, "isViewVisible": 1}],
        "connectors": {},
        "workflowMetaData": {
            "applicationBundleIDsByPath": {}, "applicationPaths": [],
            "inputTypeIdentifier": "com.apple.Automator.fileSystemObject",
            "outputTypeIdentifier": "com.apple.Automator.nothing",
            "presentationMode": 15, "processesInput": 0,
            "serviceInputTypeIdentifier": "com.apple.Automator.fileSystemObject",
            "serviceOutputTypeIdentifier": "com.apple.Automator.nothing",
            "serviceProcessesInput": 0, "systemImageName": "NSActionTemplate",
            "useAutomaticInputType": 0, "workflowTypeIdentifier": "com.apple.Automator.servicesMenu",
        },
    }
    with open(os.path.join(contents, "Info.plist"), "wb") as f:
        plistlib.dump(info, f)
    with open(os.path.join(contents, "document.wflow"), "wb") as f:
        plistlib.dump(flow, f)
    try:
        subprocess.run(["/System/Library/CoreServices/pbs", "-update"], timeout=10, capture_output=True)
    except (OSError, subprocess.TimeoutExpired):
        pass
    return True


class Instance:
    """One Condenser window at a time. A second launch (say, right-click > Compress with
    Condenser on five files, which starts five copies) hands its files to the first and quits."""

    def __init__(self, folder=None):
        self.folder = folder or os.path.dirname(settings_file())
        self.lock = None

    def _paths(self):
        os.makedirs(self.folder, exist_ok=True)
        return os.path.join(self.folder, "instance.lock"), os.path.join(self.folder, "instance.json")

    def acquire(self):
        """True if this is the first copy."""
        lock_path, _ = self._paths()
        fh = open(lock_path, "a+")
        try:
            if os.name == "nt":
                import msvcrt
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            fh.close()
            return False
        self.lock = fh
        return True

    def forward(self, paths, wait=10.0):
        """Give the files to the first copy. False if it never answered."""
        _, info_path = self._paths()
        end = time.monotonic() + wait
        while time.monotonic() < end:
            try:
                with open(info_path, encoding="utf-8") as f:
                    info = json.load(f)
                if os.name == "nt":
                    import ctypes
                    ctypes.windll.user32.AllowSetForegroundWindow(int(info.get("pid", -1)))
                with socket.create_connection(("127.0.0.1", int(info["port"])), timeout=2) as c:
                    c.sendall(json.dumps({"token": info["token"], "paths": paths}).encode() + b"\n")
                    if c.recv(8).startswith(b"ok"):
                        return True
            except (OSError, ValueError, KeyError, TypeError):
                pass
            time.sleep(0.25)
        return False

    def serve(self, handler):
        """Listen for later launches; handler(paths) runs on a worker thread."""
        token = secrets.token_hex(16)
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", 0))
        srv.listen(16)
        _, info_path = self._paths()
        with open(info_path, "w", encoding="utf-8") as f:
            json.dump({"port": srv.getsockname()[1], "token": token, "pid": os.getpid()}, f)

        def loop():
            while True:
                try:
                    c, _ = srv.accept()
                except OSError:
                    return
                with c:
                    try:
                        c.settimeout(3)
                        data = b""
                        while not data.endswith(b"\n") and len(data) < 1 << 20:
                            chunk = c.recv(65536)
                            if not chunk:
                                break
                            data += chunk
                        msg = json.loads(data.decode("utf-8"))
                        if msg.get("token") != token:
                            continue
                        c.sendall(b"ok")
                    except (OSError, ValueError, AttributeError):
                        continue
                paths = [p for p in msg.get("paths") or [] if isinstance(p, str)]
                threading.Thread(target=handler, args=(paths,), daemon=True).start()

        threading.Thread(target=loop, daemon=True).start()
        return srv


def job_dict(job):
    return {"id": job.iid, "name": os.path.basename(job.path), "path": job.path,
            "kind": job.kind, "size": job.size, "state": job.state,
            "new_size": job.new_size, "out_path": job.out_path, "message": job.message,
            "trim": list(job.trim) if job.trim else None, "action": job.action}


def data_url(jpeg):
    import base64
    return "data:image/jpeg;base64," + base64.b64encode(jpeg).decode() if jpeg else None


MEDIA_FILTER = "Media files (" + ";".join(f"*{e}" for e in sorted(VIDEO_EXTS | AUDIO_EXTS | IMAGE_EXTS | {".pdf"})) + ")"


class Api:
    """Everything the page can ask for. Methods run on pywebview worker
    threads; results go back as JSON. Pushes to the page go through _emit."""

    def __init__(self):
        self._window = None
        self._engine = Engine()
        self._jobs: dict[str, Job] = {}
        self._next_id = 1
        self._running = False
        self._worker = None
        self._settings = load_settings()
        self._engine.suffix = self._settings["prefs"]["suffix"]
        self._server = None
        self._share_paths = []
        self._last_progress = 0.0
        self._thumbs = {}
        self._motion = {}
        self._recv = None
        self._update = None
        self._updating = False
        self._info = {}          # job id -> {"duration", "strip"} for the trim window
        self._pv = None          # the quality preview's own engine, so it never trips the press
        self._pv_out = None
        self._lock = threading.Lock()
        self._pv_result = None
        self._clip = None        # the GIF maker's own engine
        self._clip_out = None
        self._chrome = None
        threading.Thread(target=self._engine.gpu, daemon=True).start()
        threading.Thread(target=tidy_pasted, daemon=True).start()

    # -- plumbing

    def _emit(self, kind, **data):
        w = self._window
        if not w:
            return
        script = f"window.condenser&&window.condenser.onEvent({json.dumps({'type': kind, **data})})"
        try:
            (getattr(w, "run_js", None) or w.evaluate_js)(script)
        except Exception:
            pass

    def _dialog(self, kind, **kw):
        fd = getattr(webview, "FileDialog", None)
        typ = getattr(fd, kind) if fd else getattr(webview, f"{kind}_DIALOG")
        result = self._window.create_file_dialog(typ, **kw)
        if not result:
            return []
        return [result] if isinstance(result, str) else list(result)

    def _save_settings(self):
        try:
            os.makedirs(os.path.dirname(settings_file()), exist_ok=True)
            with open(settings_file(), "w", encoding="utf-8") as f:
                json.dump(self._settings, f, indent=1)
        except OSError:
            pass

    def _receive_dir(self):
        return self._settings.get("receive_dir") or os.path.join(downloads_dir(), f"{APP_NAME} Received")

    # -- state

    def get_state(self):
        return {
            "jobs": [job_dict(j) for j in self._jobs.values()],
            "settings": self._settings,
            "ffmpeg": bool(self._engine.ffmpeg),
            "running": self._running,
            "max_mb": MAX_INPUT_MB,
            "gpu": self._engine.gpu().get("name"),
            "platform": "mac" if IS_MAC else ("windows" if os.name == "nt" else "linux"),
            "version": build_info()["version"],
            "share": self._share_state(),
            "pdf": HAS_PDF,
            "stats": dict(self._settings["stats"]),
        }

    def save_settings(self, values):
        for k, v in (values or {}).items():
            if k in ("target_mb", "level", "codec", "max_res", "speed", "img_format", "fps_cap", "auto_add"):
                self._settings[k] = v
            elif k == "target_unit" and v in UNITS:
                self._settings[k] = v
            elif k in MODE_KEYS:
                self._settings[k] = mode_options({k: v})[k]
            elif k == "prefs":
                self._settings["prefs"] = clean_prefs(v, self._settings.get("prefs"))
                self._engine.suffix = self._settings["prefs"]["suffix"]
        self._save_settings()
        return True

    # -- queue

    def pick_files(self):
        paths = self._dialog("OPEN", allow_multiple=True,
                             file_types=(MEDIA_FILTER, "All files (*.*)"))
        return self.add_paths(paths)

    def pick_folder(self):
        paths = self._dialog("FOLDER")
        return self.add_paths(paths[:1]) if paths else {"added": []}

    def add_paths(self, paths):
        """Put files (and everything pressable inside folders) on the belt. Works during
        a press run too: new files join the queue and get pressed in the same run."""
        # a file already waiting isn't added twice; a finished one can come back for another job
        known = {os.path.normcase(j.path) for j in self._jobs.values() if j.state in ("queued", "working")}
        files, too_big, added = [], [], []
        for p in paths or []:
            p = os.path.abspath(p)
            if os.path.isdir(p):
                for dirpath, _, names in os.walk(p):
                    files += [os.path.join(dirpath, n) for n in sorted(names)
                              if kind_of(n) != "File" and self._engine.suffix not in n]
            elif os.path.isfile(p):
                files.append(p)
        for f in files:
            if os.path.normcase(f) in known:
                continue
            try:
                size = os.path.getsize(f)
            except OSError:
                continue
            if size > MAX_INPUT_MB * MB:
                too_big.append(f"{os.path.basename(f)} ({fmt_size(size)})")
                continue
            with self._lock:
                job = Job(path=f, kind=kind_of(f), size=size, iid=f"j{self._next_id}")
                self._next_id += 1
                self._jobs[job.iid] = job
            known.add(os.path.normcase(f))
            added.append(job_dict(job))
        return {"added": added, "too_big": too_big,
                "none_found": bool(paths) and not files}

    def thumb(self, job_id):
        """A data: URL preview for a queued file, or None."""
        if job_id in self._thumbs:
            return self._thumbs[job_id]
        job = self._jobs.get(job_id)
        if not job:
            return None
        import base64
        data = self._engine.thumbnail(job.path, job.kind)
        url = "data:image/jpeg;base64," + base64.b64encode(data).decode() if data else None
        self._thumbs[job_id] = url
        return url

    def motion(self, job_id):
        """A data: URL of a short looping clip for a video or GIF on the belt, or None."""
        if job_id in self._motion:
            return self._motion[job_id]
        job = self._jobs.get(job_id)
        if not job:
            return None
        import base64
        got = self._engine.motion(job.path, job.kind)
        url = f"data:{got[1]};base64," + base64.b64encode(got[0]).decode() if got else None
        self._motion[job_id] = url
        return url

    def remove(self, ids):
        with self._lock:
            for i in ids or []:
                j = self._jobs.get(i)
                if j and (not self._running or j.state == "queued"):
                    self._jobs.pop(i, None)
        return True

    def clear(self):
        if self._running:
            return False
        self._jobs.clear()
        return True

    def reveal(self, job_id):
        job = self._jobs.get(job_id)
        if job:
            target = job.out_path if job.out_path and os.path.exists(job.out_path) else job.path
            reveal(target)

    def reveal_outputs(self):
        """Show where the last finished file went."""
        done = [j for j in self._jobs.values() if j.state == "done" and j.out_path and os.path.exists(j.out_path)]
        if done:
            reveal(done[-1].out_path)

    def choose_out_dir(self):
        paths = self._dialog("FOLDER")
        if paths:
            self._settings["out_dir"] = os.path.abspath(paths[0])
            self._save_settings()
        return self._settings["out_dir"]

    def reset_out_dir(self):
        self._settings["out_dir"] = None
        self._save_settings()
        return None

    # -- trim

    def media_info(self, job_id):
        """Length and a filmstrip of a video or song, for the trim window."""
        job = self._jobs.get(job_id)
        if not job or job.kind not in ("Video", "Audio"):
            return {"error": "Only videos and songs can be trimmed."}
        if job_id not in self._info:
            try:
                info = self._engine.probe(job.path)
            except Exception as e:  # noqa: BLE001
                return {"error": str(e) or "Couldn't read this file."}
            vids = [s for s in info.get("streams", []) if s.get("codec_type") == "video"
                    and not s.get("disposition", {}).get("attached_pic")]
            dur = to_float(info.get("format", {}).get("duration")) or \
                (to_float(vids[0].get("duration")) if vids else 0)
            if not dur:
                return {"error": "Couldn't read how long this file is."}
            strip = data_url(self._engine.filmstrip(job.path, dur)) if vids else None
            self._info[job_id] = {"duration": dur, "strip": strip, "video": bool(vids),
                                  "fps": (to_rate(vids[0].get("avg_frame_rate")) or 30.0) if vids else 0}
        return {**self._info[job_id], "trim": list(job.trim) if job.trim else None}

    def frame_at(self, job_id, t, exact=False):
        job = self._jobs.get(job_id)
        if not job or job.kind != "Video":
            return None
        return data_url(self._engine.frame(job.path, float(t), width=720, accurate=bool(exact)))

    def set_trim(self, job_id, start=None, end=None):
        """Keep only start..end seconds of a video or song (None: keep it all)."""
        job = self._jobs.get(job_id)
        if not job or job.state == "working":
            return {"error": "That file is being pressed right now."}
        dur = self._info.get(job_id, {}).get("duration") or 0
        if start is None or end is None:
            job.trim = None
        else:
            start, end = max(0.0, float(start)), float(end)
            if dur:
                end = min(end, dur)
            if end - start < 0.5:
                return {"error": "Keep at least half a second."}
            whole = start < 0.05 and dur and end > dur - 0.05
            job.trim = None if whole else (round(start, 3), round(end, 3))
        if job.state != "queued":   # trimming a pressed file: put it back in line
            job.state, job.message, job.new_size, job.out_path = "queued", "", 0, ""
        return {"job": job_dict(job)}

    # -- quality preview

    PREVIEW_SECONDS = 5

    def preview(self, job_id, opts):
        """Press a 5-second piece of a video with the current settings in the background.
        Sends "preview" events; the pictures come from preview_result()."""
        job = self._jobs.get(job_id)
        if not job or job.kind != "Video":
            return {"error": "Pick a video to preview."}
        if self._running:
            return {"error": "The press is busy. Preview again when it's done."}
        if self._pv and self._pv._proc:
            return {"error": "A preview is already running."}
        options = self._options(opts or {})
        if isinstance(options, str):
            return {"error": options}
        if self._pv is None:
            self._pv = self._side_engine()
        pv = self._pv
        pv.suffix = self._engine.suffix
        pv.cancel_event.clear()
        self._drop_preview_file()
        self._pv_result = None
        threading.Thread(target=self._preview_work, args=(pv, job, options), daemon=True).start()
        return {"ok": True}

    def _preview_work(self, pv, job, opts):
        last = [0.0]

        def report(frac, projected):
            now = time.monotonic()
            if now - last[0] >= 0.15 or frac >= 1.0:
                last[0] = now
                self._emit("preview", stage="progress", frac=frac)

        t = time.monotonic()
        try:
            out = pv._video(job, opts, report, sample=self.PREVIEW_SECONDS)
        except Cancelled:
            if pv.current_out and os.path.exists(pv.current_out):
                os.remove(pv.current_out)
            self._emit("preview", stage="cancelled")
            return
        except Exception as e:  # noqa: BLE001
            self._emit("preview", stage="error", message=str(e) or e.__class__.__name__)
            return
        spent = time.monotonic() - t
        self._pv_out = out
        plan = dict(pv.last_plan)
        self._emit("preview", stage="frames")
        mid = plan["length"] / 2
        info = self._info.get(job.iid) or {}
        width = min(1600, max(640, int(plan["width"] * 1.5)))
        before = pv.frame(job.path, plan["start"] + mid, width=width)
        after = pv.frame(out, mid, width=width)
        ratio = plan["duration"] / plan["length"] if plan["length"] else 1
        sample_size = os.path.getsize(out)
        size = int(sample_size * ratio)
        if opts.target_mb:
            size = min(size, int(opts.target_mb * MB * 0.985))
        # the sample pays start-up costs the full run pays once: take ~1.5 s off per pass
        work = max(spent * 0.35, spent - 1.5 * plan["passes"])
        self._pv_result = {"before": data_url(before), "after": data_url(after), "plan": plan,
                           "est_seconds": int(work * ratio + 2), "est_size": size,
                           "sample_seconds": round(spent, 1), "src_size": job.size,
                           "src": info.get("video")}
        self._emit("preview", stage="done")

    def _side_engine(self):
        """A second engine for side jobs (preview, GIFs) so they never trip the press."""
        e = Engine()
        e._gpu = self._engine.gpu()   # reuse what the main engine already found out
        e._encoders = self._engine._encoders
        return e

    def preview_result(self):
        return self._pv_result

    def preview_cancel(self):
        if self._pv:
            self._pv.cancel()
        return True

    def preview_open(self):
        p = self._pv_out
        if not p or not os.path.exists(p):
            return False
        if os.name == "nt":
            os.startfile(p)  # noqa: S606 - the user's own video player
        else:
            subprocess.Popen(["open" if IS_MAC else "xdg-open", p])
        return True

    def _drop_preview_file(self):
        p, self._pv_out = self._pv_out, None
        if p and os.path.exists(p):
            try:
                os.remove(p)
            except OSError:
                pass

    # -- window chrome and the right-click menu

    def set_chrome(self, caption, text, dark=True):
        """Paint the Windows title bar in the theme's colours."""
        self._chrome = (caption, text, dark)
        if os.name != "nt" or not self._window:
            return False
        try:
            import ctypes
            from ctypes import wintypes

            def ref(hexcolor):
                h = hexcolor.lstrip("#")
                r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
                return ctypes.c_int(r | g << 8 | b << 16)
            hwnd = wintypes.HWND(int(str(self._window.native.Handle)))
            dwm = ctypes.windll.dwmapi
            dwm.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(ctypes.c_int(1 if dark else 0)), 4)
            dwm.DwmSetWindowAttribute(hwnd, 35, ctypes.byref(ref(caption)), 4)
            dwm.DwmSetWindowAttribute(hwnd, 36, ctypes.byref(ref(text)), 4)
            return True
        except Exception:
            return False

    def set_context_menu(self, on):
        on = bool(on)
        self._settings["prefs"]["context_menu"] = on
        self._save_settings()
        try:
            ok = shell_menu(on)
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "msg": f"Couldn't change the menu: {e}"}
        where = "Finder's Quick Actions" if IS_MAC else "File Explorer"
        if not ok:
            return {"ok": False, "msg": "The right-click item comes with the installed app, not this test copy."}
        if not on:
            return {"ok": True, "msg": f"Removed from {where}."}
        if IS_MAC:
            return {"ok": True, "msg": "Right-click a file in Finder › Quick Actions › Compress with Condenser."}
        return {"ok": True, "msg": "Right-click a file › Compress with Condenser. On Windows 11 it's under Show more options."}

    def _incoming(self, paths):
        """Files handed over by another launch (Explorer/Finder right-click)."""
        res = self.add_paths(paths) if paths else {"added": []}
        self._emit("incoming", res=res)
        self._raise()

    def _raise(self):
        w = self._window
        if not w:
            return
        try:
            w.restore()
            w.show()
        except Exception:
            pass
        if os.name == "nt":
            try:
                import ctypes
                ctypes.windll.user32.SetForegroundWindow(int(str(w.native.Handle)))
            except Exception:
                pass

    # -- pressing

    def _options(self, opts):
        """Options from the page's settings, or an error message."""
        raw = str(opts.get("target_mb") or "").strip().upper()
        unit = opts.get("target_unit") if opts.get("target_unit") in UNITS else "MB"
        for u in UNITS:
            if raw.endswith(u):
                raw, unit = raw[:-2].strip(), u
        target = 0.0
        if raw:
            try:
                target = float(raw) * UNITS[unit]
                if target <= 0:
                    raise ValueError
            except ValueError:
                return "Target size needs to be a number, like 25. Clear it to use Pressure instead."
        out_dir = self._settings.get("out_dir")
        if out_dir and not os.path.isdir(out_dir):
            return "The Save to folder doesn't exist any more. Pick another one."
        return Options(
            level=opts.get("level") if opts.get("level") in LEVELS else "Balanced",
            codec=opts.get("codec") if opts.get("codec") in CODECS.values() else "auto",
            max_res=opts.get("max_res") if opts.get("max_res") in RESOLUTIONS.values() else "auto",
            fps_cap=30 if opts.get("fps_cap") else None,
            target_mb=target, out_dir=out_dir,
            speed=opts.get("speed") if opts.get("speed") in SPEEDS else "instant",
            img_format=opts.get("img_format") if opts.get("img_format") in IMG_FORMATS else "auto",
            **mode_options(opts))

    def start(self, opts):
        if self._running:
            return {"error": "Already pressing."}
        self.save_settings(opts)
        options = self._options(opts)
        if isinstance(options, str):
            return {"error": options}
        if options.mode == "fix" and not (options.fix_rotate or options.fix_flip or options.fix_crop):
            return {"error": "Pick a turn, a mirror or a crop first."}
        todo = [j for j in self._jobs.values() if j.state in ("queued", "error", "cancelled")]
        if not todo:
            return {"error": "Nothing to do. Add some files first." if not self._jobs
                    else "Everything here is done. Drop the same files in again to do something else with them."}
        for j in todo:
            j.state, j.message, j.new_size, j.out_path, j.action = "queued", "", 0, "", ""
        self._running = True
        self._engine.cancel_event.clear()
        self._worker = threading.Thread(target=self._work, args=(todo, options), daemon=True)
        self._worker.start()
        return {"ok": True, "jobs": [job_dict(j) for j in todo]}

    def cancel(self):
        if self._running:
            self._engine.cancel()
        return True

    def _next_queued(self):
        with self._lock:
            return next((j for j in self._jobs.values() if j.state == "queued"), None)

    def _work(self, jobs, opts):
        jobs = list(jobs)
        i = -1
        while True:
            job = self._next_queued()
            if job is None:
                break
            if job not in jobs:
                jobs.append(job)   # added while the press was running: it joins this run
            i += 1
            total = i + 1 + sum(1 for j in self._jobs.values() if j.state == "queued" and j is not job)
            if self._engine.cancel_event.is_set():
                job.state, job.message = "cancelled", "Cancelled"
                self._emit("job", job=job_dict(job))
                continue
            job.state, job.message = "working", ""
            self._emit("job", job=job_dict(job), index=i, total=total,
                        target=int(opts.target_mb * MB) if opts.target_mb else 0)

            def report(frac, projected, job=job, i=i):
                now = time.monotonic()
                if now - self._last_progress < 0.12 and frac < 1.0:
                    return
                self._last_progress = now
                self._emit("progress", id=job.iid, frac=frac, projected=projected,
                           overall=(i + frac) / total)

            try:
                out = self._engine.condense(job, opts, report)
                new = os.path.getsize(out)
                if opts.mode != "compress":
                    job.state, job.out_path, job.new_size = "done", out, new
                elif new >= job.size:
                    os.remove(out)
                    job.state, job.message = "skipped", "Already compact, original kept"
                else:
                    job.state, job.out_path, job.new_size = "done", out, new
                    self._add_saved(job.size - new)
            except Skip as e:
                self._cleanup()
                job.state, job.message = "skipped", str(e)
            except Cancelled:
                self._cleanup()
                job.state, job.message = "cancelled", "Cancelled"
            except Exception as e:  # noqa: BLE001 - shown on the row
                self._cleanup()
                job.state, job.message = "error", str(e) or e.__class__.__name__
            if job.state != "done":
                job.action = ""
            self._emit("job", job=job_dict(job))
        with self._lock:
            self._running = False
        jobs = [j for j in jobs if j.iid in self._jobs]
        done = [j for j in jobs if j.state == "done"]
        self._emit("finished", cancelled=self._engine.cancel_event.is_set(), mode=opts.mode,
                    done=len(done), failed=sum(j.state == "error" for j in jobs),
                    before=sum(j.size for j in done), after=sum(j.new_size for j in done))

    def _add_saved(self, n):
        st = self._settings["stats"]
        st["saved"] += max(0, int(n))
        st["files"] += 1
        self._save_settings()
        self._emit("stats", stats=dict(st))

    def reset_stats(self):
        self._settings["stats"] = {"saved": 0, "files": 0}
        self._save_settings()
        return dict(self._settings["stats"])

    # -- clipboard

    def copy_files(self, ids):
        """Put the pressed files of these belt items on the clipboard."""
        paths = self._outputs(ids)
        if not paths:
            return {"error": "Nothing pressed to copy yet."}
        if not copy_files(paths):
            return {"error": "Couldn't reach the clipboard. Try again."}
        return {"ok": True, "count": len(paths)}

    def _outputs(self, ids):
        return [j.out_path for i in ids or [] if (j := self._jobs.get(i))
                and j.state == "done" and j.out_path and os.path.isfile(j.out_path)]

    def drag_out(self, ids):
        """Drag the pressed files of these belt items out of the window (mouse is held down)."""
        paths = self._outputs(ids)
        if not paths:
            return {"error": "Nothing pressed to drag yet."}
        return start_file_drag(self._window, paths)

    def drag_clip(self):
        """Drag the GIF or sticker just made out of the window."""
        if not self._clip_out or not os.path.isfile(self._clip_out):
            return {"error": "Make one first."}
        return start_file_drag(self._window, [self._clip_out])

    def paste(self):
        """Put what's on the clipboard on the belt: copied files, or a copied picture
        (a screenshot), which is saved as a PNG and pressed into Downloads."""
        what, got = read_clipboard()
        if what == "files":
            return {**self.add_paths(got), "pasted": "files"}
        if what == "picture":
            folder = pasted_dir()
            try:
                os.makedirs(folder, exist_ok=True)
                path = unique_in(folder, time.strftime("Pasted picture %Y-%m-%d %H.%M.%S.png"))
                pic = got if got.mode in ("RGB", "RGBA", "L", "LA", "P") else got.convert("RGBA")
                pic.save(path, "PNG")
            except OSError as e:
                return {"error": f"Couldn't keep the pasted picture: {e}"}
            res = self.add_paths([path])
            for j in res["added"]:
                self._jobs[j["id"]].dest = downloads_dir()
            return {**res, "pasted": "picture"}
        return {"added": [], "empty": True}

    # -- GIFs and stickers

    CLIP_MAX = {"gif": 30.0, "sticker": 10.0}            # seconds
    CLIP_LIMIT = {"gif": 10 * MB, "sticker": 500 * 1024}  # Discord's free limit, WhatsApp's sticker limit

    def clip_make(self, job_id, opts):
        """Make a looping GIF or WebP sticker from part of a video, in the background.
        Sends "clip" events; the finished picture comes from clip_result()."""
        job = self._jobs.get(job_id)
        if not job or job.kind != "Video":
            return {"error": "Pick a video first."}
        if self._clip and self._clip._proc:
            return {"error": "Already making one."}
        opts = opts or {}
        fmt = "sticker" if opts.get("format") == "sticker" else "gif"
        try:
            start, end = float(opts.get("start") or 0), float(opts.get("end") or 0)
            width = max(120, min(1280, int(opts.get("width") or 480)))
            fps = max(5, min(30, int(opts.get("fps") or 15)))
            limit = float(opts.get("limit_kb") or 0) * 1024
        except (TypeError, ValueError):
            return {"error": "Those settings don't look right."}
        if end - start < 0.5:
            return {"error": "Pick at least half a second."}
        if end - start > self.CLIP_MAX[fmt] + 0.05:
            what = "Stickers" if fmt == "sticker" else "GIFs"
            return {"error": f"{what} can be up to {int(self.CLIP_MAX[fmt])} seconds. Pick a shorter part."}
        if fmt == "sticker":
            limit = min(limit or self.CLIP_LIMIT["sticker"], self.CLIP_LIMIT["sticker"])
        if self._clip is None:
            self._clip = self._side_engine()
        eng = self._clip
        eng.cancel_event.clear()
        folder = self._settings.get("out_dir") or job.dest or os.path.dirname(job.path)
        if not os.path.isdir(folder):
            folder = os.path.dirname(job.path)
        stem = os.path.splitext(os.path.basename(job.path))[0]
        out = unique_in(folder, f"{stem} {'sticker.webp' if fmt == 'sticker' else 'clip.gif'}")
        threading.Thread(target=self._clip_work, daemon=True,
                         args=(eng, job, fmt, start, end - start, width, fps, int(limit), out)).start()
        return {"ok": True}

    def _clip_work(self, eng, job, fmt, start, length, width, fps, limit, out):
        last = [0.0]

        def report(frac, attempt):
            now = time.monotonic()
            if now - last[0] >= 0.15 or frac >= 1.0 or frac == 0:
                last[0] = now
                self._emit("clip", stage="progress", frac=frac, attempt=attempt or 0)

        self._clip_out = None
        try:
            path, w, f = eng.make_clip(job.path, start, length, fmt, width, fps, limit, out, report)
        except Cancelled:
            if os.path.exists(out):
                os.remove(out)
            self._emit("clip", stage="cancelled")
            return
        except Exception as e:  # noqa: BLE001
            if os.path.exists(out):
                try:
                    os.remove(out)
                except OSError:
                    pass
            self._emit("clip", stage="error", message=str(e) or e.__class__.__name__)
            return
        self._clip_out = path
        size = os.path.getsize(path)
        self._emit("clip", stage="done", name=os.path.basename(path), size=size, width=w, fps=f,
                   format=fmt, path=path)

    def clip_result(self):
        """The finished GIF or sticker as a data: URL, if it's small enough to show."""
        p = self._clip_out
        if not p or not os.path.isfile(p) or os.path.getsize(p) > 12 * MB:
            return None
        import base64
        mime = "image/webp" if p.lower().endswith(".webp") else "image/gif"
        with open(p, "rb") as f:
            return f"data:{mime};base64," + base64.b64encode(f.read()).decode()

    def clip_cancel(self):
        if self._clip:
            self._clip.cancel()
        return True

    def clip_copy(self):
        ok = bool(self._clip_out) and copy_files([self._clip_out])
        return {"ok": True} if ok else {"error": "Couldn't reach the clipboard. Try again."}

    def clip_reveal(self):
        if self._clip_out and os.path.exists(self._clip_out):
            reveal(self._clip_out)
            return True
        return False

    def _cleanup(self):
        p = self._engine.current_out
        if p and os.path.exists(p):
            try:
                os.remove(p)
            except OSError:
                pass

    # -- sharing

    def _share_state(self):
        files = []
        for p in self._share_paths:
            try:
                files.append({"path": p, "name": os.path.basename(p), "size": os.path.getsize(p)})
            except OSError:
                pass
        qr = None
        if self._server and HAS_QR:
            q = qrcode.QRCode(border=0, error_correction=qrcode.constants.ERROR_CORRECT_M)
            q.add_data(self._server.url)
            q.make(fit=True)
            qr = ["".join("1" if c else "0" for c in row) for row in q.get_matrix()]
        return {"on": bool(self._server), "url": self._server.url if self._server else "",
                "code": nice_code(self._server.code) if self._server else "",
                "base": self._server.base_url if self._server else "",
                "qr": qr, "files": files, "receive_dir": self._receive_dir(),
                "auto_add": bool(self._settings.get("auto_add")),
                "gdrive": google_drive_folder()}

    def _share_add(self, paths):
        for p in paths:
            p = os.path.abspath(p)
            if os.path.isfile(p) and p not in self._share_paths:
                self._share_paths.append(p)
        if self._server:
            self._server.set_files(list(self._share_paths))
        return self._share_state()

    def share_open(self, ids):
        rows = [self._jobs[i] for i in (ids or []) if i in self._jobs] or list(self._jobs.values())
        paths = [j.out_path if j.state == "done" and j.out_path and os.path.exists(j.out_path)
                 else j.path for j in rows]
        return self._share_add(paths)

    def share_pick(self):
        return self._share_add(self._dialog("OPEN", allow_multiple=True))

    def share_add_paths(self, paths):
        return self._share_add([p for p in paths or [] if os.path.isfile(p)])

    def share_remove(self, path):
        if path in self._share_paths:
            self._share_paths.remove(path)
        if self._server:
            self._server.set_files(list(self._share_paths))
        return self._share_state()

    def share_toggle(self):
        if self._server:
            self._server.stop()
            self._server = None
            self._emit("share-log", msg="Stopped sharing")
            return self._share_state()
        if lan_ip().startswith("127."):
            return {**self._share_state(), "error": "This PC isn't connected to a network."}
        srv = ShareServer(self._receive_dir(), self._share_log, thumbnail=self._engine.thumbnail)
        srv.set_files(list(self._share_paths))
        try:
            srv.start()
        except OSError as e:
            return {**self._share_state(), "error": f"Couldn't start sharing: {e}"}
        self._server = srv
        self._emit("share-log", msg=f"Sharing with code {nice_code(srv.code)}")
        return self._share_state()

    def _share_log(self, msg, received=None):
        self._emit("share-log", msg=msg)
        if received and self._settings.get("auto_add") and not self._running:
            res = self.add_paths([received])
            if res.get("added"):
                self._emit("jobs-added", jobs=res["added"])

    # -- receiving by code

    def receive_find(self, code):
        code = clean_code(code)
        if not code:
            return {"error": "Type the 6-digit code from the other device."}
        found = find_sender(code)
        if not found:
            return {"error": "Couldn't find that code. Check the digits, and that both devices "
                             "are on the same Wi-Fi and the other one is still sharing."}
        base, host = found
        try:
            files = _http_json(f"{base}/c/{code}/list")
        except Exception:
            return {"error": f"Found {host}, but couldn't read its files. Try again."}

        def thumb(f):
            if not f.get("thumb"):
                return None
            try:
                with urllib.request.urlopen(f"{base}/c/{code}/t/{f['id']}", timeout=20) as r:
                    import base64
                    return "data:image/jpeg;base64," + base64.b64encode(r.read()).decode("ascii")
            except Exception:
                return None

        import urllib.request
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=6) as pool:
            thumbs = list(pool.map(thumb, files[:120]))
        out = []
        for i, f in enumerate(files):
            out.append({"id": f["id"], "name": f["name"], "size": f["size"], "kind": f.get("kind", "File"),
                        "thumb": thumbs[i] if i < len(thumbs) else None})
        self._recv = {"base": base, "code": code, "host": host, "files": {f["id"]: f for f in files}}
        self._emit("share-log", msg=f"Connected to {host}")
        return {"host": host, "code": nice_code(code), "files": out, "receive_dir": self._receive_dir()}

    def receive_download(self, ids):
        r = self._recv
        if not r:
            return {"error": "Find a code first."}
        picked = []
        for i in ids or []:
            try:
                i = int(i)
            except (TypeError, ValueError):
                continue
            if i in r["files"]:
                picked.append(i)
        threading.Thread(target=self._receive_work, args=(r, picked), daemon=True).start()
        return {"ok": True}

    def _receive_work(self, r, ids):
        import urllib.request
        folder = self._receive_dir()
        for i in ids:
            f = r["files"][i]
            self._emit("recv", id=i, state="working", frac=0)
            dest = part = None
            try:
                os.makedirs(folder, exist_ok=True)
                dest = unique_in(folder, safe_filename(f["name"]))
                part = dest + ".part"
                with urllib.request.urlopen(f"{r['base']}/c/{r['code']}/f/{i}", timeout=20) as resp, \
                        open(part, "wb") as out:
                    total = int(resp.headers.get("Content-Length") or f.get("size") or 0)
                    done, last = 0, 0.0
                    while chunk := resp.read(1024 * 1024):
                        out.write(chunk)
                        done += len(chunk)
                        if time.time() - last > 0.15 and total:
                            last = time.time()
                            self._emit("recv", id=i, state="working", frac=min(done / total, 1))
                if total and done < total:
                    raise OSError("the connection dropped")
                os.replace(part, dest)
                self._emit("recv", id=i, state="done", frac=1, path=dest)
                self._emit("share-log", msg=f"Downloaded {os.path.basename(dest)} from {r['host']}")
                if self._settings.get("auto_add") and not self._running:
                    res = self.add_paths([dest])
                    if res.get("added"):
                        self._emit("jobs-added", jobs=res["added"])
            except Exception as e:
                if part:
                    try:
                        os.remove(part)
                    except OSError:
                        pass
                self._emit("recv", id=i, state="error", message=str(e) or "download failed")

    def receive_reveal(self, path):
        if path and os.path.exists(path):
            reveal(path)

    # -- updates

    def check_update(self):
        cur = build_info()
        if cur["build"] <= 0 or not update_asset_name():
            return {"available": False, "current": cur["version"]}
        try:
            with _web(UPDATE_BASE + "version.json", timeout=8) as r:
                latest = json.loads(r.read().decode("utf-8"))
        except Exception:
            return {"available": False, "current": cur["version"], "offline": True}
        self._update = latest
        avail = int(latest.get("build", 0)) > cur["build"]
        return {"available": avail, "current": cur["version"], "latest": latest.get("version"),
                "notes": latest.get("notes", "")}

    def install_update(self):
        if self._running:
            return {"error": "Wait for the press to finish, then update."}
        if self._updating:
            return {"ok": True}
        target = install_target()
        asset = update_asset_name()
        if not target or not asset:
            return {"error": "This copy can't update itself. Download the new version from GitHub instead."}
        if not os.access(os.path.dirname(target) if IS_MAC else target, os.W_OK):
            return {"error": ("Move Condenser into your Applications folder first, then update."
                              if IS_MAC else "Condenser's folder is read-only, so it can't update itself.")}
        self._updating = True
        threading.Thread(target=self._update_work, args=(target, asset), daemon=True).start()
        return {"ok": True}

    def _update_work(self, target, asset):
        tmp = tempfile.mkdtemp(prefix="condenser_update_")
        try:
            zpath = os.path.join(tmp, asset)
            with _web(UPDATE_BASE + asset, timeout=30) as r, open(zpath, "wb") as out:
                total = int(r.headers.get("Content-Length") or 0)
                done, last = 0, 0.0
                while chunk := r.read(1024 * 1024):
                    out.write(chunk)
                    done += len(chunk)
                    if total and time.time() - last > 0.2:
                        last = time.time()
                        self._emit("update", stage="download", frac=done / total)
            if total and done < total:
                raise OSError("the download was cut short")
            self._emit("update", stage="unpack", frac=1)
            out_dir = os.path.join(tmp, "new")
            os.makedirs(out_dir)
            if IS_MAC:
                subprocess.run(["ditto", "-x", "-k", zpath, out_dir], check=True)
                new = os.path.join(out_dir, "Condenser.app")
            else:
                with zipfile.ZipFile(zpath) as z:
                    z.extractall(out_dir)
                new = os.path.join(out_dir, "Condenser")
                if not os.path.isfile(os.path.join(new, "Condenser.exe")):
                    raise OSError("the download didn't contain Condenser")
            if not os.path.exists(new):
                raise OSError("the download didn't contain Condenser")
            os.remove(zpath)
            launch_swap(target, new, tmp)
            self._emit("update", stage="restart", frac=1)
            time.sleep(0.8)
            w = self._window
            if w:
                w.destroy()
        except Exception as e:
            self._updating = False
            shutil.rmtree(tmp, ignore_errors=True)
            self._emit("update", stage="error", message=str(e) or "unknown error")

    def copy(self, text):
        return set_clipboard(text)

    def open_received(self):
        d = self._receive_dir()
        os.makedirs(d, exist_ok=True)
        reveal(d)

    def change_received(self):
        paths = self._dialog("FOLDER")
        if paths:
            self._settings["receive_dir"] = os.path.abspath(paths[0])
            self._save_settings()
            if self._server:
                self._server.receive_dir = self._settings["receive_dir"]
        return self._share_state()

    def bluetooth(self):
        if IS_MAC:
            return self._airdrop()
        exe = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "fsquirt.exe")
        if not os.path.exists(exe):
            return {"error": "Bluetooth file transfer isn't available on this PC."}
        subprocess.Popen([exe, "-send"])
        if self._share_paths:
            set_clipboard(os.path.dirname(self._share_paths[0]))
            return {"msg": "Bluetooth is open. Pick your device, then Browse: the files' folder is "
                           "on your clipboard, so paste it (Ctrl+V) into the address bar."}
        return {"msg": "Bluetooth is open. Pick your device, then choose the files."}

    def _airdrop(self):
        """Mac: hand the files to the AirDrop sheet; Finder is the fallback."""
        paths = [p for p in self._share_paths if os.path.exists(p)]
        if not paths:
            return {"error": "Add some files to send first."}
        try:
            from AppKit import NSSharingService
            from Foundation import NSURL
            from PyObjCTools import AppHelper

            def go():
                svc = NSSharingService.sharingServiceNamed_("com.apple.share.AirDrop")
                items = [NSURL.fileURLWithPath_(p) for p in paths]
                if svc is None or not svc.canPerformWithItems_(items):
                    reveal(paths[0])
                    return
                svc.performWithItems_(items)
            AppHelper.callAfter(go)
            return {"msg": "AirDrop is open. Pick a nearby iPhone, iPad or Mac."}
        except Exception:
            reveal(paths[0])
            return {"msg": "The files are selected in Finder: right-click them, then Share > AirDrop."}

    def google_drive(self):
        if not self._share_paths:
            return {"error": "Add some files to send first."}
        drive = google_drive_folder()
        if not drive:
            webbrowser.open("https://drive.google.com/drive/my-drive")
            reveal(self._share_paths[0])
            return {"msg": "Google Drive is open in your browser. Drag the files from the " +
                           ("Finder" if IS_MAC else "Explorer") + " window onto the Drive page to upload them."}
        dest = os.path.join(drive, APP_NAME)
        paths = list(self._share_paths)

        def work():
            try:
                os.makedirs(dest, exist_ok=True)
                for p in paths:
                    shutil.copy2(p, unique_in(dest, os.path.basename(p)))
                    self._emit("share-log", msg=f"Copied {os.path.basename(p)} to Google Drive")
                self._emit("share-hint", msg=f"Copied to {dest}. Google Drive uploads them on its own.")
            except OSError as e:
                self._emit("share-hint", msg=f"Couldn't copy to Google Drive: {e}")
        threading.Thread(target=work, daemon=True).start()
        return {"msg": f"Copying {len(paths)} file(s) to Google Drive…"}

    # -- window events

    def _on_drop(self, e):
        files = ((e or {}).get("dataTransfer") or {}).get("files") or []
        paths = [f.get("pywebviewFullPath") for f in files if isinstance(f, dict) and f.get("pywebviewFullPath")]
        # a pressed file or GIF dragged out and let go over this window again: not new work
        made = {os.path.normcase(j.out_path) for j in self._jobs.values() if j.out_path}
        if self._clip_out:
            made.add(os.path.normcase(self._clip_out))
        paths = [p for p in paths if os.path.normcase(os.path.abspath(p)) not in made]
        if paths:
            self._emit("dropped", paths=paths)

    def _on_loaded(self, window=None):
        w = self._window
        try:
            doc = w.dom.document
            noop = lambda e: None
            doc.events.dragenter += DOMEventHandler(noop, True, True)
            doc.events.dragover += DOMEventHandler(noop, True, True, debounce=500)
            doc.events.drop += DOMEventHandler(self._on_drop, True, True)
        except Exception:
            pass

    def _on_shown(self, window=None):
        """Title bar in the theme's colours (Windows 10 2004+ / 11)."""
        _, rail, text, dark = THEME_CHROME.get(self._settings["prefs"].get("theme"), THEME_CHROME["foundry"])
        self.set_chrome(*(self._chrome or (rail, text, dark)))

    def _on_closing(self, window=None):
        for side in (self._pv, self._clip):   # stop a preview or GIF that's still being made
            if side:
                side.cancel()
        if self._running:
            self._engine.cancel()
            if self._worker:
                self._worker.join(timeout=5)
        if self._server:
            self._server.stop()


def main():
    if os.name == "nt":
        try:  # own taskbar icon instead of python's
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Condenser.App")
        except Exception:
            pass
    paths = [os.path.abspath(a) for a in sys.argv[1:] if not a.startswith("-") and os.path.exists(a)]
    inst = Instance()
    if not inst.acquire() and inst.forward(paths):
        return  # the open window has the files now
    api = Api()
    if paths:
        api.add_paths(paths)
    if inst.lock:
        inst.serve(api._incoming)
    if api._settings["prefs"].get("context_menu") and _app_exe():
        threading.Thread(target=lambda: shell_menu(True), daemon=True).start()
    width, height, x, y = 1280, 820, None, None
    try:  # fit inside the area above the taskbar and centre there
        if os.name != "nt":
            raise OSError
        import ctypes
        from ctypes import wintypes
        r = wintypes.RECT()
        ctypes.windll.user32.SystemParametersInfoW(0x30, 0, ctypes.byref(r), 0)
        aw, ah = r.right - r.left, r.bottom - r.top
        width, height = min(width, aw - 40), min(height, ah - 24)
        x, y = r.left + (aw - width) // 2, r.top + (ah - height) // 2
    except Exception:
        pass
    window = webview.create_window(
        APP_NAME, url=os.path.join(app_dir(), "app", "index.html"), js_api=api,
        width=width, height=height, x=x, y=y, min_size=(980, 640),
        background_color=THEME_CHROME.get(api._settings["prefs"].get("theme"), THEME_CHROME["foundry"])[0])
    api._window = window
    window.events.loaded += api._on_loaded
    window.events.shown += api._on_shown
    window.events.closing += api._on_closing
    ico = os.path.join(app_dir(), "condenser.ico")
    if IS_MAC:
        webview.start()
    else:
        webview.start(gui="edgechromium", icon=ico if os.path.exists(ico) else None)


if __name__ == "__main__":
    main()
