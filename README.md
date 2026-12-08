# Condenser

Shrinks videos, photos, audio and other files to fit a target size (in KB, MB or GB), and shares them with a 6-digit code, AirDrop or Google Drive.

**Download:** https://github.com/epic007ok/condenser/releases/latest

## Get it on Windows

Download `Condenser-windows.zip`, unzip it anywhere and run `Condenser.exe`.

## Get it on a Mac

Download the zip for your Mac, double-click it and drag **Condenser** into Applications.

- **Apple Silicon**: M1, M2, M3, M4 Macs. **Intel**: older Macs. Apple menu > About This Mac shows which one you have.
- First open only: macOS blocks apps that aren't from the App Store. Open **System Settings > Privacy & Security** and click **Open Anyway**.

## Updates

Condenser checks this repo when it opens. When a newer build is out, an **Update** button appears at the bottom; click it and Condenser downloads the new version, swaps itself in and restarts. Turn the check off, or run it now, in the control panel (gear icon, or Ctrl+, / Cmd+,).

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
