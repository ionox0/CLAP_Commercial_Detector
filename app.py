"""
CLAP Commercial Detector — macOS menu bar app.

Run:
    python app.py

The app lives in the macOS status bar (top-right). Click the icon to:
- Pick a content type preset or enter a custom prompt
- Start / stop detection
- Toggle auto-mute
- See current status and confidence
"""

import ctypes
import ctypes.util
import queue
import struct
import subprocess
import threading
import time
from threading import Event

import sounddevice as sd
import rumps

from detector import DEFAULT_COMMERCIAL_PROMPT, run as run_detector

# ---------------------------------------------------------------------------
# Content type presets
# ---------------------------------------------------------------------------
PRESETS = {
    "NFL Football":    "NFL football game with play-by-play commentary and stadium crowd noise",
    "NBA Basketball":  "NBA basketball game with play-by-play commentary and crowd noise",
    "MLB Baseball":    "MLB baseball game with play-by-play commentary and ballpark crowd",
    "NHL Hockey":      "NHL hockey game with play-by-play commentary and arena crowd noise",
    "News Broadcast":  "television news broadcast with anchor speaking in a quiet studio",
    "Late Night TV":   "late night talk show host speaking to studio audience with applause",
    "Custom…":         None,
}

# Status bar icons (text-based — replace with .icns paths for a real icon)
ICON_IDLE       = "📺"
ICON_LISTENING  = "🎧"
ICON_CONTENT    = "✅"
ICON_COMMERCIAL = "🔇"
ICON_LOADING    = "⏳"

# Consecutive windows required to switch state
DEBOUNCE_COUNT = 2


def find_blackhole_device() -> int | None:
    """Return the sounddevice index of BlackHole if installed, else None."""
    print("Available audio input devices:", flush=True)
    for i, dev in enumerate(sd.query_devices()):
        if dev["max_input_channels"] > 0:
            print(f"  [{i}] {dev['name']}  (in={dev['max_input_channels']})", flush=True)
        if "blackhole input" in dev["name"].lower() and dev["max_input_channels"] > 0:
            return i
    return None


# ---------------------------------------------------------------------------
# CoreAudio volume control — enumerates all output devices individually,
# so Multi-Output Device sub-devices are each muted/restored correctly.
# ---------------------------------------------------------------------------
_ca = ctypes.CDLL('/System/Library/Frameworks/CoreAudio.framework/CoreAudio')

def _fourcc(s: str) -> int:
    return struct.unpack('>I', s.encode('ascii'))[0]

class _PropAddr(ctypes.Structure):
    _fields_ = [('sel', ctypes.c_uint32), ('scope', ctypes.c_uint32), ('elem', ctypes.c_uint32)]

def _all_device_ids() -> list[int]:
    addr = _PropAddr(_fourcc('dev#'), _fourcc('glob'), 0)
    size = ctypes.c_uint32(0)
    _ca.AudioObjectGetPropertyDataSize(1, ctypes.byref(addr), 0, None, ctypes.byref(size))
    n = size.value // 4
    buf = (ctypes.c_uint32 * n)()
    _ca.AudioObjectGetPropertyData(1, ctypes.byref(addr), 0, None, ctypes.byref(size), buf)
    return list(buf)

def _vmvc_addr() -> '_PropAddr':
    return _PropAddr(_fourcc('vmvc'), _fourcc('outp'), 0)

def get_all_volumes() -> dict[int, float]:
    """Return {device_id: volume} for every device that supports vmvc."""
    out = {}
    for dev in _all_device_ids():
        addr = _vmvc_addr()
        vol  = ctypes.c_float(0.0)
        size = ctypes.c_uint32(4)
        if _ca.AudioObjectGetPropertyData(dev, ctypes.byref(addr), 0, None, ctypes.byref(size), ctypes.byref(vol)) == 0:
            out[dev] = vol.value
    return out

def set_all_volumes(level: float):
    """Set volume on every device that supports vmvc."""
    for dev in _all_device_ids():
        addr = _vmvc_addr()
        vol  = ctypes.c_float(level)
        size = ctypes.c_uint32(4)
        _ca.AudioObjectSetPropertyData(dev, ctypes.byref(addr), 0, None, size, ctypes.byref(vol))

def restore_volumes(saved: dict[int, float]):
    for dev, level in saved.items():
        addr = _vmvc_addr()
        vol  = ctypes.c_float(level)
        size = ctypes.c_uint32(4)
        _ca.AudioObjectSetPropertyData(dev, ctypes.byref(addr), 0, None, size, ctypes.byref(vol))


class CommercialDetectorApp(rumps.App):
    def __init__(self):
        super().__init__(ICON_IDLE, quit_button=None)

        self._stop_event: Event | None = None
        self._thread: threading.Thread | None = None
        self._is_muted = False
        self._pre_mute_volumes: dict[int, float] = {}
        self._capture_device: int | None = None
        self._content_prompt: str | None = None
        self._content_label = ""
        self._result_queue: queue.Queue = queue.Queue()
        self._consecutive: int = 0       # + = commercial streak, - = content streak
        self._current_state: bool | None = None  # True = commercial, False = content
        self._sample_timer: threading.Timer | None = None
        self._sample_interval = 30       # seconds between checks while muted

        # ---- menu layout ----
        self._status_item   = rumps.MenuItem("Status: idle")
        self._status_item.set_callback(None)  # non-clickable label

        self._content_item  = rumps.MenuItem("Content: none selected")
        self._content_item.set_callback(None)

        # Preset submenu
        preset_menu = rumps.MenuItem("Set content type")
        for name in PRESETS:
            preset_menu[name] = rumps.MenuItem(name, callback=self._on_preset)

        self._start_stop  = rumps.MenuItem("Start", callback=self._on_start_stop)
        self._unmute_now  = rumps.MenuItem("Unmute now", callback=self._on_unmute_now)

        self.menu = [
            self._status_item,
            self._content_item,
            None,
            preset_menu,
            None,
            self._start_stop,
            self._unmute_now,
            None,
            rumps.MenuItem("Quit", callback=self._on_quit),
        ]

    # ------------------------------------------------------------------
    # Menu callbacks
    # ------------------------------------------------------------------

    def _on_preset(self, sender):
        name = sender.title
        if PRESETS[name] is None:
            prompt = self._ask_content_prompt()
            if not prompt:
                return
            label = f"Custom: {prompt[:40]}…" if len(prompt) > 40 else f"Custom: {prompt}"
        else:
            prompt = PRESETS[name]
            label = name

        self._content_prompt = prompt
        self._content_label = label
        self._content_item.title = f"Content: {label}"

        # Auto-restart if already running
        if self._thread and self._thread.is_alive():
            self._stop_detection()
            self._start_detection()

    def _on_start_stop(self, _):
        if self._thread and self._thread.is_alive():
            self._stop_detection()
        else:
            self._start_detection()

    def _on_unmute_now(self, _):
        self._do_unmute()

    def _on_quit(self, _):
        self._stop_detection()
        if self._is_muted:
            self._do_unmute()
        rumps.quit_application()

    # ------------------------------------------------------------------
    # Detection control
    # ------------------------------------------------------------------

    def _ask_content_prompt(self) -> str | None:
        result = subprocess.run(
            ["osascript", "-e",
             'display dialog "What are you watching?" default answer '
             '"e.g. NFL football game with play-by-play commentary" '
             'with title "Commercial Detector" buttons {"Cancel", "Start"} default button "Start"'],
            capture_output=True, text=True,
        )
        if result.returncode != 0:
            return None
        # Output: "button returned:Start, text returned:NFL football..."
        for part in result.stdout.strip().split(", "):
            if part.startswith("text returned:"):
                return part.removeprefix("text returned:").strip() or None
        return None

    def _start_detection(self):
        if not self._content_prompt:
            prompt = self._ask_content_prompt()
            if not prompt:
                return
            self._content_prompt = prompt
            self._content_item.title = f"Content: {prompt[:50]}"

        self._capture_device = None
        print("Audio source: MacBook Pro Microphone")

        self.title = ICON_LOADING
        self._status_item.title = "Status: loading model…"
        self._start_stop.title = "Stop"

        self._stop_event = Event()
        self._thread = threading.Thread(
            target=self._detection_thread,
            daemon=True,
        )
        self._thread.start()

    def _stop_detection(self):
        if self._stop_event:
            self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=5)
        self._stop_event = None
        self._thread = None
        self.title = ICON_IDLE
        self._status_item.title = "Status: idle"
        self._start_stop.title = "Start"
        if self._is_muted:
            self._do_unmute()

    @rumps.timer(1)
    def _poll_results(self, _):
        """Runs on the main thread — safe to update UI here."""
        try:
            is_commercial, confidence = self._result_queue.get_nowait()
        except queue.Empty:
            return

        if is_commercial:
            self._consecutive = max(1, self._consecutive + 1)
        else:
            self._consecutive = min(-1, self._consecutive - 1)

        new_state = (
            True  if self._consecutive >=  DEBOUNCE_COUNT else
            False if self._consecutive <= -DEBOUNCE_COUNT else
            self._current_state
        )

        pct = f"{confidence:.0%}"
        streak = f"{abs(self._consecutive)}/{DEBOUNCE_COUNT}"
        self._current_state = new_state

        if new_state is True:
            self.title = ICON_COMMERCIAL
            self._status_item.title = f"Status: COMMERCIAL ({pct}) [{streak}]"
            if not self._is_muted:
                self._do_mute()
        elif new_state is False:
            self.title = ICON_CONTENT
            self._status_item.title = f"Status: content ({pct}) [{streak}]"
            if self._is_muted:
                self._do_unmute()
        else:
            self._status_item.title = f"Status: deciding… ({pct}) [{streak}]"

    def _detection_thread(self):
        def on_result(is_commercial, scores, confidence):
            print(f"[{time.strftime('%H:%M:%S')}]")
            for label, prob in sorted(scores.items(), key=lambda x: -x[1]):
                bar = "█" * int(prob * 30)
                print(f"  {prob:5.1%}  {bar:<30}  {label[:60]}")
            print()
            self._result_queue.put((is_commercial, confidence))

        run_detector(
            commercial_prompt=DEFAULT_COMMERCIAL_PROMPT,
            content_prompt=self._content_prompt,
            window_secs=5,
            device_index=self._capture_device,
            on_result=on_result,
            stop_event=self._stop_event,
        )

    # ------------------------------------------------------------------
    # Mute helpers
    # ------------------------------------------------------------------

    def _do_mute(self):
        self._pre_mute_volumes = get_all_volumes()
        print(f"Muting {len(self._pre_mute_volumes)} devices", flush=True)
        set_all_volumes(0.0)
        self._is_muted = True
        self._schedule_sample()

    def _do_unmute(self):
        if self._sample_timer:
            self._sample_timer.cancel()
            self._sample_timer = None
        restore_volumes(self._pre_mute_volumes)
        print(f"Unmuting {len(self._pre_mute_volumes)} devices", flush=True)
        self._is_muted = False

    def _schedule_sample(self):
        self._sample_timer = threading.Timer(self._sample_interval, self._sample_unmute)
        self._sample_timer.daemon = True
        self._sample_timer.start()

    def _sample_unmute(self):
        """Briefly restore volume so the mic can hear the stream and reclassify."""
        if not self._is_muted:
            return
        print("Sampling audio to check for content…", flush=True)
        restore_volumes(self._pre_mute_volumes)
        # Wait one classification window, then re-mute if still commercial
        time.sleep(6)
        if self._is_muted:  # still muted (poll_results hasn't unmuted it)
            print("Still commercial — re-muting", flush=True)
            set_all_volumes(0.0)
            self._schedule_sample()
        # if poll_results called _do_unmute during the 6s window, we're done


if __name__ == "__main__":
    CommercialDetectorApp().run()
