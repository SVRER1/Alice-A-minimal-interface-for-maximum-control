"""
Voice processing module for Alice Agent.
Handles hotword detection and speech-to-text.
"""

import sys
import time
import logging
import threading
import queue
import io
import wave
from contextlib import contextmanager
from typing import Optional, Callable
from pathlib import Path

# Add parent to path for config imports
sys.path.insert(0, str(Path(__file__).parent.parent))

logger = logging.getLogger(__name__)

try:
    import pyaudio
    PYAUDIO_AVAILABLE = True
except ImportError:
    PYAUDIO_AVAILABLE = False
    logger.warning("PyAudio not available. Voice input disabled.")

try:
    import speech_recognition as sr
    SPEECH_RECOGNITION_AVAILABLE = True
except ImportError:
    SPEECH_RECOGNITION_AVAILABLE = False
    logger.warning("SpeechRecognition not available.")

try:
    import pvporcupine
    PORCUPINE_AVAILABLE = True
except ImportError:
    PORCUPINE_AVAILABLE = False
    logger.warning("Porcupine not available for hotword detection.")

try:
    from config import HOTWORD_START, HOTWORD_ALIASES, HOTWORD_END, SAMPLE_RATE, CHUNK_SIZE, CHANNELS, PICOVOICE_ACCESS_KEY
    CONFIG_AVAILABLE = True
except ImportError:
    logger.warning("Config not available - using defaults")
    HOTWORD_START = "alice"
    HOTWORD_ALIASES = ("alice",)
    HOTWORD_END = "execute"
    SAMPLE_RATE = 16000
    CHUNK_SIZE = 1024
    CHANNELS = 1
    PICOVOICE_ACCESS_KEY = ""
    CONFIG_AVAILABLE = False

from stt_local import LocalTranscriber


class VoiceProcessor:
    def __init__(
        self,
        on_command_callback: Optional[Callable] = None,
        on_status_callback: Optional[Callable[[str, str], None]] = None,
    ):
        """Initialize voice processor
        
        Args:
            on_command_callback: Function to call when command is detected
        """
        self.on_command_callback = on_command_callback
        self.on_status_callback = on_status_callback
        # Set to False to disable voice listening by default (avoids blocking)
        self.running = False
        self.listening_for_start = True
        self.recording = False
        self.audio_buffer = []
        self.command_queue = queue.Queue()
        self.audio_lock = threading.RLock()
        self.manual_recording = False
        self.manual_recording_thread = None
        self.manual_stop_event = threading.Event()
        self.manual_audio_chunks = []
        self.manual_audio_sample_rate = SAMPLE_RATE
        self.manual_audio_sample_width = 2
        self.transcriber = LocalTranscriber()
        
        self.audio = None
        self.recognizer = None
        self.microphone = None
        self.porcupine = None
        self.hotword_engine_ready = False
        
        self._initialize_audio()
        logger.info("Voice processor initialized")
        if self.transcriber.available:
            self._emit_status("ready", self.transcriber.status.message)
        else:
            self._emit_status("degraded", self.transcriber.status.message)
        self._emit_status("idle", f"Ready for '{HOTWORD_START}'")

    @contextmanager
    def _microphone_source(self):
        if not self.microphone:
            raise RuntimeError("Microphone not ready")
        with self.audio_lock:
            with self.microphone as source:
                yield source

    def _emit_status(self, state: str, message: str):
        logger.info("Voice status [%s]: %s", state, message)
        if self.on_status_callback:
            try:
                self.on_status_callback(state, message)
            except Exception as exc:
                logger.error(f"Error delivering voice status callback: {exc}")
    
    def _initialize_audio(self):
        """Initialize audio components"""
        if not PYAUDIO_AVAILABLE:
            logger.warning("PyAudio not available, voice features disabled")
            self._emit_status("disabled", "PyAudio not installed")
            return
        
        try:
            self.audio = pyaudio.PyAudio()
            self.recognizer = sr.Recognizer()
            self.microphone = sr.Microphone()
            logger.info("Audio system initialized")
            self._emit_status("ready", "Microphone initialized")
        except Exception as e:
            logger.error(f"Error initializing audio: {e}")
            self.microphone = None
            self._emit_status("error", f"Microphone unavailable: {e}")
    
    def initialize_hotword(self, access_key: str = None):
        """Initialize Porcupine hotword detection
        
        Args:
            access_key: Picovoice access key (optional)
        """
        if not PORCUPINE_AVAILABLE:
            logger.warning("Porcupine not available, using fallback detection")
            self._emit_status("fallback", "Using speech-recognition fallback")
            self.hotword_engine_ready = False
            return
        
        try:
            resolved_access_key = (access_key or PICOVOICE_ACCESS_KEY or "").strip()
            if not resolved_access_key:
                logger.info("Porcupine installed but no Picovoice access key configured; using fallback detection")
                self._emit_status("fallback", "Porcupine needs a Picovoice access key; using speech fallback")
                self.hotword_engine_ready = False
                return

            keywords = [HOTWORD_START]
            self.porcupine = pvporcupine.create(access_key=resolved_access_key, keywords=keywords)
            self.hotword_engine_ready = True
            logger.info(f"Hotword '{HOTWORD_START}' detector initialized")
            self._emit_status("ready", f"Hotword detector ready for '{HOTWORD_START}'")
        except Exception as e:
            logger.error(f"Error initializing hotword detector: {e}")
            self.hotword_engine_ready = False
            self._emit_status("fallback", f"Hotword detector unavailable; using speech fallback")
    
    def start_listening(self):
        """Start continuous listening for hotwords"""
        if self.running:
            return

        if not self.microphone or not self.recognizer:
            self._emit_status("error", "Microphone not ready")
            return
        
        self.running = True
        self.listening_thread = threading.Thread(target=self._listen_loop, daemon=True)
        self.listening_thread.start()
        logger.info("Voice listening started")
        aliases = ", ".join(HOTWORD_ALIASES)
        self._emit_status("listening", f"Listening for {aliases}")
    
    def stop_listening(self):
        """Stop voice listening"""
        self.running = False
        if hasattr(self, 'listening_thread'):
            self.listening_thread.join(timeout=5)
        logger.info("Voice listening stopped")
        self._emit_status("stopped", "Voice listening stopped")
    
    def _listen_loop(self):
        """Main listening loop - passive hotword detection"""
        if not PYAUDIO_AVAILABLE or not self.microphone:
            self._emit_status("disabled", "Voice input unavailable")
            return
        
        try:
            with self._microphone_source() as source:
                self.recognizer.adjust_for_ambient_noise(source, duration=0.5)
            
            logger.info("Starting passive hotword detection loop...")
            logger.info(f"Waiting for '{HOTWORD_START}' trigger word...")
            self._emit_status("listening", f"Waiting for '{HOTWORD_START}'")
            
            while self.running:
                try:
                    # Passive listen - short timeout to keep responsive
                    with self._microphone_source() as source:
                        audio = self.recognizer.listen(source, timeout=1, phrase_time_limit=3)
                    
                    # Try to detect hotword
                    text = self.recognizer.recognize_google(audio, show_all=True)
                    
                    if text:
                        text = text.get('alternative', [{}])[0].get('transcript', '').lower()
                        logger.debug(f" Heard: '{text}'")
                        
                        # Check for trigger word
                        matched_hotword = next(
                            (hotword for hotword in HOTWORD_ALIASES if hotword in text),
                            None,
                        )
                        if matched_hotword:
                            logger.info(f"'{matched_hotword}' detected! Now listening for command...")
                            self._emit_status("hotword", f"Detected '{matched_hotword}'")
                            # Now actively listen for the full command
                            self._listen_for_command()
                
                except sr.WaitTimeoutError:
                    # Normal - no speech in timeout period, continue listening
                    continue
                except sr.UnknownValueError:
                    # No speech detected
                    continue
                except Exception as e:
                    logger.error(f"Error in listen loop: {e}")
                    self._emit_status("error", f"Listen loop error: {e}")
                    time.sleep(1)
        
        except Exception as e:
            logger.error(f"Fatal error in listen loop: {e}")
            self._emit_status("error", f"Fatal listen error: {e}")
    
    def _listen_for_command(self):
        """Actively listen for command after hotword triggered"""
        if not self.microphone:
            return
            
        logger.info("Listening for command... (say 'execute' when done)")
        self._emit_status("recording", "Hotword heard. Speak your command, then say 'execute'")
        
        command_buffer = []
        start_time = time.time()
        max_duration = 30  # Max 30 seconds for command
        
        while self.running and (time.time() - start_time) < max_duration:
            try:
                with self._microphone_source() as source:
                    audio = self.recognizer.listen(source, timeout=5, phrase_time_limit=10)
                
                text = self.recognizer.recognize_google(audio, show_all=True)
                
                if text:
                    text = text.get('alternative', [{}])[0].get('transcript', '').lower()
                    
                    if HOTWORD_END in text:
                        # Execute command
                        command = ' '.join(command_buffer)
                        logger.info(f"Command received: {command}")
                        self._emit_status("processing", f"Command captured: {command or '[empty]'}")
                        self.command_queue.put(command)
                        if self.on_command_callback:
                            self.on_command_callback(command)
                        return
                    else:
                        command_buffer.append(text)
                        logger.debug(f"Command part: {text}")
                        self._emit_status("recording", f"Heard: {text}")
            
            except sr.WaitTimeoutError:
                continue
            except sr.UnknownValueError:
                continue
            except Exception as e:
                logger.error(f"Error listening for command: {e}")
                self._emit_status("error", f"Command listen error: {e}")
                continue
        
        logger.info("Command timeout - returning to passive listening")
        self._emit_status("listening", "Command timed out. Waiting for hotword again")

    def capture_command_once(self, source: str = "manual"):
        """Capture a single command session after a non-hotword trigger."""
        if not self.microphone:
            self._emit_status("error", "Microphone not ready")
            return
        self._emit_status("recording", f"{source.title()} trigger armed. Speak your command and end with 'execute'")
        self._listen_for_command()

    def start_manual_recording(self):
        """Start a click-to-listen recording session."""
        if not self.microphone or not self.recognizer:
            self._emit_status("error", "Microphone not ready")
            return False, "Microphone not ready"
        if self.manual_recording:
            return True, "Already listening"

        self.manual_recording = True
        self.manual_audio_chunks = []
        self.manual_stop_event.clear()
        self.manual_recording_thread = threading.Thread(target=self._manual_record_loop, daemon=True)
        self.manual_recording_thread.start()
        self._emit_status("listening", "Manual listen active. Click again when you're done speaking.")
        return True, "Listening"

    def stop_manual_recording(self):
        """Stop a click-to-listen recording session and dispatch the command."""
        if not self.manual_recording:
            return False, ""

        self.manual_stop_event.set()
        if self.manual_recording_thread:
            self.manual_recording_thread.join(timeout=6)
        self.manual_recording = False
        self._emit_status("transcribing", "Transcribing locally...")
        command = self._transcribe_manual_audio()
        if command:
            self._emit_status("processing", f"Manual command captured: {command}")
            self.command_queue.put(command)
            if self.on_command_callback:
                self.on_command_callback(command)
        else:
            if self.manual_audio_chunks and not self.transcriber.available:
                self._emit_status("degraded", self.transcriber.status.message)
            else:
                self._emit_status("idle", "No speech captured")
        self.manual_audio_chunks = []
        return True, command

    def _manual_record_loop(self):
        try:
            with self._microphone_source() as source:
                self.recognizer.adjust_for_ambient_noise(source, duration=0.3)
                while not self.manual_stop_event.is_set():
                    try:
                        audio = self.recognizer.listen(source, timeout=1, phrase_time_limit=4)
                        self.manual_audio_sample_rate = getattr(audio, "sample_rate", SAMPLE_RATE)
                        self.manual_audio_sample_width = getattr(audio, "sample_width", 2)
                        raw = audio.get_raw_data()
                        if raw:
                            self.manual_audio_chunks.append(raw)
                            self._emit_status("recording", "Recording...")
                    except sr.WaitTimeoutError:
                        continue
                    except sr.UnknownValueError:
                        continue
                    except Exception as exc:
                        logger.error(f"Manual recording error: {exc}")
                        self._emit_status("error", f"Manual recording error: {exc}")
                        break
        finally:
            self.manual_recording = False
    
    def get_command(self, timeout: float = 1.0) -> Optional[str]:
        """Get a command from the queue
        
        Args:
            timeout: Timeout in seconds
            
        Returns:
            Command string or None
        """
        try:
            return self.command_queue.get(timeout=timeout)
        except queue.Empty:
            return None
    
    def listen_for_speech(self, duration: float = 5.0) -> str:
        """Listen for speech and convert to text
        
        Args:
            duration: Maximum listening duration in seconds
            
        Returns:
            Transcribed text
        """
        if not PYAUDIO_AVAILABLE:
            self._emit_status("disabled", "PyAudio not installed")
            return ""
        
        try:
            with self._microphone_source() as source:
                self.recognizer.adjust_for_ambient_noise(source, duration=0.5)
                audio = self.recognizer.listen(source, phrase_time_limit=duration)

            wav_bytes = audio.get_wav_data()
            text = self.transcriber.transcribe_wav_bytes(wav_bytes)
            logger.info(f"Transcribed: {text}")
            if text:
                self._emit_status("processing", f"Mic test heard: {text}")
            else:
                self._emit_status("listening", "Mic test heard speech but could not transcribe it locally")
            return text
        except Exception as e:
            logger.error(f"Error in listen_for_speech: {e}")
            self._emit_status("error", f"Mic test failed: {e}")
            return ""
    
    def process_voice_command(self, audio_data: bytes) -> str:
        """Process audio data to text
        
        Args:
            audio_data: Raw audio bytes
            
        Returns:
            Transcribed text
        """
        # This would integrate with Whisper.cpp in full implementation
        return self.listen_for_speech()
    
    def cleanup(self):
        """Cleanup audio resources"""
        self.stop_listening()
        if self.audio:
            self.audio.terminate()
        logger.info("Voice processor cleanup complete")

    def _transcribe_manual_audio(self) -> str:
        if not self.manual_audio_chunks:
            return ""
        wav_bytes = self._build_wav_bytes(
            b"".join(self.manual_audio_chunks),
            self.manual_audio_sample_rate,
            self.manual_audio_sample_width,
        )
        text = self.transcriber.transcribe_wav_bytes(wav_bytes).strip()
        return text

    @staticmethod
    def _build_wav_bytes(raw_bytes: bytes, sample_rate: int, sample_width: int) -> bytes:
        if not raw_bytes:
            return b""
        wav_buffer = io.BytesIO()
        with wave.open(wav_buffer, "wb") as wav_file:
            wav_file.setnchannels(CHANNELS)
            wav_file.setsampwidth(sample_width)
            wav_file.setframerate(sample_rate)
            wav_file.writeframes(raw_bytes)
        return wav_buffer.getvalue()


def create_voice_processor(
    on_command_callback: Optional[Callable] = None,
    on_status_callback: Optional[Callable[[str, str], None]] = None,
) -> VoiceProcessor:
    """Factory function to create voice processor
    
    Args:
        on_command_callback: Callback for commands
        
    Returns:
        VoiceProcessor instance
    """
    return VoiceProcessor(
        on_command_callback=on_command_callback,
        on_status_callback=on_status_callback,
    )


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)

    def on_command(cmd):
        print(f"Command received: {cmd}")

    vp = create_voice_processor(on_command_callback=on_command)
    vp.start_listening()

    print(f"Listening for '{HOTWORD_START} ... {HOTWORD_END}'")
    print("Press Ctrl+C to stop")

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\nStopping...")
        vp.cleanup()
