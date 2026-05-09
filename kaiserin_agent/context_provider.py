"""
Lightweight screen and active-window context provider.
"""

from __future__ import annotations

import logging
import threading
import time
import shutil
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Callable, Optional

import cv2
import numpy as np
import pyautogui
import psutil

from config import (
    OCR_CACHE_MAX_AGE_SECONDS,
    OCR_ON_DEMAND_ONLY,
    OCR_SCALE_FACTOR,
    OCR_WINDOW_MARGIN_PIXELS,
    SCREEN_CAPTURE_INTERVAL,
    SCREEN_CHANGE_THRESHOLD,
    TESSERACT_CMD,
)
from runtime import CapabilityFlags, ContextSnapshot
from ui_hitboxes import group_ocr_regions_into_hitboxes

try:
    import pytesseract
    from pytesseract import Output as TesseractOutput
    OCR_IMPORT_AVAILABLE = True
except ImportError:  # pragma: no cover
    pytesseract = None
    TesseractOutput = None
    OCR_IMPORT_AVAILABLE = False

def _find_tesseract_binary():
    candidates = [
        TESSERACT_CMD,
        shutil.which("tesseract"),
        r"C:\Program Files\Tesseract-OCR\tesseract.exe",
        r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
    ]
    for candidate in candidates:
        if candidate and Path(candidate).exists():
            return candidate
    return ""


TESSERACT_BINARY = _find_tesseract_binary()
OCR_READY = OCR_IMPORT_AVAILABLE and bool(TESSERACT_BINARY)
OCR_BACKEND = "tesseract" if OCR_READY else "none"
if OCR_IMPORT_AVAILABLE and TESSERACT_BINARY and pytesseract is not None:
    pytesseract.pytesseract.tesseract_cmd = TESSERACT_BINARY

try:
    import win32gui
    import win32process

    WIN32_AVAILABLE = True
except ImportError:
    WIN32_AVAILABLE = False

logger = logging.getLogger(__name__)


class ScreenContextProvider:
    def __init__(self, capabilities: CapabilityFlags, on_status: Optional[Callable[[str, str], None]] = None):
        self.capabilities = capabilities
        self.on_status = on_status
        self.running = False
        self.thread: Optional[threading.Thread] = None
        self.lock = threading.RLock()
        self.previous_gray = None
        self.last_emitted = ""
        self.snapshot = ContextSnapshot(capability_flags=self._capability_dict(), last_updated=time.time())
        self.ocr_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="alice-ocr")
        self.ocr_future: Optional[Future] = None
        self.ocr_frame = None
        self.ocr_origin = (0, 0)
        self.ocr_updated_at = 0.0

    def start(self):
        if self.running:
            return
        self.running = True
        self.thread = threading.Thread(target=self._monitor_loop, daemon=True)
        self.thread.start()
        self._emit("ready", "Context monitor running")

    def stop(self):
        self.running = False
        if self.thread:
            self.thread.join(timeout=5)
        self.ocr_executor.shutdown(wait=False, cancel_futures=True)
        self._emit("idle", "Context monitor stopped")

    def get_current_context(self, force_ocr: bool = False) -> ContextSnapshot:
        if force_ocr:
            needs_refresh = True
            with self.lock:
                needs_refresh = (time.time() - self.ocr_updated_at) > OCR_CACHE_MAX_AGE_SECONDS or not self.snapshot.ocr_text
            if needs_refresh:
                self._refresh_snapshot(include_ocr=True)
            else:
                self._consume_ocr_future()
        with self.lock:
            return ContextSnapshot(
                active_app=self.snapshot.active_app,
                window_title=self.snapshot.window_title,
                ocr_text=self.snapshot.ocr_text,
                ocr_regions=list(self.snapshot.ocr_regions),
                ui_hitboxes=list(self.snapshot.ui_hitboxes),
                summary=self.snapshot.summary,
                last_updated=self.snapshot.last_updated,
                capability_flags=dict(self.snapshot.capability_flags),
                last_change_score=self.snapshot.last_change_score,
            )

    def _monitor_loop(self):
        while self.running:
            try:
                self._consume_ocr_future()
                self._refresh_snapshot(include_ocr=False)
            except Exception as exc:
                logger.error("Context monitor error: %s", exc)
                self._emit("error", f"Context monitor error: {exc}")
            time.sleep(SCREEN_CAPTURE_INTERVAL)

    def _refresh_snapshot(self, include_ocr: bool):
        active_app, window_title, gray, origin = self._capture_frame()
        small = cv2.resize(gray, (320, 180))

        change_score = 0.0
        if self.previous_gray is not None:
            change_score = float(np.mean(np.abs(self.previous_gray.astype(float) - small.astype(float))))
        self.previous_gray = small

        with self.lock:
            self.ocr_frame = gray
            self.ocr_origin = origin

        ocr_text = self.snapshot.ocr_text
        ocr_regions = self.snapshot.ocr_regions
        ui_hitboxes = self.snapshot.ui_hitboxes
        if include_ocr or (not OCR_ON_DEMAND_ONLY and change_score >= SCREEN_CHANGE_THRESHOLD):
            if include_ocr:
                ocr_text, ocr_regions = self._extract_ocr(gray, origin)
                ui_hitboxes = group_ocr_regions_into_hitboxes(ocr_regions)
                self.ocr_updated_at = time.time()
            else:
                self._schedule_ocr(gray, origin)

        summary_bits = [bit for bit in [active_app, window_title, (ocr_text[:160] if ocr_text else "")] if bit]
        summary = " | ".join(summary_bits) if summary_bits else "Watching for context changes."

        with self.lock:
            self.snapshot = ContextSnapshot(
                active_app=active_app,
                window_title=window_title,
                ocr_text=ocr_text,
                ocr_regions=ocr_regions,
                ui_hitboxes=ui_hitboxes,
                summary=summary,
                last_updated=time.time(),
                capability_flags=self._capability_dict(),
                last_change_score=change_score,
            )
        self._emit("ready", f"Context on: {active_app or 'desktop'}")

    def _extract_ocr(self, gray_frame, origin: tuple[int, int]) -> tuple[str, list[dict]]:
        if not self.capabilities.ocr_available or pytesseract is None or TesseractOutput is None:
            return "", []
        try:
            enlarged = cv2.resize(gray_frame, None, fx=OCR_SCALE_FACTOR, fy=OCR_SCALE_FACTOR, interpolation=cv2.INTER_CUBIC)
            _, thresh = cv2.threshold(enlarged, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
            _, thresh_inv = cv2.threshold(enlarged, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
            adaptive = cv2.adaptiveThreshold(enlarged, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 31, 11)
            candidates = []
            for image, config in (
                (thresh, "--psm 6"),
                (adaptive, "--psm 6"),
                (enlarged, "--psm 11"),
                (thresh_inv, "--psm 11"),
            ):
                data = pytesseract.image_to_data(image, output_type=TesseractOutput.DICT, config=config)
                regions = self._build_regions(data, origin, OCR_SCALE_FACTOR)
                text = self._compose_text_from_regions(regions)
                if not text:
                    text = pytesseract.image_to_string(image, config=config).strip()
                candidates.append((text, regions))
            text, regions = max(candidates, key=lambda item: len(item[0] or "") + (len(item[1]) * 4))
            return text, regions
        except Exception as exc:
            logger.error("OCR extraction failed: %s", exc)
            return "", []

    @staticmethod
    def _build_regions(data: dict, origin: tuple[int, int], scale_factor: float) -> list[dict]:
        regions = []
        texts = data.get("text", [])
        origin_x, origin_y = origin
        for index, raw_text in enumerate(texts):
            text = (raw_text or "").strip()
            if not text:
                continue
            try:
                confidence = float(data.get("conf", [0])[index])
            except Exception:
                confidence = 0.0
            if confidence < 20:
                continue
            try:
                left = int(int(data.get("left", [0])[index]) / scale_factor)
                top = int(int(data.get("top", [0])[index]) / scale_factor)
                width = int(int(data.get("width", [0])[index]) / scale_factor)
                height = int(int(data.get("height", [0])[index]) / scale_factor)
            except Exception:
                continue
            regions.append(
                {
                    "text": text,
                    "confidence": confidence,
                    "left": origin_x + left,
                    "top": origin_y + top,
                    "width": width,
                    "height": height,
                    "center_x": origin_x + left + width // 2,
                    "center_y": origin_y + top + height // 2,
                }
            )
        return regions

    @staticmethod
    def _compose_text_from_regions(regions: list[dict]) -> str:
        if not regions:
            return ""
        sorted_regions = sorted(regions, key=lambda region: (region.get("top", 0), region.get("left", 0)))
        average_height = max(12, int(sum(max(1, region.get("height", 0)) for region in sorted_regions) / max(1, len(sorted_regions))))
        line_threshold = max(12, int(average_height * 0.7))
        lines: list[list[dict]] = []
        for region in sorted_regions:
            center_y = int(region.get("center_y", region.get("top", 0)))
            if not lines:
                lines.append([region])
                continue
            last_line = lines[-1]
            baseline = int(sum(int(item.get("center_y", item.get("top", 0))) for item in last_line) / len(last_line))
            if abs(center_y - baseline) <= line_threshold:
                last_line.append(region)
            else:
                lines.append([region])

        rendered_lines = []
        for line in lines:
            parts = []
            previous_right = None
            for region in sorted(line, key=lambda item: item.get("left", 0)):
                text = str(region.get("text", "")).strip()
                if not text:
                    continue
                current_left = int(region.get("left", 0))
                if previous_right is not None and current_left - previous_right > average_height:
                    parts.append(" ")
                parts.append(text)
                previous_right = current_left + int(region.get("width", 0))
            rendered = "".join(parts).strip()
            if rendered:
                rendered_lines.append(rendered)
        return "\n".join(rendered_lines)

    def _capture_frame(self) -> tuple[str, str, np.ndarray, tuple[int, int]]:
        screenshot = pyautogui.screenshot()
        rgb = np.array(screenshot)
        gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
        active_app, window_title, rect = self._get_foreground_window()
        if rect:
            left, top, right, bottom = rect
            left = max(0, left - OCR_WINDOW_MARGIN_PIXELS)
            top = max(0, top - OCR_WINDOW_MARGIN_PIXELS)
            right = min(gray.shape[1], right + OCR_WINDOW_MARGIN_PIXELS)
            bottom = min(gray.shape[0], bottom + OCR_WINDOW_MARGIN_PIXELS)
            if right - left > 40 and bottom - top > 40:
                cropped = gray[top:bottom, left:right]
                return active_app, window_title, cropped, (left, top)
        return active_app, window_title, gray, (0, 0)

    def _schedule_ocr(self, gray_frame, origin: tuple[int, int]):
        if self.ocr_future and not self.ocr_future.done():
            return
        self.ocr_future = self.ocr_executor.submit(self._extract_ocr, gray_frame.copy(), origin)

    def _consume_ocr_future(self):
        if not self.ocr_future or not self.ocr_future.done():
            return
        try:
            ocr_text, ocr_regions = self.ocr_future.result()
        except Exception as exc:
            logger.error("Background OCR worker error: %s", exc)
            self.ocr_future = None
            return
        with self.lock:
            if ocr_text:
                self.snapshot.ocr_text = ocr_text
                self.snapshot.ocr_regions = ocr_regions
                self.snapshot.ui_hitboxes = group_ocr_regions_into_hitboxes(ocr_regions)
                self.snapshot.summary = " | ".join(
                    bit
                    for bit in [self.snapshot.active_app, self.snapshot.window_title, ocr_text[:160]]
                    if bit
                )
                self.snapshot.last_updated = time.time()
            self.ocr_updated_at = time.time()
        self.ocr_future = None

    def _get_foreground_window(self):
        if not WIN32_AVAILABLE:
            return "", "", None
        try:
            hwnd = win32gui.GetForegroundWindow()
            title = win32gui.GetWindowText(hwnd)
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            process = psutil.Process(pid).name()
            rect = win32gui.GetWindowRect(hwnd)
            return process, title, rect
        except Exception:
            return "", "", None

    def _capability_dict(self):
        return {
            "ocr_available": self.capabilities.ocr_available,
            "ocr_backend": getattr(self.capabilities, "ocr_backend", OCR_BACKEND),
            "trigger_mode": "manual",
            "model_backend": self.capabilities.model_backend,
        }

    def _emit(self, state: str, message: str):
        if self.on_status and message != self.last_emitted:
            self.last_emitted = message
            try:
                self.on_status(state, message)
            except Exception:
                pass
