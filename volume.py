"""
Cross-platform system volume control.
  macOS   — CoreAudio via ctypes (works with Multi-Output Devices)
  Windows — pycaw via COM
"""

import platform
import ctypes
import struct

SYSTEM = platform.system()


# ---------------------------------------------------------------------------
# macOS — CoreAudio
# ---------------------------------------------------------------------------

if SYSTEM == "Darwin":
    _ca = ctypes.CDLL("/System/Library/Frameworks/CoreAudio.framework/CoreAudio")

    def _fourcc(s: str) -> int:
        return struct.unpack(">I", s.encode("ascii"))[0]

    class _PropAddr(ctypes.Structure):
        _fields_ = [("sel", ctypes.c_uint32), ("scope", ctypes.c_uint32), ("elem", ctypes.c_uint32)]

    def _all_device_ids() -> list[int]:
        addr = _PropAddr(_fourcc("dev#"), _fourcc("glob"), 0)
        size = ctypes.c_uint32(0)
        _ca.AudioObjectGetPropertyDataSize(1, ctypes.byref(addr), 0, None, ctypes.byref(size))
        n = size.value // 4
        buf = (ctypes.c_uint32 * n)()
        _ca.AudioObjectGetPropertyData(1, ctypes.byref(addr), 0, None, ctypes.byref(size), buf)
        return list(buf)

    def _vmvc() -> "_PropAddr":
        return _PropAddr(_fourcc("vmvc"), _fourcc("outp"), 0)

    def get_all_volumes() -> dict[int, float]:
        out = {}
        for dev in _all_device_ids():
            addr, vol, size = _vmvc(), ctypes.c_float(0.0), ctypes.c_uint32(4)
            if _ca.AudioObjectGetPropertyData(dev, ctypes.byref(addr), 0, None, ctypes.byref(size), ctypes.byref(vol)) == 0:
                out[dev] = vol.value
        return out

    def set_all_volumes(level: float):
        for dev in _all_device_ids():
            addr, vol, size = _vmvc(), ctypes.c_float(level), ctypes.c_uint32(4)
            _ca.AudioObjectSetPropertyData(dev, ctypes.byref(addr), 0, None, size, ctypes.byref(vol))

    def restore_volumes(saved: dict[int, float]):
        for dev, level in saved.items():
            addr, vol, size = _vmvc(), ctypes.c_float(level), ctypes.c_uint32(4)
            _ca.AudioObjectSetPropertyData(dev, ctypes.byref(addr), 0, None, size, ctypes.byref(vol))


# ---------------------------------------------------------------------------
# Windows — pycaw
# ---------------------------------------------------------------------------

elif SYSTEM == "Windows":
    from ctypes import cast, POINTER
    from comtypes import CLSCTX_ALL
    from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume

    def _get_endpoint():
        devices = AudioUtilities.GetSpeakers()
        interface = devices.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
        return cast(interface, POINTER(IAudioEndpointVolume))

    def get_all_volumes() -> dict[str, float]:
        ep = _get_endpoint()
        return {"master": ep.GetMasterVolumeLevelScalar()}

    def set_all_volumes(level: float):
        _get_endpoint().SetMasterVolumeLevelScalar(level, None)

    def restore_volumes(saved: dict):
        level = saved.get("master", 1.0)
        _get_endpoint().SetMasterVolumeLevelScalar(level, None)


# ---------------------------------------------------------------------------
# Unsupported platform
# ---------------------------------------------------------------------------

else:
    def get_all_volumes() -> dict:
        return {}

    def set_all_volumes(level: float):
        print(f"[volume] mute not supported on {SYSTEM}")

    def restore_volumes(saved: dict):
        print(f"[volume] unmute not supported on {SYSTEM}")
