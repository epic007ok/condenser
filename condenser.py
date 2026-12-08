"""
Condenser - a lightweight file shrinker.

  Videos  -> re-encoded to MP4 (H.264 or H.265) with ffmpeg
  Audio   -> re-encoded to AAC (.m4a)
  Images  -> re-saved as JPEG (or WebP when the image has transparency)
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
    "sound": True, "volume": 70, "accent": "yellow", "ui_scale": 100, "motion": "full",
    "tips": True, "tip_delay": 600, "suffix": "_condensed", "open_when_done": False,
    "thumbs": True, "confirm_clear": True, "auto_update": True, "guide_done": False,
}
ACCENTS = ("yellow", "orange", "lime", "cyan", "pink")
IMG_FORMATS = ("auto", "webp", "avif")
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
        folder = opts.out_dir or os.path.dirname(job.path)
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
        if job.kind != "File" and not self.ffmpeg \
                and not (job.kind == "Image" and HAS_PIL):
            raise RuntimeError("ffmpeg is not installed")
        if job.kind == "Video":
            return self._video(job, opts, report)
        if job.kind == "Audio":
            return self._audio(job, opts, report)
        if job.kind == "Image":
            return self._image(job, opts, report)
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

    def _video(self, job, opts, report):
        if opts.target_mb and job.size <= opts.target_mb * MB:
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

        out = self.out_path(job, opts, ".mp4")
        maps = ["-map", "0:v:0"] + (["-map", "0:a?"] if auds else [])
        tail = ["-map_metadata", "0", "-sn", "-dn", "-movflags", "+faststart", out]

        # shortcut: the video track already fits, so only the audio/container changes
        src_v = int(to_float(v.get("bit_rate")) / 1000)
        if target and not scale_needed and fps_out == fps and v.get("codec_name") in ("h264", "hevc") \
                and 0 < src_v <= v_kbps:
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
                    self.run_ffmpeg([*pre, "-i", job.path, "-map", "0:v:0", *args, "-preset", preset,
                                     "-b:v", f"{kbps}k", *p, "-an", "-f", "null", os.devnull],
                                    duration, report, span=(span[0], mid), cwd=td)
                    self.run_ffmpeg([*pre, "-i", job.path, *maps, *args, "-preset", preset,
                                     "-b:v", f"{kbps}k", *q, *audio, *tail],
                                    duration, report, span=(mid, span[1]), cwd=td, project=True)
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
            self.run_ffmpeg([*pre, "-i", job.path, *maps, *args, *audio, *tail],
                            duration, report, span=span, project=True)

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
        a = auds[0]
        ch = a.get("channels") or 2
        kbps = LEVELS[opts.level]["music"]
        if ch == 1:
            kbps = max(64, int(kbps * 0.7) // 16 * 16)
        src = int(to_float(a.get("bit_rate") or info.get("format", {}).get("bit_rate")) / 1000)
        if a.get("codec_name") in ("aac", "mp3", "opus", "vorbis") and 0 < src <= kbps * 1.1:
            raise Skip("Already compact, original kept")
        out = self.out_path(job, opts, ".m4a")
        self.run_ffmpeg(["-i", job.path, "-map", "0:a:0", "-vn", "-c:a", "aac",
                         "-b:a", f"{kbps}k", *(["-ac", "2"] if ch > 2 else []),
                         "-map_metadata", "0", "-movflags", "+faststart", out],
                        duration, report, project=True)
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

    # -- everything else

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
        elif k == "motion":
            out[k] = v if v in ("full", "calm") else d
        elif k == "suffix":
            v = _BAD_CHARS.sub("", str(v or "")).strip()[:30]
            out[k] = v or d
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


def job_dict(job):
    return {"id": job.iid, "name": os.path.basename(job.path), "path": job.path,
            "kind": job.kind, "size": job.size, "state": job.state,
            "new_size": job.new_size, "out_path": job.out_path, "message": job.message}


MEDIA_FILTER = "Media files (" + ";".join(f"*{e}" for e in sorted(VIDEO_EXTS | AUDIO_EXTS | IMAGE_EXTS)) + ")"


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
        self._recv = None
        self._update = None
        self._updating = False
        threading.Thread(target=self._engine.gpu, daemon=True).start()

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
        }

    def save_settings(self, values):
        for k, v in (values or {}).items():
            if k in ("target_mb", "level", "codec", "max_res", "speed", "img_format", "fps_cap", "auto_add"):
                self._settings[k] = v
            elif k == "target_unit" and v in UNITS:
                self._settings[k] = v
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
        if self._running:
            return {"added": [], "error": "Wait for the press to finish before adding files."}
        known = {os.path.normcase(j.path) for j in self._jobs.values()}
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

    def remove(self, ids):
        if self._running:
            return False
        for i in ids or []:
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

    # -- pressing

    def start(self, opts):
        if self._running:
            return {"error": "Already pressing."}
        self.save_settings(opts)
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
                return {"error": "Target size needs to be a number, like 25. Clear it to use Pressure instead."}
        out_dir = self._settings.get("out_dir")
        if out_dir and not os.path.isdir(out_dir):
            return {"error": "The Save to folder doesn't exist any more. Pick another one."}
        todo = [j for j in self._jobs.values() if j.state in ("queued", "error", "cancelled")]
        if not todo:
            return {"error": "Nothing to press. Add some files first." if not self._jobs
                    else "Everything here is already pressed. Add more files."}
        options = Options(
            level=opts.get("level") if opts.get("level") in LEVELS else "Balanced",
            codec=opts.get("codec") if opts.get("codec") in CODECS.values() else "auto",
            max_res=opts.get("max_res") if opts.get("max_res") in RESOLUTIONS.values() else "auto",
            fps_cap=30 if opts.get("fps_cap") else None,
            target_mb=target, out_dir=out_dir,
            speed=opts.get("speed") if opts.get("speed") in SPEEDS else "instant",
            img_format=opts.get("img_format") if opts.get("img_format") in IMG_FORMATS else "auto")
        for j in todo:
            j.state, j.message, j.new_size, j.out_path = "queued", "", 0, ""
        self._running = True
        self._engine.cancel_event.clear()
        self._worker = threading.Thread(target=self._work, args=(todo, options), daemon=True)
        self._worker.start()
        return {"ok": True, "jobs": [job_dict(j) for j in todo]}

    def cancel(self):
        if self._running:
            self._engine.cancel()
        return True

    def _work(self, jobs, opts):
        total = len(jobs)
        for i, job in enumerate(jobs):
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
                if new >= job.size:
                    os.remove(out)
                    job.state, job.message = "skipped", "Already compact, original kept"
                else:
                    job.state, job.out_path, job.new_size = "done", out, new
            except Skip as e:
                self._cleanup()
                job.state, job.message = "skipped", str(e)
            except Cancelled:
                self._cleanup()
                job.state, job.message = "cancelled", "Cancelled"
            except Exception as e:  # noqa: BLE001 - shown on the row
                self._cleanup()
                job.state, job.message = "error", str(e) or e.__class__.__name__
            self._emit("job", job=job_dict(job))
        self._running = False
        done = [j for j in jobs if j.state == "done"]
        self._emit("finished", cancelled=self._engine.cancel_event.is_set(),
                    done=len(done), failed=sum(j.state == "error" for j in jobs),
                    before=sum(j.size for j in done), after=sum(j.new_size for j in done))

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
        """Dark title bar to match the window (Windows 10 2004+ / 11)."""
        if os.name != "nt":
            return
        try:
            import ctypes
            from ctypes import wintypes
            hwnd = wintypes.HWND(int(str(self._window.native.Handle)))
            dwm = ctypes.windll.dwmapi
            on = ctypes.c_int(1)
            dwm.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(on), 4)
            caption = ctypes.c_int(0x001F1C1A)   # #1a1c1f as COLORREF
            dwm.DwmSetWindowAttribute(hwnd, 35, ctypes.byref(caption), 4)
            text = ctypes.c_int(0x00E8EFF1)      # #f1efe8
            dwm.DwmSetWindowAttribute(hwnd, 36, ctypes.byref(text), 4)
        except Exception:
            pass

    def _on_closing(self, window=None):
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
    api = Api()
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
        width=width, height=height, x=x, y=y, min_size=(980, 640), background_color="#24272b")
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
