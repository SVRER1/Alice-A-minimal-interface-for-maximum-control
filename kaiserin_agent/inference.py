"""
Inference backend selection and local generation adapters.
"""

from __future__ import annotations

import logging
from typing import Dict, Optional

import requests

from config import (
    LM_STUDIO_API_KEY,
    LM_STUDIO_BASE_URL,
    LM_STUDIO_MODEL,
    MODEL_BACKEND_PREFERENCE,
    OLLAMA_HOST,
    OLLAMA_MODEL,
)

logger = logging.getLogger(__name__)


class InferenceBackendAdapter:
    def __init__(self):
        self.backend_name = "none"
        self.model_name = ""
        self.available_backends: Dict[str, bool] = {"ollama": False, "lmstudio": False}
        self.preference = MODEL_BACKEND_PREFERENCE
        self.refresh_backend()

    def refresh_backend(self):
        self.available_backends["ollama"] = self._probe_ollama()
        self.available_backends["lmstudio"] = self._probe_lmstudio()
        preferred = self.preference
        if preferred == "ollama" and self.available_backends["ollama"]:
            self.backend_name = "ollama"
            self.model_name = OLLAMA_MODEL
        elif preferred == "lmstudio" and self.available_backends["lmstudio"]:
            self.backend_name = "lmstudio"
            self.model_name = LM_STUDIO_MODEL
        elif preferred == "lmstudio":
            self.backend_name = "none"
            self.model_name = ""
        elif preferred == "ollama":
            self.backend_name = "none"
            self.model_name = ""
        elif self.available_backends["lmstudio"]:
            self.backend_name = "lmstudio"
            self.model_name = LM_STUDIO_MODEL
        elif self.available_backends["ollama"]:
            self.backend_name = "ollama"
            self.model_name = OLLAMA_MODEL
        else:
            self.backend_name = "none"
            self.model_name = ""
        logger.info("Inference backend selected: %s (%s)", self.backend_name, self.model_name or "no-model")

    def get_status(self) -> Dict[str, object]:
        return {
            "backend": self.backend_name,
            "model": self.model_name,
            "available_backends": dict(self.available_backends),
        }

    def generate(self, prompt: str, context: Optional[Dict[str, object]] = None) -> str:
        if self.backend_name == "none":
            self.refresh_backend()
        if self.backend_name == "ollama":
            try:
                return self._generate_ollama(prompt, context or {})
            except requests.RequestException as exc:
                logger.error("Ollama request failed: %s", exc)
                self.refresh_backend()
                return "Ollama is not reachable right now."
        if self.backend_name == "lmstudio":
            try:
                return self._generate_lmstudio(prompt, context or {})
            except requests.RequestException as exc:
                logger.error("LM Studio request failed: %s", exc)
                self.refresh_backend()
                return "LM Studio is not reachable right now."
        if self.preference == "lmstudio":
            return "LM Studio is not reachable right now. Start the LM Studio local server and load the model."
        if self.preference == "ollama":
            return "Ollama is not reachable right now. Start Ollama and make sure the model is loaded."
        return "No local inference backend is currently reachable."

    def _probe_ollama(self) -> bool:
        try:
            response = requests.get(f"{OLLAMA_HOST}/api/tags", timeout=1.5)
            return response.ok
        except requests.RequestException:
            return False

    def _probe_lmstudio(self) -> bool:
        try:
            response = requests.get(f"{LM_STUDIO_BASE_URL}/models", headers=self._lmstudio_headers(), timeout=1.5)
            return response.ok
        except requests.RequestException:
            return False

    def _generate_ollama(self, prompt: str, context: Dict[str, object]) -> str:
        payload = {
            "model": OLLAMA_MODEL,
            "prompt": prompt,
            "stream": False,
            "options": {"temperature": 0.3},
        }
        response = requests.post(f"{OLLAMA_HOST}/api/generate", json=payload, timeout=90)
        response.raise_for_status()
        data = response.json()
        return str(data.get("response", "")).strip()

    def _generate_lmstudio(self, prompt: str, context: Dict[str, object]) -> str:
        payload = {
            "model": LM_STUDIO_MODEL,
            "messages": [
                {"role": "system", "content": "You are Alice, a concise local desktop sidecar assistant."},
                {"role": "user", "content": prompt},
            ],
            "temperature": 0.3,
        }
        response = requests.post(
            f"{LM_STUDIO_BASE_URL}/chat/completions",
            headers=self._lmstudio_headers(),
            json=payload,
            timeout=90,
        )
        response.raise_for_status()
        data = response.json()
        choices = data.get("choices") or []
        if not choices:
            return ""
        return str(choices[0].get("message", {}).get("content", "")).strip()

    @staticmethod
    def _lmstudio_headers() -> Dict[str, str]:
        return {
            "Authorization": f"Bearer {LM_STUDIO_API_KEY}",
            "Content-Type": "application/json",
        }
