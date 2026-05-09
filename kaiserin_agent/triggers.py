"""
Trigger orchestration for manual activation.
"""

from __future__ import annotations

import logging
import threading
from typing import Callable, Optional

from voice import VoiceProcessor, create_voice_processor

logger = logging.getLogger(__name__)


class TriggerManager:
    def __init__(
        self,
        on_command_callback: Callable[[str], None],
        on_status_callback: Optional[Callable[[str, str], None]] = None,
    ):
        self.on_command_callback = on_command_callback
        self.on_status_callback = on_status_callback
        self.voice_processor: VoiceProcessor = create_voice_processor(
            on_command_callback=on_command_callback,
            on_status_callback=on_status_callback,
        )
        self.activate_source = "manual"

    def arm(self):
        self.activate_source = "manual"
        if self.voice_processor.microphone is not None:
            self._emit("ready", "Click the widget once to listen and again to transcribe.")
        else:
            self._emit("error", "Microphone not ready")

    def disarm(self):
        self.voice_processor.stop_listening()

    def get_status(self):
        return {
            "activate_source": self.activate_source,
            "hotword_available": False,
            "manual_available": True,
        }

    def trigger_once(self, source: str = "manual"):
        self._emit("recording", f"{source.title()} trigger activated")
        threading.Thread(
            target=self.voice_processor.capture_command_once,
            kwargs={"source": source},
            daemon=True,
        ).start()

    def toggle_manual_capture(self):
        if self.voice_processor.manual_recording:
            ok, command = self.voice_processor.stop_manual_recording()
            return {"recording": False, "command": command, "ok": ok}

        ok, message = self.voice_processor.start_manual_recording()
        return {"recording": ok, "command": "", "ok": ok, "message": message}

    def _emit(self, state: str, message: str):
        if self.on_status_callback:
            self.on_status_callback(state, message)
