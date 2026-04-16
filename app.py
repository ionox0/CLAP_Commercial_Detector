"""
CLAP Commercial Detector — cross-platform system tray app.
macOS: menu bar icon  |  Windows: system tray icon

Run:
    python app.py
"""

import logging
import os
import platform
import queue
import socket
import subprocess
import sys
import threading
import time
from threading import Event

# ---------------------------------------------------------------------------
# Single-instance guard — prevents double launch from .app bundle on macOS
# ---------------------------------------------------------------------------
_LOCK_SOCK = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
_LOCK_SOCK.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 0)
try:
    _LOCK_SOCK.bind(("127.0.0.1", 47832))
except OSError:
    sys.exit(0)  # another instance is already running

# ---------------------------------------------------------------------------
# Logging — writes to platform log directory and stdout
# ---------------------------------------------------------------------------
def _log_path() -> str:
    if platform.system() == "Darwin":
        base = os.path.expanduser("~/Library/Logs/CommercialDetector")
    elif platform.system() == "Windows":
        base = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "CommercialDetector", "Logs")
    else:
        base = os.path.expanduser("~/.local/share/CommercialDetector/logs")
    os.makedirs(base, exist_ok=True)
    return os.path.join(base, "app.log")

logging.basicConfig(
    level=logging.DEBUG,
    format="%(asctime)s  %(levelname)-8s  %(message)s",
    handlers=[
        logging.FileHandler(_log_path(), encoding="utf-8"),
        logging.StreamHandler(sys.stdout),
    ],
)
log = logging.getLogger(__name__)
log.info("Log file: %s", _log_path())

import pystray
from PIL import Image, ImageDraw

from detector import DEFAULT_COMMERCIAL_PROMPT, MODEL_ID, run as run_detector
from volume import get_all_volumes, restore_volumes, set_all_volumes

SYSTEM = platform.system()

# ---------------------------------------------------------------------------
# Presets
# ---------------------------------------------------------------------------
PRESETS = {
    "NFL Football":   "NFL football game with play-by-play commentary and stadium crowd noise",
    "NBA Basketball": "NBA basketball game with play-by-play commentary and crowd noise",
    "MLB Baseball":   "MLB baseball game with play-by-play commentary and ballpark crowd",
    "NHL Hockey":     "NHL hockey game with play-by-play commentary and arena crowd noise",
    "News Broadcast": "television news broadcast with anchor speaking in a quiet studio",
    "Late Night TV":  "late night talk show host speaking to studio audience with applause",
}

DEBOUNCE_COUNT  = 2
WINDOW_SECS     = 5
SAMPLE_INTERVAL = 30   # seconds between unmute checks while muted


# ---------------------------------------------------------------------------
# Tray icon images
# ---------------------------------------------------------------------------

def _make_icon(color: str) -> Image.Image:
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.ellipse([4, 4, 60, 60], fill=color)
    return img

ICONS = {
    "idle":       _make_icon("#888888"),
    "loading":    _make_icon("#FFA500"),
    "content":    _make_icon("#00CC44"),
    "commercial": _make_icon("#CC2200"),
}


# ---------------------------------------------------------------------------
# Input dialog (platform-specific)
# ---------------------------------------------------------------------------

def ask_text(prompt: str, title: str, default: str = "") -> str | None:
    if SYSTEM == "Darwin":
        result = subprocess.run(
            ["osascript", "-e",
             f'display dialog "{prompt}" default answer "{default}" '
             f'with title "{title}" buttons {{"Cancel", "OK"}} default button "OK"'],
            capture_output=True, text=True,
        )
        if result.returncode != 0:
            return None
        for part in result.stdout.strip().split(", "):
            if part.startswith("text returned:"):
                return part.removeprefix("text returned:").strip() or None
        return None

    else:  # Windows / Linux
        import tkinter as tk
        from tkinter import simpledialog
        root = tk.Tk()
        root.withdraw()
        value = simpledialog.askstring(title, prompt, initialvalue=default, parent=root)
        root.destroy()
        return value or None


# ---------------------------------------------------------------------------
# App
# ---------------------------------------------------------------------------

class CommercialDetectorApp:
    def __init__(self):
        self._stop_event: Event | None = None
        self._thread: threading.Thread | None = None
        self._is_muted = False
        self._pre_mute_volumes: dict = {}
        self._content_prompt: str | None = None
        self._result_queue: queue.Queue = queue.Queue()
        self._consecutive = 0
        self._current_state: bool | None = None
        self._sample_timer: threading.Timer | None = None

        self._status_text = "Status: idle"
        self._content_text = "Content: none selected"
        self._running = False

        self._icon = pystray.Icon(
            "commercial-detector",
            ICONS["idle"],
            "Commercial Detector",
            menu=self._build_menu(),
        )

    # ------------------------------------------------------------------
    # Menu
    # ------------------------------------------------------------------

    def _build_menu(self) -> pystray.Menu:
        preset_items = [
            pystray.MenuItem(name, self._preset_action(name))
            for name in PRESETS
        ] + [
            pystray.MenuItem("Custom…", self._on_custom_preset),
        ]

        return pystray.Menu(
            pystray.MenuItem(lambda _: self._status_text, None, enabled=False),
            pystray.MenuItem(lambda _: self._content_text, None, enabled=False),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Set content type", pystray.Menu(*preset_items)),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(lambda _: "Stop" if self._running else "Start", self._on_start_stop),
            pystray.MenuItem("Unmute now", self._on_unmute_now),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Quit", self._on_quit),
        )

    def _preset_action(self, name: str):
        def action(icon, item):
            self._set_content(PRESETS[name], name)
        return action

    def _on_custom_preset(self, icon, item):
        prompt = ask_text(
            "Describe the TV content you're watching:",
            "What are you watching?",
            "e.g. Premier League football with crowd noise",
        )
        if prompt:
            label = f"Custom: {prompt[:40]}…" if len(prompt) > 40 else f"Custom: {prompt}"
            self._set_content(prompt, label)

    def _set_content(self, prompt: str, label: str):
        self._content_prompt = prompt
        self._content_text = f"Content: {label}"
        self._icon.update_menu()
        if self._running:
            self._stop_detection()
            self._start_detection()

    # ------------------------------------------------------------------
    # Start / stop
    # ------------------------------------------------------------------

    def _on_start_stop(self, icon, item):
        if self._running:
            self._stop_detection()
        else:
            self._start_detection()

    def _on_unmute_now(self, icon, item):
        self._do_unmute()

    def _on_quit(self, icon, item):
        self._stop_detection()
        if self._is_muted:
            self._do_unmute()
        icon.stop()

    def _start_detection(self):
        if not self._content_prompt:
            prompt = ask_text(
                "Describe the TV content you're watching:",
                "What are you watching?",
                "e.g. NFL football game with play-by-play commentary",
            )
            if not prompt:
                return
            self._content_prompt = prompt
            self._content_text = f"Content: {prompt[:50]}"
            self._icon.update_menu()

        self._running = True
        self._icon.icon = ICONS["loading"]
        self._status_text = "Status: loading model…"
        self._icon.update_menu()

        self._stop_event = Event()
        self._thread = threading.Thread(target=self._detection_thread, daemon=True)
        self._thread.start()

        # Start result polling loop
        self._poll_thread = threading.Thread(target=self._poll_loop, daemon=True)
        self._poll_thread.start()

    def _stop_detection(self):
        if self._stop_event:
            self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=5)
        self._stop_event = None
        self._thread = None
        self._running = False
        self._icon.icon = ICONS["idle"]
        self._status_text = "Status: idle"
        self._icon.update_menu()
        if self._is_muted:
            self._do_unmute()

    # ------------------------------------------------------------------
    # Detection thread
    # ------------------------------------------------------------------

    def _detection_thread(self):
        def on_result(is_commercial, scores, confidence):
            lines = [f"[{time.strftime('%H:%M:%S')}]"]
            for label, prob in sorted(scores.items(), key=lambda x: -x[1]):
                bar = "█" * int(prob * 30)
                lines.append(f"  {prob:5.1%}  {bar:<30}  {label[:60]}")
            log.info("\n".join(lines))
            self._result_queue.put((is_commercial, confidence))

        run_detector(
            commercial_prompt=DEFAULT_COMMERCIAL_PROMPT,
            content_prompt=self._content_prompt,
            window_secs=WINDOW_SECS,
            device_index=None,
            on_result=on_result,
            stop_event=self._stop_event,
        )

    # ------------------------------------------------------------------
    # Result polling (runs in its own thread)
    # ------------------------------------------------------------------

    def _poll_loop(self):
        while self._running:
            try:
                is_commercial, confidence = self._result_queue.get(timeout=1)
                self._handle_result(is_commercial, confidence)
            except queue.Empty:
                pass

    def _handle_result(self, is_commercial: bool, confidence: float):
        if is_commercial:
            self._consecutive = max(1, self._consecutive + 1)
        else:
            self._consecutive = min(-1, self._consecutive - 1)

        new_state = (
            True  if self._consecutive >=  DEBOUNCE_COUNT else
            False if self._consecutive <= -DEBOUNCE_COUNT else
            self._current_state
        )
        self._current_state = new_state

        pct    = f"{confidence:.0%}"
        streak = f"{abs(self._consecutive)}/{DEBOUNCE_COUNT}"

        if new_state is True:
            self._icon.icon = ICONS["commercial"]
            self._status_text = f"Status: COMMERCIAL ({pct}) [{streak}]"
            if not self._is_muted:
                self._do_mute()
        elif new_state is False:
            self._icon.icon = ICONS["content"]
            self._status_text = f"Status: content ({pct}) [{streak}]"
            if self._is_muted:
                self._do_unmute()
        else:
            self._status_text = f"Status: deciding… ({pct}) [{streak}]"

        self._icon.update_menu()

    # ------------------------------------------------------------------
    # Mute / unmute
    # ------------------------------------------------------------------

    def _do_mute(self):
        self._pre_mute_volumes = get_all_volumes()
        log.info("Muting %d devices", len(self._pre_mute_volumes))
        set_all_volumes(0.0)
        self._is_muted = True
        self._schedule_sample()

    def _do_unmute(self):
        if self._sample_timer:
            self._sample_timer.cancel()
            self._sample_timer = None
        restore_volumes(self._pre_mute_volumes)
        log.info("Unmuting %d devices", len(self._pre_mute_volumes))
        self._is_muted = False

    def _schedule_sample(self):
        self._sample_timer = threading.Timer(SAMPLE_INTERVAL, self._sample_unmute)
        self._sample_timer.daemon = True
        self._sample_timer.start()

    def _sample_unmute(self):
        """Briefly restore volume so the mic can hear the stream and reclassify."""
        if not self._is_muted:
            return
        log.info("Sampling audio to check for content…")
        restore_volumes(self._pre_mute_volumes)
        # Wait long enough for: buffer fill (WINDOW_SECS) + inference (~2s) + margin
        time.sleep(WINDOW_SECS + 4)
        if self._is_muted:
            log.info("Still commercial — re-muting")
            set_all_volumes(0.0)
            self._schedule_sample()

    # ------------------------------------------------------------------
    # Run
    # ------------------------------------------------------------------

    def run(self):
        log.info("Starting Commercial Detector (%s)", SYSTEM)
        log.info("Model: %s", MODEL_ID)
        self._icon.run()


if __name__ == "__main__":
    CommercialDetectorApp().run()
