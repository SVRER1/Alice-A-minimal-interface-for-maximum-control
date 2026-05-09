"""
Local speech-to-text adapters for Alice.
"""

from __future__ import annotations

import logging
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from config import STT_BACKEND_PREFERENCE, STT_COMPUTE_TYPE, STT_LANGUAGE, STT_MODEL_SIZE

logger = logging.getLogger(__name__)
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("huggingface_hub").setLevel(logging.WARNING)

try:
    from faster_whisper import WhisperModel

    FASTER_WHISPER_AVAILABLE = True
except ImportError:
    WhisperModel = None
    FASTER_WHISPER_AVAILABLE = False

try:
    import whisper as openai_whisper

    OPENAI_WHISPER_AVAILABLE = True
except ImportError:
    openai_whisper = None
    OPENAI_WHISPER_AVAILABLE = False


@dataclass
class STTStatus:
    available: bool
    backend: str
    message: str


class LocalTranscriber:
    def __init__(self):
        self.backend = "none"
        self.model = None
        self.status = self._initialize()

    def _initialize(self) -> STTStatus:
        preference = STT_BACKEND_PREFERENCE
        if preference in {"faster_whisper", "auto"} and FASTER_WHISPER_AVAILABLE:
            try:
                self.model = WhisperModel(STT_MODEL_SIZE, device="cpu", compute_type=STT_COMPUTE_TYPE)
                self.backend = "faster_whisper"
                return STTStatus(True, self.backend, f"Local STT ready via faster-whisper ({STT_MODEL_SIZE}).")
            except Exception as exc:
                logger.error("Failed to initialize faster-whisper: %s", exc)

        if preference in {"openai_whisper", "auto", "faster_whisper"} and OPENAI_WHISPER_AVAILABLE:
            try:
                self.model = openai_whisper.load_model(STT_MODEL_SIZE)
                self.backend = "openai_whisper"
                return STTStatus(True, self.backend, f"Local STT ready via whisper ({STT_MODEL_SIZE}).")
            except Exception as exc:
                logger.error("Failed to initialize whisper: %s", exc)

        return STTStatus(False, "none", "No local STT backend available. Install faster-whisper or whisper.")

    @property
    def available(self) -> bool:
        return self.status.available

    def transcribe_wav_bytes(self, wav_bytes: bytes) -> str:
        if not self.available or not wav_bytes:
            return ""

        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
            tmp.write(wav_bytes)
            temp_path = Path(tmp.name)

        try:
            if self.backend == "faster_whisper":
                segments, _info = self.model.transcribe(
                    str(temp_path),
                    beam_size=5,
                    vad_filter=True,
                    language=STT_LANGUAGE or None,
                    condition_on_previous_text=False,
                )
                return " ".join(segment.text.strip() for segment in segments).strip()
            if self.backend == "openai_whisper":
                result = self.model.transcribe(str(temp_path), fp16=False, language=STT_LANGUAGE or None)
                return str(result.get("text", "")).strip()
            return ""
        finally:
            try:
                os.unlink(temp_path)
            except OSError:
                pass
