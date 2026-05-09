"""
Configuration settings for the Alice agent.
"""

import os
from pathlib import Path

# Base directories
BASE_DIR = Path(__file__).parent.absolute()
DATA_DIR = BASE_DIR / "data"
LOGS_DIR = BASE_DIR / "logs"
MODELS_DIR = BASE_DIR / "models"

DATA_DIR.mkdir(exist_ok=True)
LOGS_DIR.mkdir(exist_ok=True)
MODELS_DIR.mkdir(exist_ok=True)


def _clean_url(value: str, default: str) -> str:
    text = str(value or "").strip().rstrip("/")
    return text or default


def _normalize_lmstudio_base_url(url: str) -> str:
    base = _clean_url(url, "http://localhost:1234/v1")
    if base.endswith("/v1/chat/completions"):
        return base[: -len("/chat/completions")]
    if base.endswith("/chat/completions"):
        base = base[: -len("/chat/completions")]
    if not base.endswith("/v1"):
        base = base + "/v1"
    return base

# Ollama settings
OLLAMA_HOST = os.getenv("OLLAMA_HOST", "http://localhost:11434").rstrip("/")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "gemma4:e2b")
OLLAMA_VISION_MODEL = os.getenv("OLLAMA_VISION_MODEL", "llava:latest")  # For vision tasks
LM_STUDIO_BASE_URL = _normalize_lmstudio_base_url(
    os.getenv(
        "LMSTUDIO_BASE_URL",
        os.getenv("LM_STUDIO_HOST", "http://localhost:1234/v1"),
    )
)
LM_STUDIO_HOST = LM_STUDIO_BASE_URL
LM_STUDIO_API_KEY = os.getenv("LMSTUDIO_API_KEY", "lm-studio").strip() or "lm-studio"
LM_STUDIO_MODEL = os.getenv("LM_STUDIO_MODEL", OLLAMA_MODEL)
MODEL_BACKEND_PREFERENCE = os.getenv("MODEL_BACKEND_PREFERENCE", "lmstudio").strip().lower()

# Voice settings
HOTWORD_START = os.getenv("HOTWORD_START", "alice").strip().lower()
HOTWORD_ALIASES = tuple(
    alias.strip().lower()
    for alias in os.getenv("HOTWORD_ALIASES", "alice").split(",")
    if alias.strip()
)
HOTWORD_END = "execute"
SAMPLE_RATE = 16000
CHUNK_SIZE = 1024
AUDIO_FORMAT = 16  # paInt16
CHANNELS = 1
TRIGGER_PREFERENCE = os.getenv("TRIGGER_PREFERENCE", "auto").strip().lower()
PICOVOICE_ACCESS_KEY = os.getenv("PICOVOICE_ACCESS_KEY", "").strip()
STT_BACKEND_PREFERENCE = os.getenv("STT_BACKEND_PREFERENCE", "faster_whisper").strip().lower()
STT_MODEL_SIZE = os.getenv("STT_MODEL_SIZE", "base").strip()
STT_COMPUTE_TYPE = os.getenv("STT_COMPUTE_TYPE", "int8").strip()
STT_LANGUAGE = os.getenv("STT_LANGUAGE", "en").strip()

# Screen capture settings
SCREEN_CAPTURE_INTERVAL = 5  # seconds between captures when idle
SCREEN_CAPTURE_ON_DEMAND = True  # Capture on voice command
SCREENSHOT_QUALITY = 85  # JPEG quality for saved screenshots
SCREEN_CONTEXT_MAX_AGE_SECONDS = float(os.getenv("SCREEN_CONTEXT_MAX_AGE_SECONDS", "30"))
SCREEN_CHANGE_THRESHOLD = float(os.getenv("SCREEN_CHANGE_THRESHOLD", "6.0"))
OCR_ON_DEMAND_ONLY = os.getenv("OCR_ON_DEMAND_ONLY", "1").strip() not in {"0", "false", "False"}
OCR_CACHE_MAX_AGE_SECONDS = float(os.getenv("OCR_CACHE_MAX_AGE_SECONDS", "8"))
OCR_SCALE_FACTOR = float(os.getenv("OCR_SCALE_FACTOR", "2.0"))
OCR_WINDOW_MARGIN_PIXELS = int(os.getenv("OCR_WINDOW_MARGIN_PIXELS", "14"))
TESSERACT_CMD = os.getenv("TESSERACT_CMD", "").strip()
FILE_SEARCH_ROOTS = tuple(
    path.strip()
    for path in os.getenv("FILE_SEARCH_ROOTS", "").split(";")
    if path.strip()
)

# File system settings
ALLOWED_FILE_EXTENSIONS = {'.txt', '.md', '.py', '.js', '.html', '.css', '.json', '.csv', '.pdf', '.docx'}
MAX_FILE_SIZE_MB = 10

# Background task settings
BACKGROUND_TASK_INTERVAL = 60  # seconds between background checks
PROACTIVE_ASSISTANCE_ENABLED = True
RESEARCH_WORKFLOWS_ENABLED = os.getenv("RESEARCH_WORKFLOWS_ENABLED", "0").strip() in {"1", "true", "True"}
BACKGROUND_BUDGET_IDLE_MS = int(os.getenv("BACKGROUND_BUDGET_IDLE_MS", "120"))
BACKGROUND_BUDGET_ACTIVE_MS = int(os.getenv("BACKGROUND_BUDGET_ACTIVE_MS", "40"))
TASK_STEP_BUFFER_SECONDS = float(os.getenv("TASK_STEP_BUFFER_SECONDS", "0.55"))
TASK_STEP_MAX_ATTEMPTS = int(os.getenv("TASK_STEP_MAX_ATTEMPTS", "3"))
TASK_STEP_RETRY_SECONDS = float(os.getenv("TASK_STEP_RETRY_SECONDS", "1.15"))
APP_OPEN_BUFFER_SECONDS = float(os.getenv("APP_OPEN_BUFFER_SECONDS", "1.35"))
SPOTIFY_LAUNCH_BUFFER_SECONDS = float(os.getenv("SPOTIFY_LAUNCH_BUFFER_SECONDS", "2.4"))
SPOTIFY_SEARCH_BUFFER_SECONDS = float(os.getenv("SPOTIFY_SEARCH_BUFFER_SECONDS", "0.25"))
SPOTIFY_PLAY_BUFFER_SECONDS = float(os.getenv("SPOTIFY_PLAY_BUFFER_SECONDS", "0.7"))
SPOTIFY_RESULT_BUFFER_SECONDS = float(os.getenv("SPOTIFY_RESULT_BUFFER_SECONDS", "1.0"))
SPOTIFY_RESULTS_TAB_STEPS = int(os.getenv("SPOTIFY_RESULTS_TAB_STEPS", "3"))

# Safety settings
REQUIRE_CONFIRMATION_FOR_FILE_WRITES = True
REQUIRE_CONFIRMATION_FOR_SYSTEM_COMMANDS = True
MAX_AUTO_EXECUTION_STEPS = 5  # Prevent runaway agent loops

# Widget settings
WIDGET_DOCK_ALPHA = float(os.getenv("WIDGET_DOCK_ALPHA", "0.38"))
WIDGET_DOCK_HOVER_ALPHA = float(os.getenv("WIDGET_DOCK_HOVER_ALPHA", "0.72"))
WIDGET_PANEL_ALPHA = float(os.getenv("WIDGET_PANEL_ALPHA", "0.93"))
WIDGET_DOCK_WIDTH = int(os.getenv("WIDGET_DOCK_WIDTH", "72"))
WIDGET_DOCK_HEIGHT = int(os.getenv("WIDGET_DOCK_HEIGHT", "34"))

# Logging
LOG_LEVEL = "INFO"
LOG_FORMAT = "%(asctime)s - %(name)s - %(levelname)s - %(message)s"
