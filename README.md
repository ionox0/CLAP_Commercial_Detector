# Commercial Detector

Automatically mutes your system audio when a TV commercial is detected, and unmutes when your content resumes.

Uses [CLAP](https://huggingface.co/laion/clap-htsat-unfused) (Contrastive Language-Audio Pretraining) for zero-shot audio classification — no training required.

## How it works

The app listens to your microphone or system audio and classifies each 5-second window against two text prompts:

- A fixed commercial prompt: *"television commercial advertisement with music and voiceover"*
- A content prompt you supply: *"NFL football game with play-by-play commentary and stadium crowd noise"*

When commercials are detected for two consecutive windows, the system volume is muted. When content resumes, it unmutes automatically.

## Install

**macOS** — Download `Commercial-Detector-mac.dmg`, open it, drag the app to Applications.
> First launch: right-click → Open to bypass Gatekeeper (unsigned build).

**Windows** — Run `CommercialDetectorSetup.exe`.

The CLAP model (~400 MB) is downloaded automatically on first launch.

## Usage

1. Click the menu bar / tray icon
2. Select **Set content type** and choose what you're watching (or enter a custom description)
3. Click **Start**

The icon changes color to show the current state:

- Gray — idle
- Orange — loading model
- Green — content detected
- Red — commercial detected (muted)

Use **Unmute now** to restore audio at any time.

## Run from source

Requires Python 3.11+.

```bash
pip install poetry
poetry install
python app.py
```

Or use the CLI directly (no tray, prints classifications to stdout):

```bash
python detector.py --content "NFL football game with play-by-play commentary"
python detector.py --content "CNN news broadcast" --window 3 --device 1
python detector.py --list-devices
```

## Build

```bash
poetry install --with dev
poetry run pyinstaller commercial_detector.spec --noconfirm
```

macOS DMG and Windows installer are built automatically via GitHub Actions on tag push.
