# Condenser

Shrinks videos, photos, audio and other files to fit a target size, and shares them over Wi-Fi, AirDrop or Google Drive.

## Get it on a Mac

Open the **Releases** page of this repo, download the zip for your Mac, double-click it and drag **Condenser** into Applications.

- **Apple Silicon**: M1, M2, M3, M4 Macs. **Intel**: older Macs. Apple menu > About This Mac shows which one you have.
- First open only: macOS blocks apps that aren't from the App Store. Open **System Settings > Privacy & Security** and click **Open Anyway**.

Every push to `main` rebuilds both versions on GitHub's Macs (see `.github/workflows/build-mac.yml`) and replaces the zips on the `latest` release.

## Build it yourself on a Mac

```bash
bash "Build Condenser.command"
```

It installs Python with uv, builds `Condenser.app` with PyInstaller and puts it in Applications. Apps built this way open without the Open Anyway step.
