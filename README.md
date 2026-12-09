# Condenser

Shrinks videos, photos, audio and other files to fit a target size (in KB, MB or GB), and shares them with a 6-digit code, AirDrop or Google Drive.

## Four jobs, one press

Pick a tab above the settings and the big button does that job:

- **Compress**: shrink videos, photos, songs and PDFs to a size limit.
- **Convert**: change the format at the same quality. MOV, MKV or WebM to MP4 (and back), a video's sound to MP3, M4A or WAV, photos to JPG, PNG or WebP (iPhone HEIC included), songs to MP3, M4A, WAV or FLAC.
- **Fix**: turn sideways videos and photos, mirror them, or crop them to 9:16 (TikTok, Shorts, Reels), 1:1, 4:5 (Instagram) or 16:9 (YouTube).
- **Clean**: take out hidden info before you post: GPS location, camera model, dates, names and edit history, or just the location. Photos, videos, songs and PDFs. The picture and sound aren't re-encoded, so nothing is lost.

Done a file already? Drop it in again to give it another job.

**Download:** https://github.com/epic007ok/condenser/releases/latest

## Get it on Windows

Download `Condenser-windows.zip`, unzip it anywhere and run `Condenser.exe`.

## Get it on a Mac

Download the zip for your Mac, double-click it and drag **Condenser** into Applications.

- **Apple Silicon**: M1, M2, M3, M4 Macs. **Intel**: older Macs. Apple menu > About This Mac shows which one you have.
- First open only: macOS blocks apps that aren't from the App Store. Open **System Settings > Privacy & Security** and click **Open Anyway**.

## Updates

Condenser checks this repo when it opens. When a newer build is out, an **Update** button appears at the bottom; click it and Condenser downloads the new version, swaps itself in and restarts. Turn the check off, or run it now, in the control panel (gear icon, or Ctrl+, / Cmd+,).

## Handy extras

- **Size presets**: one click for Discord (10 MB), Email (25 MB), Nitro Basic (50 MB), WhatsApp (100 MB) and Nitro (500 MB).
- **Trim**: click a video or song, then Trim, and drag the handles to keep only the part you want. A shorter clip gets more data per second, so it looks better at the same size.
- **Preview 5 s**: presses a 5-second piece with your settings and shows it next to the original with a slider, plus how big the file will be and how long the whole video will take.
- **A queue**: drop files or whole folders on the window, even while it's pressing. They join the line.
- **Right-click > Compress with Condenser**: in File Explorer (on Windows 11 it's under Show more options) and in Finder's Quick Actions. Switch it off in Settings.
- **Moving previews**: videos and GIFs play on the belt and the press. Switch it off in Settings.
- **Ten themes** in Settings, from Foundry to Synthwave, Blueprint and Sakura.
- **Drag it out**: drag a finished file from the Done list (or the pressed block in the press, or a finished GIF) straight into Discord, an email or a folder.
- **Copy the result**: click Copy file under the press (or the copy button on a Done row, or Ctrl+C), then paste it straight into Discord, WhatsApp, an email or a folder.
- **Paste to compress**: press Ctrl+V (⌘V on a Mac) with a screenshot or copied files on the clipboard. A pasted picture's pressed copy goes to your Downloads folder.
- **GIF and sticker maker**: click a video, then Make GIF. Pick a few seconds, a size and how smooth it should be, and it fits it under your limit. Sticker makes a 512 × 512 animated WebP under 500 KB for WhatsApp.
- **PDFs and iPhone photos**: PDFs shrink by re-saving the pictures inside them, and HEIC photos come out as JPEGs that open anywhere.
- **Space saved**: a running total at the bottom of the window. Reset it in Settings > Files.

## Sharing by code

Open **Share**, add files and click **Get a share code**. On the other device:

- **Another Condenser**: Share > Receive, type the code. Every file shows with a preview and its own Download button.
- **A phone or any browser**: open the address shown under the code (or scan the QR code), then type the code.

Both devices need to be on the same Wi-Fi. Ten wrong codes in five minutes lock the share for a while.

## How it's built

Every push to `main` builds Windows and both Macs on GitHub (see `.github/workflows/build.yml`), checks that each one compresses a real video, song and photo and starts up, then replaces the zips on the `latest` release. `version.json` goes up last, and only when all three builds made it, so installed copies never update to a half-finished release.

## Build it yourself on a Mac

```bash
bash "Build Condenser.command"
```

It installs Python with uv, builds `Condenser.app` with PyInstaller and puts it in Applications. Apps built this way open without the Open Anyway step, but they don't update themselves.
