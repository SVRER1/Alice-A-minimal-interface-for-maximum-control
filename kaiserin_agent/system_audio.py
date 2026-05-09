"""
Windows system volume helpers.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

try:
    from comtypes import CLSCTX_ALL
    from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume

    PYCAW_AVAILABLE = True
except ImportError:
    PYCAW_AVAILABLE = False

import pyautogui


@dataclass
class VolumeControlResult:
    ok: bool
    message: str
    applied_percent: Optional[int] = None
    target_percent: Optional[int] = None
    used_api: bool = False


class VolumeController:
    def __init__(self):
        self.endpoint = self._get_endpoint()

    def _get_endpoint(self):
        if not PYCAW_AVAILABLE:
            return None
        try:
            devices = AudioUtilities.GetSpeakers()
            interface = devices.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
            return interface.QueryInterface(IAudioEndpointVolume)
        except Exception:
            return None

    @property
    def available(self) -> bool:
        return self.endpoint is not None

    def get_percent(self) -> Optional[int]:
        if not self.endpoint:
            return None
        try:
            scalar = float(self.endpoint.GetMasterVolumeLevelScalar())
            return max(0, min(100, round(scalar * 100)))
        except Exception:
            return None

    def set_percent(self, target_percent: int) -> VolumeControlResult:
        target_percent = max(0, min(100, int(target_percent)))
        if self.endpoint:
            try:
                self.endpoint.SetMasterVolumeLevelScalar(target_percent / 100.0, None)
                return VolumeControlResult(True, f"Set volume to {target_percent} percent.", target_percent=target_percent, used_api=True)
            except Exception:
                pass
        return self._fallback_set_percent(target_percent)

    def change_percent(self, delta_percent: int) -> VolumeControlResult:
        current = self.get_percent()
        if current is not None:
            target = max(0, min(100, current + int(delta_percent)))
            result = self.set_percent(target)
            result.applied_percent = target - current
            result.target_percent = target
            if delta_percent >= 0:
                result.message = f"Increased volume by about {abs(result.applied_percent)} percent."
            else:
                result.message = f"Decreased volume by about {abs(result.applied_percent)} percent."
            return result
        return self._fallback_change_percent(delta_percent)

    def nudge(self, direction: str) -> VolumeControlResult:
        key = "volumeup" if direction == "up" else "volumedown"
        pyautogui.press(key)
        return VolumeControlResult(True, f"Adjusted volume {direction}.")

    def toggle_mute(self) -> VolumeControlResult:
        pyautogui.press("volumemute")
        return VolumeControlResult(True, "Toggled mute.")

    def _fallback_set_percent(self, target_percent: int) -> VolumeControlResult:
        current = self._fallback_estimate_percent()
        if current is None:
            return VolumeControlResult(False, "Could not access direct Windows volume control.", target_percent=target_percent)
        delta = target_percent - current
        return self._fallback_change_percent(delta, explicit_target=target_percent)

    def _fallback_change_percent(self, delta_percent: int, explicit_target: Optional[int] = None) -> VolumeControlResult:
        step_size = 2
        step_count = max(1, round(abs(delta_percent) / step_size)) if delta_percent else 0
        if delta_percent > 0:
            for _ in range(step_count):
                pyautogui.press("volumeup")
            return VolumeControlResult(True, f"Increased volume by about {step_count * step_size} percent.", applied_percent=step_count * step_size, target_percent=explicit_target)
        if delta_percent < 0:
            for _ in range(step_count):
                pyautogui.press("volumedown")
            return VolumeControlResult(True, f"Decreased volume by about {step_count * step_size} percent.", applied_percent=-(step_count * step_size), target_percent=explicit_target)
        return VolumeControlResult(True, "Volume already at the requested level.", applied_percent=0, target_percent=explicit_target)

    def _fallback_estimate_percent(self) -> Optional[int]:
        return None
