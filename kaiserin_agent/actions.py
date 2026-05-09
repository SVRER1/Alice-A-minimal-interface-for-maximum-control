"""
Structured action routing for Alice.
"""

from __future__ import annotations

import os
import re
import subprocess
import time
import urllib.request
import webbrowser
from datetime import datetime
import difflib
from pathlib import Path
from typing import Iterable, Optional
from urllib.parse import quote_plus, urlparse

import pyautogui
import psutil

from config import (
    APP_OPEN_BUFFER_SECONDS,
    DATA_DIR,
    RESEARCH_WORKFLOWS_ENABLED,
    SPOTIFY_LAUNCH_BUFFER_SECONDS,
    SPOTIFY_PLAY_BUFFER_SECONDS,
    SPOTIFY_RESULT_BUFFER_SECONDS,
    SPOTIFY_RESULTS_TAB_STEPS,
    SPOTIFY_SEARCH_BUFFER_SECONDS,
)
from discovery import common_file_roots, curated_app_registry, normalize_name, resolve_app_candidates, search_files, search_windows
from hanabi_bridge import hanabi_read_file
from productivity import ProductivityManager
from research_workflow import ResearchTaskSpec, ResearchWorkflowManager
from runtime import ActionResult, CapabilityFlags, ContextSnapshot
from system_audio import VolumeController
from ui_hitboxes import contains_query_tokens as _line_contains_query_tokens
from ui_hitboxes import find_best_hitbox, group_ocr_regions_into_hitboxes as _group_ocr_regions_into_lines
from ui_hitboxes import query_tokens as _query_tokens
from ui_hitboxes import score_text_match as _score_ocr_line

try:
    import pyperclip
except ImportError:
    pyperclip = None

try:
    from context_provider import OCR_READY, ScreenContextProvider
except ImportError:  # pragma: no cover
    OCR_READY = False
    ScreenContextProvider = None

try:
    import win32con
    import win32gui
    import win32process

    WIN32_AVAILABLE = True
except ImportError:
    WIN32_AVAILABLE = False


class BaseActionProvider:
    name = "base"

    def try_execute(self, intent: str, normalized: str, context: ContextSnapshot) -> Optional[ActionResult]:
        raise NotImplementedError

    def handled(self, message: str, **kwargs) -> ActionResult:
        metadata = kwargs.pop("metadata", {})
        metadata.setdefault("provider", self.name)
        return ActionResult(True, message, metadata=metadata, **kwargs)


PRODUCTIVITY = ProductivityManager()
CAPTURES_DIR = DATA_DIR / "captures"
CAPTURES_DIR.mkdir(exist_ok=True)


def _clean_target_query(text: str) -> str:
    cleaned = text.strip().strip('"').lower()
    cleaned = re.sub(r"\b(?:the|my|a|an)\b", " ", cleaned)
    cleaned = re.sub(r"\b(?:window|app|application|program)\b", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def _canonicalize_command(intent: str) -> str:
    text = intent.strip()
    lowered = text.lower()

    replacements = [
        (r"\bmake\s+(.+?)\s+full\s*screen\b", r"maximize \1"),
        (r"\bfull\s*screen\s+(.+)\b", r"maximize \1"),
        (r"\bexpand\s+(.+)\b", r"maximize \1"),
        (r"\bmaximum\b", "maximize"),
        (r"\bmaximise\b", "maximize"),
        (r"\bmaximized\b", "maximize"),
        (r"\bminimise\b", "minimize"),
        (r"\bweb\s+browser\b", "browser"),
        (r"\binternet\s+browser\b", "browser"),
        (r"\bto\s*do\b", "todo"),
    ]
    for pattern, replacement in replacements:
        lowered = re.sub(pattern, replacement, lowered)

    words = lowered.split()
    if words:
        verb_candidates = {
            "maximize": ("maximize", "maximise", "maximum", "maximized", "expand"),
            "minimize": ("minimize", "minimise"),
            "restore": ("restore", "show", "reopen"),
            "hide": ("hide",),
            "open": ("open", "launch", "start", "run"),
            "focus": ("focus", "switch"),
        }
        first = words[0]
        exact_match = False
        for canonical, variants in verb_candidates.items():
            if first in variants:
                words[0] = canonical
                exact_match = True
                break
        if not exact_match:
            for canonical, variants in verb_candidates.items():
                if difflib.get_close_matches(first, variants, n=1, cutoff=0.8):
                    words[0] = canonical
                    break
        lowered = " ".join(words)

    lowered = re.sub(r"\s+", " ", lowered).strip()
    return lowered


def _match_ocr_regions(query: str, context: ContextSnapshot) -> list[dict]:
    target = query.lower().strip()
    if not target:
        return []
    hitboxes = list(context.ui_hitboxes or _group_ocr_regions_into_lines(context.ocr_regions))
    best_hitbox = find_best_hitbox(target, hitboxes, min_score=2.0)
    if best_hitbox:
        return [best_hitbox]
    direct = []
    partial = []
    for region in context.ocr_regions:
        text = str(region.get("text", "")).strip()
        lowered = text.lower()
        if not lowered:
            continue
        if lowered == target:
            direct.append(region)
        elif target in lowered:
            partial.append(region)
    if direct:
        return direct
    return partial


def _strip_wrapping_quotes(text: str) -> str:
    cleaned = text.strip()
    if len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in {"'", '"'}:
        return cleaned[1:-1].strip()
    return cleaned


def _parse_spotify_play_request(intent: str) -> dict:
    query = re.sub(r"(?i)^play\s+", "", intent).strip()
    query = re.sub(r"(?i)\s+on\s+spotify.*$", "", query).strip()
    query = re.sub(r"(?i)\s+in\s+spotify.*$", "", query).strip()
    lowered = query.lower()

    is_playlist = "playlist" in lowered
    artist = ""
    title = ""

    quoted = re.search(r"""['"]([^'"]+)['"]""", query)
    if quoted:
        title = quoted.group(1).strip()
        remainder = (query[: quoted.start()] + " " + query[quoted.end() :]).strip()
        by_match = re.search(r"(?i)\bby\s+(.+)$", remainder)
        if by_match:
            artist = _strip_wrapping_quotes(by_match.group(1))
    else:
        by_match = re.search(r"(?i)^(.+?)\s+\bby\b\s+(.+)$", query)
        if by_match:
            title = _strip_wrapping_quotes(by_match.group(1))
            artist = _strip_wrapping_quotes(by_match.group(2))
        else:
            title = _strip_wrapping_quotes(query)

    title = re.sub(r"(?i)\bplaylist\b", "", title).strip(" -,:;")
    artist = artist.strip(" -,:;")

    base_title = title or query
    if is_playlist:
        search_query = f"playlist:'{base_title}'"
        visible_query = base_title
    elif artist:
        search_query = f"track:'{base_title}' artist:'{artist}'"
        visible_query = base_title
    else:
        search_query = f"track:'{base_title}'"
        visible_query = base_title

    return {
        "title": base_title,
        "artist": artist,
        "is_playlist": is_playlist,
        "search_query": search_query.strip(),
        "visible_query": visible_query.strip(),
    }


def _visible_spotify_query(search_query: str) -> str:
    for pattern in (r"(?i)\btrack:\s*['\"]?([^'\"]+)['\"]?", r"(?i)\bplaylist:\s*['\"]?([^'\"]+)['\"]?"):
        match = re.search(pattern, search_query)
        if match:
            return match.group(1).strip()
    return search_query.replace("artist:", " ").replace("track:", " ").replace("playlist:", " ").replace("'", " ").replace('"', " ").strip()


class WindowsActionSupport:
    browser_names = ("chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "opera.exe")
    spotify_names = ("spotify.exe",)
    word_names = ("winword.exe",)
    app_registry = {}
    app_focus_names = {}
    ocr_probe = None

    @classmethod
    def initialize_registry(cls):
        if cls.app_registry:
            return
        cls.app_registry = curated_app_registry()
        cls.app_focus_names = {
            "spotify": cls.spotify_names,
            "browser": cls.browser_names,
            "opera": ("opera.exe",),
            "opera gx": ("opera.exe",),
            "chrome": ("chrome.exe",),
            "edge": ("msedge.exe",),
            "firefox": ("firefox.exe",),
            "word": cls.word_names,
            "notepad": ("notepad.exe",),
            "explorer": ("explorer.exe",),
            "file explorer": ("explorer.exe",),
            "files": ("explorer.exe",),
            "terminal": ("windowsterminal.exe", "powershell.exe"),
            "powershell": ("powershell.exe",),
            "paint": ("mspaint.exe",),
            "task manager": ("taskmgr.exe",),
        }

    @staticmethod
    def press_key(key: str, target_app: str, message: str, provider: str) -> ActionResult:
        pyautogui.press(key)
        return ActionResult(True, message, target_app=target_app, user_visible_effects=[message], metadata={"provider": provider})

    @staticmethod
    def hotkey(*keys: str):
        pyautogui.hotkey(*keys)

    @staticmethod
    def sleep(seconds: float):
        time.sleep(seconds)

    @classmethod
    def get_ocr_probe(cls):
        if not OCR_READY or ScreenContextProvider is None:
            return None
        if cls.ocr_probe is None:
            cls.ocr_probe = ScreenContextProvider(
                CapabilityFlags(
                    ocr_available=True,
                    ocr_backend="tesseract",
                    model_backend="lmstudio",
                    desktop_automation=True,
                )
            )
        return cls.ocr_probe

    @classmethod
    def capture_live_ocr_context(cls) -> Optional[ContextSnapshot]:
        probe = cls.get_ocr_probe()
        if probe is None:
            return None
        try:
            active_app, window_title, frame, origin = probe._capture_frame()
            text, regions = probe._extract_ocr(frame, origin)
            hitboxes = _group_ocr_regions_into_lines(regions)
            return ContextSnapshot(
                active_app=active_app,
                window_title=window_title,
                ocr_text=text,
                ocr_regions=regions,
                ui_hitboxes=hitboxes,
                summary=" | ".join(bit for bit in [active_app, window_title, text[:160]] if bit),
                last_updated=time.time(),
                capability_flags={"ocr_available": True, "ocr_backend": "tesseract", "model_backend": "lmstudio"},
            )
        except Exception:
            return None

    @classmethod
    def focus_named_window(cls, names: Iterable[str], logical_name: str, provider: str) -> ActionResult:
        lowered = tuple(name.lower() for name in names)
        if WIN32_AVAILABLE:
            hwnd = cls.find_window(lowered)
            if hwnd:
                cls.focus_hwnd(hwnd)
                return ActionResult(
                    True,
                    f"Focused {logical_name}.",
                    focus_changed=True,
                    target_app=logical_name,
                    metadata={"provider": provider},
                )
        pyautogui.hotkey("alt", "tab")
        return ActionResult(
            True,
            f"Attempted to focus {logical_name}.",
            focus_changed=True,
            target_app=logical_name,
            metadata={"provider": provider},
        )

    @classmethod
    def focus_hwnd(cls, hwnd) -> bool:
        if not WIN32_AVAILABLE or not hwnd:
            return False
        try:
            if win32gui.IsIconic(hwnd):
                win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
            else:
                win32gui.ShowWindow(hwnd, win32con.SW_SHOW)
            win32gui.SetForegroundWindow(hwnd)
            return True
        except Exception:
            return False

    @classmethod
    def present_hwnd(cls, hwnd, maximize: bool = True, foreground: bool = True) -> bool:
        if not WIN32_AVAILABLE or not hwnd:
            return False
        try:
            if maximize:
                win32gui.ShowWindow(hwnd, win32con.SW_MAXIMIZE)
            elif win32gui.IsIconic(hwnd):
                win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
            else:
                win32gui.ShowWindow(hwnd, win32con.SW_SHOW)
            if foreground:
                win32gui.SetForegroundWindow(hwnd)
            return True
        except Exception:
            return False

    @staticmethod
    def find_window(names: Iterable[str]):
        windows = []
        names = tuple(name.lower() for name in names)

        def callback(hwnd, _):
            if not win32gui.IsWindowVisible(hwnd):
                return
            try:
                _, pid = win32process.GetWindowThreadProcessId(hwnd)
                exe = psutil.Process(pid).name().lower()
            except Exception:
                exe = ""
            if exe in names and win32gui.GetWindowText(hwnd):
                windows.append(hwnd)

        try:
            win32gui.EnumWindows(callback, None)
        except Exception:
            return None
        return windows[0] if windows else None

    @classmethod
    def find_window_by_query(cls, query: str):
        query = query.lower().strip()
        windows = []

        def callback(hwnd, _):
            if not win32gui.IsWindowVisible(hwnd):
                return
            title = win32gui.GetWindowText(hwnd)
            if not title:
                return
            try:
                _, pid = win32process.GetWindowThreadProcessId(hwnd)
                exe = psutil.Process(pid).name().lower()
            except Exception:
                exe = ""
            haystack = f"{title} {exe}".lower()
            if query in haystack:
                windows.append((hwnd, title, exe))

        try:
            win32gui.EnumWindows(callback, None)
        except Exception:
            return None
        return windows[0] if windows else None

    @classmethod
    def set_clipboard_text(cls, text: str):
        if not pyperclip:
            return None
        previous = ""
        try:
            previous = pyperclip.paste()
        except Exception:
            previous = ""
        try:
            pyperclip.copy(text or "")
            return previous
        except Exception:
            return None

    @classmethod
    def restore_clipboard_text(cls, previous):
        if pyperclip is None or previous is None:
            return
        try:
            pyperclip.copy(previous)
        except Exception:
            pass

    @classmethod
    def read_clipboard_text(cls) -> str:
        if pyperclip is None:
            return ""
        try:
            return pyperclip.paste() or ""
        except Exception:
            return ""

    @classmethod
    def paste_text(cls, text: str) -> bool:
        previous = cls.set_clipboard_text(text)
        if previous is None and pyperclip is None:
            return False
        try:
            pyautogui.hotkey("ctrl", "v")
            return True
        except Exception:
            return False
        finally:
            try:
                cls.restore_clipboard_text(previous)
            except Exception:
                pass

    @classmethod
    def focus_browser(cls, provider: str) -> ActionResult:
        return cls.focus_named_window(cls.browser_names, "browser", provider)

    @classmethod
    def capture_browser_url(cls, provider: str) -> ActionResult:
        focus = cls.focus_browser(provider)
        if not focus.success:
            return focus
        previous = cls.set_clipboard_text("")
        if pyperclip is None and previous is None:
            return ActionResult(
                False,
                "Clipboard access is unavailable, so I could not capture the current browser URL.",
                target_app="browser",
                metadata={"provider": provider, "route": "clipboard_unavailable"},
            )
        cls.hotkey("ctrl", "l")
        cls.sleep(0.08)
        cls.hotkey("ctrl", "c")
        cls.sleep(0.12)
        captured = cls.read_clipboard_text().strip()
        pyautogui.press("esc")
        cls.restore_clipboard_text(previous)
        if not captured:
            return ActionResult(
                False,
                "I could not capture the current browser URL.",
                target_app="browser",
                metadata={"provider": provider, "route": "url_capture_empty"},
            )
        return ActionResult(
            True,
            f"Captured the current browser URL.",
            target_app="browser",
            focus_changed=True,
            followup_text=captured,
            user_visible_effects=[captured],
            metadata={"provider": provider, "route": "browser_url_capture", "captured_url": captured},
        )

    @classmethod
    def copy_foreground_selection(cls, provider: str, target_app: str, label: str = "selection") -> ActionResult:
        previous = cls.set_clipboard_text("")
        if pyperclip is None and previous is None:
            return ActionResult(
                False,
                "Clipboard access is unavailable, so I could not copy that selection.",
                target_app=target_app,
                metadata={"provider": provider, "route": "clipboard_unavailable"},
            )
        cls.hotkey("ctrl", "c")
        cls.sleep(0.18)
        captured = cls.read_clipboard_text().strip()
        cls.restore_clipboard_text(previous)
        if not captured:
            return ActionResult(
                False,
                f"I could not copy any {label} from the current foreground app.",
                target_app=target_app,
                metadata={"provider": provider, "route": "copy_empty"},
            )
        return ActionResult(
            True,
            f"Copied the current {label}.",
            target_app=target_app,
            focus_changed=False,
            followup_text=captured,
            user_visible_effects=[captured[:120]],
            metadata={"provider": provider, "route": "clipboard_copy", "captured_text": captured},
        )

    @classmethod
    def capture_foreground_document_text(cls, provider: str, target_app: str, label: str) -> ActionResult:
        previous = cls.set_clipboard_text("")
        if pyperclip is None and previous is None:
            return ActionResult(
                False,
                "Clipboard access is unavailable, so I could not capture the current page.",
                target_app=target_app,
                metadata={"provider": provider, "route": "clipboard_unavailable"},
            )
        cls.hotkey("ctrl", "a")
        cls.sleep(0.08)
        cls.hotkey("ctrl", "c")
        cls.sleep(0.22)
        captured = cls.read_clipboard_text().strip()
        cls.restore_clipboard_text(previous)
        if not captured:
            return ActionResult(
                False,
                f"I could not capture the current {label}.",
                target_app=target_app,
                metadata={"provider": provider, "route": "capture_empty"},
            )
        return ActionResult(
            True,
            f"Captured the current {label}.",
            target_app=target_app,
            focus_changed=False,
            followup_text=captured,
            user_visible_effects=[captured[:120]],
            metadata={"provider": provider, "route": "capture_full", "captured_text": captured},
        )

    @classmethod
    def drive_browser_address_bar(cls, target: str, provider: str, message: str) -> ActionResult:
        focus_result = cls.focus_named_window(cls.browser_names, "browser", provider)
        if not focus_result.success:
            if target.startswith("http"):
                webbrowser.open(target)
            else:
                webbrowser.open("https://" + target)
            return ActionResult(
                True,
                message,
                target_app="browser",
                focus_changed=True,
                user_visible_effects=[target],
                metadata={"provider": provider, "route": "browser_fallback"},
            )

        cls.sleep(0.25)
        previous = cls.set_clipboard_text(target)
        if previous is None:
            webbrowser.open(target)
            return ActionResult(
                True,
                f"{message} I had to fall back to the default browser open path.",
                target_app="browser",
                focus_changed=True,
                user_visible_effects=[target],
                metadata={"provider": provider, "route": "browser_fallback", "clipboard_available": False},
            )

        cls.hotkey("ctrl", "l")
        cls.sleep(0.05)
        cls.hotkey("ctrl", "v")
        cls.sleep(0.05)
        pyautogui.press("enter")
        cls.restore_clipboard_text(previous)
        return ActionResult(
            True,
            message,
            target_app="browser",
            focus_changed=True,
            user_visible_effects=[target],
            metadata={"provider": provider, "route": "existing_browser", "clipboard_available": True},
        )

    @classmethod
    def drive_spotify_search(cls, query: str, provider: str, play_request: bool = False) -> ActionResult:
        focused = cls.focus_named_window(cls.spotify_names, "spotify", provider)
        if focused.success:
            result = cls._submit_spotify_query(query, provider, play_request, route="existing_spotify", launched=False)
            if result is not None:
                return result

        launch_result = cls.launch_app("spotify")
        if launch_result.success:
            cls.sleep(SPOTIFY_LAUNCH_BUFFER_SECONDS)
            focused = cls.focus_named_window(cls.spotify_names, "spotify", provider)
            if focused.success:
                result = cls._submit_spotify_query(query, provider, play_request, route="launch_then_search", launched=True)
                if result is not None:
                    return result

        try:
            os.startfile(f"spotify:search:{quote_plus(query)}")
            return ActionResult(
                True,
                f"Opened Spotify search for {query}.",
                target_app="spotify",
                focus_changed=False,
                user_visible_effects=[f"spotify:search:{query}"],
                followup_text="Spotify may come forward briefly while the search opens.",
                metadata={"provider": provider, "route": "spotify_uri"},
            )
        except OSError as exc:
            return ActionResult(False, f"Failed to send Spotify search for {query}: {exc}", target_app="spotify", metadata={"provider": provider})

    @classmethod
    def _submit_spotify_query(cls, query: str, provider: str, play_request: bool, route: str, launched: bool) -> Optional[ActionResult]:
        cls.sleep(SPOTIFY_SEARCH_BUFFER_SECONDS)
        pyautogui.press("esc")
        cls.sleep(0.08)
        pyautogui.press("esc")
        cls.sleep(0.08)
        cls.hotkey("ctrl", "l")
        cls.sleep(0.08)
        previous = cls.set_clipboard_text(query)
        if previous is None:
            return None
        cls.hotkey("ctrl", "v")
        cls.sleep(0.08)
        pyautogui.press("enter")

        followup = "Alice used the existing Spotify window."
        message = f"Sent Spotify a search for {query}."
        if launched:
            followup = "Alice launched Spotify before sending the search."
            message = f"Launched Spotify and searched for {query}."

        playback_route = route
        ocr_assisted = False
        ocr_line = ""
        playback_verified = False
        if play_request:
            visible_query = _visible_spotify_query(query)
            ocr_assisted, ocr_line, playback_verified = cls._commit_spotify_playback(visible_query)
            message = f"Sent Spotify a play request for {visible_query}."
            if launched:
                message = f"Launched Spotify and sent a play request for {visible_query}."
            playback_route = "spotify_ocr_playback" if ocr_assisted else "spotify_keyboard_playback"

        cls.restore_clipboard_text(previous)
        return ActionResult(
            True,
            message,
            target_app="spotify",
            focus_changed=True,
            user_visible_effects=[f"spotify search {query}"],
            followup_text=followup,
            metadata={
                "provider": provider,
                "route": playback_route,
                "clipboard_available": True,
                "play_request": play_request,
                "ocr_assisted": ocr_assisted,
                "ocr_line": ocr_line,
                "playback_verified": playback_verified,
                "search_route": route,
            },
        )

    @classmethod
    def _commit_spotify_playback(cls, visible_query: str) -> tuple[bool, str, bool]:
        cls.sleep(SPOTIFY_PLAY_BUFFER_SECONDS)
        pyautogui.press("home")
        cls.sleep(0.12)
        pyautogui.press("enter")
        cls.sleep(SPOTIFY_RESULT_BUFFER_SECONDS)
        ocr_matches = cls._spotify_result_candidates_by_ocr(visible_query)
        if ocr_matches:
            for ocr_match in ocr_matches[:3]:
                matched_line = str(ocr_match.get("text", "")).strip()
                if cls._is_spotify_hero_result(ocr_match):
                    play_x = int(ocr_match["left"]) + max(40, int(ocr_match["width"]) - 60)
                    play_y = int(ocr_match["center_y"])
                    pyautogui.click(play_x, play_y)
                else:
                    pyautogui.doubleClick(int(ocr_match["center_x"]), int(ocr_match["center_y"]))
                cls.sleep(1.15)
                if cls._verify_spotify_playback(visible_query, matched_line):
                    return True, matched_line, True
            return True, str(ocr_matches[0].get("text", "")).strip(), False
        for _ in range(max(1, SPOTIFY_RESULTS_TAB_STEPS)):
            pyautogui.press("tab")
            cls.sleep(0.12)
        pyautogui.press("down")
        cls.sleep(0.14)
        pyautogui.press("enter")
        cls.sleep(0.35)
        pyautogui.press("space")
        cls.sleep(0.95)
        return False, "", cls._verify_spotify_playback(visible_query, "")

    @classmethod
    def _is_spotify_hero_result(cls, hitbox: dict) -> bool:
        return int(hitbox.get("width", 0)) >= 620 and int(hitbox.get("height", 0)) >= 90

    @classmethod
    def _verify_spotify_playback(cls, query: str, matched_line: str) -> bool:
        snapshot = cls.capture_live_ocr_context()
        if snapshot is None:
            return False
        lines = list(snapshot.ui_hitboxes or _group_ocr_regions_into_lines(snapshot.ocr_regions))
        if not lines:
            return False

        for line in lines:
            text = str(line.get("text", "")).strip()
            if not text:
                continue
            top = int(line.get("top", 0))
            left = int(line.get("left", 0))
            if top < 980:
                continue
            if left < 80:
                continue
            if left > 820:
                continue
            if _line_contains_query_tokens(text, query, minimum_matches=2):
                return True
            if matched_line and _line_contains_query_tokens(text, matched_line, minimum_matches=2):
                return True
        return False

    @classmethod
    def _spotify_result_candidates_by_ocr(cls, query: str) -> list[dict]:
        snapshot = cls.capture_live_ocr_context()
        if snapshot is None:
            return []
        hitboxes = list(snapshot.ui_hitboxes or _group_ocr_regions_into_lines(snapshot.ocr_regions))
        if not hitboxes:
            return []

        significant_query = query.lower().strip()
        banned_fragments = (
            "track:",
            "playlist:",
            "yourlibrary",
            "your library",
            "likedsongs",
            "liked songs",
            "artist",
            "artists",
            "songs",
            "profiles",
            "show all",
            "clicktostartlistening",
            "click to start listening",
        )
        candidates = []
        for hitbox in hitboxes:
            text = str(hitbox.get("text", "")).strip()
            lowered = text.lower()
            if not text:
                continue
            if any(fragment in lowered for fragment in banned_fragments):
                continue

            score = _score_ocr_line(significant_query, text)
            if score <= 0:
                continue
            top = int(hitbox.get("top", 0))
            left = int(hitbox.get("left", 0))
            center_y = int(hitbox.get("center_y", 0))
            if top < 140:
                score -= 1.25
            if top < 220:
                score -= 0.4
            if center_y < 220:
                score -= 0.25
            if top < 300:
                score -= 1.5
            if left < 420:
                score -= 2.25
            elif left < 520:
                score -= 0.75
            if 480 <= left <= 900:
                score += 0.9
            if 320 <= top <= 980:
                score += 0.6
            if ("from" in lowered or "(" in text) and "playlist" not in lowered:
                score += 0.35
            hitbox = dict(hitbox)
            hitbox["_score"] = score
            candidates.append((score, hitbox))

        if not candidates:
            return []
        candidates.sort(key=lambda item: item[0], reverse=True)
        filtered = [hitbox for score, hitbox in candidates if score >= 3.2]
        deduped = []
        seen = set()
        for hitbox in filtered:
            key = (str(hitbox.get("text", "")).lower(), int(hitbox.get("top", 0)), int(hitbox.get("left", 0)))
            if key in seen:
                continue
            seen.add(key)
            deduped.append(hitbox)
        return cls._reorder_spotify_candidates(query, deduped, hitboxes)

    @classmethod
    def _spotify_candidate_label(cls, candidate: dict, hitboxes: list[dict]) -> str:
        candidate_left = int(candidate.get("left", 0))
        candidate_top = int(candidate.get("top", 0))
        candidate_center_y = int(candidate.get("center_y", 0))
        for hitbox in hitboxes:
            text = str(hitbox.get("text", "")).lower().strip()
            if not text:
                continue
            left = int(hitbox.get("left", 0))
            top = int(hitbox.get("top", 0))
            center_y = int(hitbox.get("center_y", 0))
            if left < candidate_left - 40 or left > candidate_left + 180:
                continue
            if center_y <= candidate_center_y:
                continue
            if top - candidate_top > 90:
                continue
            if "song" in text:
                return "song"
            if "music video" in text:
                return "music_video"
            if "playlist" in text:
                return "playlist"
            if "single" in text:
                return "single"
        return ""

    @classmethod
    def _reorder_spotify_candidates(cls, query: str, candidates: list[dict], hitboxes: list[dict]) -> list[dict]:
        if not candidates:
            return []

        lowered_query = query.lower().strip()
        is_playlist = "playlist" in lowered_query
        if is_playlist:
            return candidates

        anchor = None
        for hitbox in hitboxes:
            text = str(hitbox.get("text", "")).lower()
            top = int(hitbox.get("top", 0))
            if top > 180:
                continue
            if "track:" in text and any(token in text for token in _query_tokens(lowered_query)[:2]):
                anchor = hitbox
                break
        anchor_top = int(anchor.get("top", 0)) if anchor else 0

        main_pane = [
            item for item in candidates
            if int(item.get("left", 0)) >= 520 and int(item.get("top", 0)) >= max(180, anchor_top + 70)
        ]
        main_pane.sort(key=lambda item: (int(item.get("top", 0)), int(item.get("left", 0))))
        song_rows = [item for item in main_pane if cls._spotify_candidate_label(item, hitboxes) == "song"]
        if main_pane:
            preferred = sorted(main_pane, key=lambda item: (int(item.get("top", 0)), int(item.get("left", 0))))
            ordered = []
            seen = set()
            for item in preferred + candidates:
                key = (str(item.get("text", "")).lower(), int(item.get("top", 0)), int(item.get("left", 0)))
                if key in seen:
                    continue
                seen.add(key)
                ordered.append(item)
            return ordered

        strong_exact = []
        for item in main_pane:
            text = str(item.get("text", "")).strip()
            lowered = text.lower()
            if not _line_contains_query_tokens(text, lowered_query, minimum_matches=max(2, len(_query_tokens(lowered_query)))):
                continue
            bonus = 0.0
            if "from" in lowered:
                bonus += 1.2
            if "(" in text or ")" in text:
                bonus += 0.5
            if "lofi" in lowered:
                bonus -= 1.5
            if "flip" in lowered:
                bonus -= 1.2
            if "version" in lowered:
                bonus -= 0.3
            strong_exact.append(((_score_ocr_line(lowered_query, text) + bonus), item))

        if strong_exact:
            strong_exact.sort(key=lambda pair: pair[0], reverse=True)
            preferred = [item for _, item in strong_exact]
            ordered = []
            seen = set()
            for item in preferred + candidates:
                key = (str(item.get("text", "")).lower(), int(item.get("top", 0)), int(item.get("left", 0)))
                if key in seen:
                    continue
                seen.add(key)
                ordered.append(item)
            return ordered

        if main_pane:
            preferred = [main_pane[0]]
            for index in (1, 2, 3, 4):
                if index < len(main_pane):
                    preferred.append(main_pane[index])
            ordered = []
            seen = set()
            for item in preferred + candidates:
                key = (str(item.get("text", "")).lower(), int(item.get("top", 0)), int(item.get("left", 0)))
                if key in seen:
                    continue
                seen.add(key)
                ordered.append(item)
            return ordered
        return candidates

    @classmethod
    def launch_app(cls, app_name: str) -> ActionResult:
        cls.initialize_registry()
        candidates = resolve_app_candidates(app_name)
        if not candidates:
            return ActionResult(False, f"I could not find an installed app matching {app_name}.", target_app=app_name, metadata={"provider": "launcher"})

        top = candidates[0]
        exact_registry_match = (
            str(top.get("source", "")).lower() == "registry"
            and normalize_name(str(top.get("name", "")).strip()) == normalize_name(app_name)
        )
        if not exact_registry_match and len(candidates) > 1 and (top.get("score", 0) - candidates[1].get("score", 0)) < 0.08:
            names = []
            for item in candidates[:3]:
                names.append(item.get("name") or item.get("title") or item.get("process") or "unknown")
            return ActionResult(
                False,
                f"I found multiple possible apps for {app_name}: {', '.join(names)}.",
                target_app=app_name,
                metadata={"provider": "launcher", "ambiguity": names},
            )

        key = cls.resolve_app_key(top.get("name") or app_name) or top.get("name") or app_name

        existing = cls.restore_or_show_running_app(key)
        if existing is not None:
            return existing

        launch_target = top.get("path") or cls.app_registry.get(key)
        if not launch_target:
            return ActionResult(False, f"{key} is not configured on this system.", target_app=key, metadata={"provider": "launcher"})
        try:
            if re.match(r"^[a-zA-Z0-9\\-]+:", launch_target) and not launch_target.lower().startswith(("c:\\", "d:\\")):
                os.startfile(launch_target)
            elif Path(launch_target).exists():
                os.startfile(launch_target)
            else:
                subprocess.Popen([launch_target], shell=False)
            cls.sleep(APP_OPEN_BUFFER_SECONDS)
            existing = cls.restore_or_show_running_app(key)
            if existing is not None:
                existing.message = f"Opened and maximized {key}."
                existing.focus_changed = True
                existing.metadata["route"] = "launch_then_present"
                existing.metadata["background_safe"] = False
                return existing
            return ActionResult(
                True,
                f"Launched {key}.",
                target_app=key,
                focus_changed=True,
                metadata={"provider": "launcher", "background_safe": False, "route": "launch_unverified"},
            )
        except Exception as exc:
            return ActionResult(False, f"Failed to launch {key}: {exc}", target_app=key, metadata={"provider": "launcher"})

    @classmethod
    def restore_or_show_running_app(cls, key: str) -> Optional[ActionResult]:
        focus_names = cls.app_focus_names.get(key)
        if focus_names and WIN32_AVAILABLE:
            hwnd = cls.find_window(focus_names)
            if hwnd:
                cls.present_hwnd(hwnd, maximize=True, foreground=True)
                return ActionResult(
                    True,
                    f"Opened and maximized {key}.",
                    target_app=key,
                    focus_changed=True,
                    metadata={"provider": "launcher", "background_safe": False, "route": "restore_existing"},
                )

        for item in search_windows(key, limit=5):
            hwnd = item.get("hwnd")
            if hwnd and WIN32_AVAILABLE:
                try:
                    cls.present_hwnd(hwnd, maximize=True, foreground=True)
                    title = item.get("title") or key
                    return ActionResult(
                        True,
                        f"Opened and maximized {title}.",
                        target_app=key,
                        focus_changed=True,
                        metadata={"provider": "launcher", "background_safe": False, "route": "restore_existing_window"},
                    )
                except Exception:
                    continue

        return None

    @classmethod
    def resolve_app_key(cls, app_name: str) -> Optional[str]:
        cls.initialize_registry()
        key = app_name.lower().strip()
        if key in cls.app_registry:
            return key
        for candidate in cls.app_registry:
            if key in candidate or candidate in key:
                return candidate
        return None

    @classmethod
    def set_window_state(cls, query: str, state: str) -> ActionResult:
        if not WIN32_AVAILABLE:
            return ActionResult(False, "Window state control needs pywin32 on Windows.", target_app=query, metadata={"provider": "window_state"})
        query = _clean_target_query(query)
        logical = cls.resolve_app_key(query) or query
        focus_names = cls.app_focus_names.get(logical)
        match = None
        if focus_names:
            hwnd = cls.find_window(focus_names)
            if hwnd:
                try:
                    title = win32gui.GetWindowText(hwnd)
                except Exception:
                    title = logical
                match = (hwnd, title, logical)
        if not match:
            match = cls.find_window_by_query(query)
        if not match:
            return ActionResult(False, f"No open window matched {query}.", target_app=query, metadata={"provider": "window_state"})

        hwnd, title, exe = match
        state = state.lower().strip()
        try:
            if state in {"minimize", "minimise"}:
                win32gui.ShowWindow(hwnd, win32con.SW_MINIMIZE)
                message = f"Minimized {title}."
            elif state in {"restore", "show"}:
                win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
                message = f"Restored {title}."
            elif state in {"hide"}:
                win32gui.ShowWindow(hwnd, win32con.SW_HIDE)
                message = f"Hid {title}."
            elif state in {"maximize", "maximise"}:
                win32gui.ShowWindow(hwnd, win32con.SW_MAXIMIZE)
                message = f"Maximized {title}."
            else:
                return ActionResult(False, f"I do not support the window state '{state}'.", target_app=query, metadata={"provider": "window_state"})
            return ActionResult(
                True,
                message,
                target_app=exe or query,
                metadata={"provider": "window_state", "background_safe": True},
            )
        except Exception as exc:
            return ActionResult(False, f"Failed to change window state: {exc}", target_app=query, metadata={"provider": "window_state"})


class MediaActionProvider(BaseActionProvider):
    name = "media"

    def try_execute(self, intent: str, normalized: str, context: ContextSnapshot) -> Optional[ActionResult]:
        if any(token in normalized for token in ("mute", "unmute")):
            result = VolumeProvider.controller.toggle_mute()
            return ActionResult(result.ok, result.message, target_app="volume", metadata={"provider": self.name, "used_api": result.used_api})
        if any(token in normalized for token in ("pause music", "pause song", "pause playback", "resume music", "resume playback", "play pause")):
            return WindowsActionSupport.press_key("playpause", "spotify", "Toggled playback.", self.name)
        if any(token in normalized for token in ("next song", "next track", "skip song", "skip track")):
            return WindowsActionSupport.press_key("nexttrack", "spotify", "Skipped to the next track.", self.name)
        if any(token in normalized for token in ("previous song", "previous track", "last song", "last track")):
            return WindowsActionSupport.press_key("prevtrack", "spotify", "Went back to the previous track.", self.name)
        if normalized.startswith("play ") and ("spotify" in normalized or "spotify.exe" in (context.active_app or "").lower()):
            return self._play_on_spotify(intent)
        if normalized.startswith("search spotify for "):
            query = re.sub(r"(?i)^search spotify for\s+", "", intent).strip()
            if query:
                return WindowsActionSupport.drive_spotify_search(query, self.name, play_request=False)
        if normalized.startswith("search on spotify for "):
            query = re.sub(r"(?i)^search on spotify for\s+", "", intent).strip()
            if query:
                return WindowsActionSupport.drive_spotify_search(query, self.name, play_request=False)
        if any(token in normalized for token in ("focus spotify", "switch to spotify", "open spotify")):
            if "open spotify" in normalized:
                try:
                    result = WindowsActionSupport.launch_app("spotify")
                    if result.success:
                        return result
                except OSError:
                    pass
            return WindowsActionSupport.focus_named_window(WindowsActionSupport.spotify_names, "spotify", self.name)
        return None

    def _play_on_spotify(self, intent: str) -> ActionResult:
        parsed = _parse_spotify_play_request(intent)
        if not parsed.get("title"):
            return ActionResult(False, "I need a song or artist name to search on Spotify.", target_app="spotify", metadata={"provider": self.name})
        search_query = str(parsed.get("search_query", "")).strip()
        return WindowsActionSupport.drive_spotify_search(search_query, self.name, play_request=True)


class BrowserActionProvider(BaseActionProvider):
    name = "browser"

    def try_execute(self, intent: str, normalized: str, context: ContextSnapshot) -> Optional[ActionResult]:
        if any(token in normalized for token in ("switch to browser", "focus browser", "open browser")):
            if "open browser" in normalized:
                return WindowsActionSupport.launch_app("browser")
            return WindowsActionSupport.focus_named_window(WindowsActionSupport.browser_names, "browser", self.name)

        navigation = self._browser_navigation_action(intent, normalized)
        if navigation is not None:
            return navigation

        page_ops = self._browser_page_action(intent, normalized)
        if page_ops is not None:
            return page_ops

        if ("browser" in normalized and "tab" in normalized) or ("tab with " in normalized) or ("tab about " in normalized) or ("tab for " in normalized):
            return self._browser_tab_action(intent, normalized)

        search_tab_match = re.search(r"(?i)^search\s+tab\s+(?:with|about|for)\s+(.+)$", intent.strip())
        if search_tab_match:
            query = search_tab_match.group(1).strip().strip('"').lower()
            return self._search_for_tab(query)

        if normalized.startswith("go to ") or normalized.startswith("open http") or normalized.startswith("open www."):
            return self._open_target(intent)

        if normalized.startswith("search for "):
            query = re.sub(r"(?i)^search for\s+", "", intent).strip()
            if query:
                url = "https://www.google.com/search?q=" + quote_plus(query)
                return WindowsActionSupport.drive_browser_address_bar(url, self.name, f"Searched the web for {query}.")
        generic_search_match = re.search(r"(?i)^search\s+(.+)$", intent.strip())
        if generic_search_match:
            query = generic_search_match.group(1).strip()
            if query and not query.lower().startswith(("spotify for ", "on spotify for ", "tab with ", "tab about ", "tab for ")):
                url = "https://www.google.com/search?q=" + quote_plus(query)
                return WindowsActionSupport.drive_browser_address_bar(url, self.name, f"Searched the web for {query}.")
        return None

    def _browser_navigation_action(self, intent: str, normalized: str) -> Optional[ActionResult]:
        browserish = "browser" in normalized or any(
            token in normalized
            for token in ("page", "website", "tab", "search result", "search page")
        )
        if not browserish:
            return None
        focus = WindowsActionSupport.focus_browser(self.name)
        if not focus.success:
            return focus

        actions = [
            (("go back", "back in browser", "previous page"), ("alt", "left"), "Went back in the browser."),
            (("go forward", "forward in browser", "next page"), ("alt", "right"), "Went forward in the browser."),
            (("refresh page", "refresh browser", "reload page", "reload browser"), ("ctrl", "r"), "Refreshed the current browser page."),
            (("hard refresh", "force refresh"), ("ctrl", "shift", "r"), "Forced a hard refresh of the current browser page."),
            (("reopen closed tab", "restore closed tab"), ("ctrl", "shift", "t"), "Reopened the last closed browser tab."),
            (("bookmark page", "bookmark this page"), ("ctrl", "d"), "Opened bookmark creation for the current page."),
            (("open downloads", "show downloads"), ("ctrl", "j"), "Opened browser downloads."),
            (("open history", "show history"), ("ctrl", "h"), "Opened browser history."),
        ]
        for phrases, hotkey, message in actions:
            if any(phrase in normalized for phrase in phrases):
                pyautogui.hotkey(*hotkey)
                return self.handled(message, focus_changed=True, target_app="browser")
        return None

    def _browser_page_action(self, intent: str, normalized: str) -> Optional[ActionResult]:
        if not any(
            token in normalized
            for token in (
                "scroll",
                "find on page",
                "copy selection",
                "copy this page",
                "copy the page",
                "save this page",
                "save page",
                "make this page a note",
                "make the page a note",
                "capture page",
                "selected text",
            )
        ):
            return None

        focus = WindowsActionSupport.focus_browser(self.name)
        if not focus.success:
            return focus

        if "find on page " in normalized:
            query = re.sub(r"(?i)^.*find on page\s+", "", intent).strip().strip('"')
            if not query:
                return ActionResult(False, "I need some text to search for on the page.", target_app="browser", metadata={"provider": self.name})
            pyautogui.hotkey("ctrl", "f")
            WindowsActionSupport.sleep(0.08)
            if not WindowsActionSupport.paste_text(query):
                pyautogui.write(query, interval=0.01)
            return self.handled(f"Searched the current page for {query}.", focus_changed=True, target_app="browser")

        scroll_match = re.search(r"(?i)\bscroll\s+(down|up)(?:\s+by\s+(\d+))?", intent)
        if scroll_match:
            direction = scroll_match.group(1).lower()
            amount = int(scroll_match.group(2) or "3")
            amount = max(1, min(amount, 12))
            clicks = -amount if direction == "down" else amount
            pyautogui.scroll(clicks * 420)
            return self.handled(f"Scrolled {direction} in the browser.", focus_changed=True, target_app="browser")

        if any(token in normalized for token in ("copy selected text", "copy selection", "copy current selection")):
            return WindowsActionSupport.copy_foreground_selection(self.name, "browser", label="selection")

        note_triggers = (
            "copy this page and make it a note",
            "save this page as a note",
            "make this page a note",
            "make the page a note",
            "capture page as note",
        )
        if any(trigger in normalized for trigger in note_triggers):
            captured = WindowsActionSupport.capture_foreground_document_text(self.name, "browser", "browser page")
            if not captured.success:
                return captured
            page_text = captured.metadata.get("captured_text", "").strip()
            title = self._note_title_from_context(context)
            target = PRODUCTIVITY.create_text_file(title, content=page_text, extension=".md")
            return self.handled(
                f"Saved the current browser page as {target.name}.",
                target_app="productivity",
                user_visible_effects=[str(target)],
                metadata={"background_safe": True, "route": "browser_capture_note"},
            )

        if any(token in normalized for token in ("copy this page", "copy the page", "capture page text")):
            return WindowsActionSupport.capture_foreground_document_text(self.name, "browser", "browser page")

        return None

    def _open_target(self, intent: str) -> ActionResult:
        cleaned = re.sub(r"(?i)^(open|go to)\s+", "", intent).strip()
        target = cleaned
        if "." not in target and " " in target:
            target = "https://www.google.com/search?q=" + quote_plus(cleaned)
        elif "." not in target:
            target = f"https://{target}"
        return WindowsActionSupport.drive_browser_address_bar(target, self.name, f"Opened {cleaned}.")

    def _browser_tab_action(self, intent: str, normalized: str) -> ActionResult:
        focus_result = WindowsActionSupport.focus_browser(self.name)
        if not focus_result.success:
            return focus_result
        match = re.search(r"(?i)tab\s+(?:with|about|for)\s+(.+)$", intent.strip())
        if match:
            query = match.group(1).strip().strip('"').lower()
            return self._search_for_tab(query)
        if "next tab" in normalized:
            pyautogui.hotkey("ctrl", "tab")
            return self.handled("Moved to the next browser tab.", focus_changed=True, target_app="browser")
        if "previous tab" in normalized:
            pyautogui.hotkey("ctrl", "shift", "tab")
            return self.handled("Moved to the previous browser tab.", focus_changed=True, target_app="browser")
        if "close tab" in normalized:
            pyautogui.hotkey("ctrl", "w")
            return self.handled("Closed the current browser tab.", focus_changed=True, target_app="browser")
        if "new tab" in normalized:
            pyautogui.hotkey("ctrl", "t")
            return self.handled("Opened a new browser tab.", focus_changed=True, target_app="browser")
        return self.handled(
            "Focused the browser. Specific title-based tab targeting still needs a deeper integration layer.",
            focus_changed=True,
            target_app="browser",
        )

    def _search_for_tab(self, query: str) -> ActionResult:
        for item in search_windows(query, limit=8):
            process_name = (item.get("process") or "").lower()
            if process_name in WindowsActionSupport.browser_names:
                hwnd = item.get("hwnd")
                if hwnd and WindowsActionSupport.focus_hwnd(hwnd):
                    return self.handled(
                        f"Switched to the browser window matching {query}.",
                        focus_changed=True,
                        target_app="browser",
                        metadata={"provider": self.name, "route": "window_title_match"},
                    )

        seen = set()
        for _ in range(12):
            title = self._foreground_title().lower()
            if query and query in title:
                return self.handled(
                    f"Switched to the browser tab matching {query}.",
                    focus_changed=True,
                    target_app="browser",
                    metadata={"provider": self.name, "route": "tab_cycle_match"},
                )
            if title in seen:
                break
            seen.add(title)
            pyautogui.hotkey("ctrl", "tab")
            pyautogui.sleep(0.15)
        return ActionResult(
            False,
            f"I could not find a clear browser tab matching {query}.",
            target_app="browser",
            metadata={"provider": self.name, "ambiguity": []},
        )

    @staticmethod
    def _foreground_title() -> str:
        if not WIN32_AVAILABLE:
            return ""
        try:
            hwnd = win32gui.GetForegroundWindow()
            return win32gui.GetWindowText(hwnd) or ""
        except Exception:
            return ""

    @staticmethod
    def _note_title_from_context(context: ContextSnapshot) -> str:
        base = context.window_title or context.active_app or "browser-page"
        base = re.sub(r"\s*[-|].*$", "", base).strip()
        base = base or "browser-page"
        return f"{base}-note"


class FileActionProvider(BaseActionProvider):
    name = "files"

    def try_execute(self, intent: str, normalized: str, context: ContextSnapshot) -> Optional[ActionResult]:
        if normalized.startswith("open ") or normalized.startswith("go to "):
            cleaned = re.sub(r"(?i)^(open|go to)\s+", "", intent).strip()
            maybe_path = Path(cleaned.strip('"'))
            if maybe_path.exists():
                os.startfile(str(maybe_path))
                return self.handled(f"Opened {maybe_path.name}.", target_app="files")
            roots = common_file_roots(Path.cwd())
            candidates = search_files(cleaned, roots)
            if candidates:
                top = candidates[0]
                if len(candidates) > 1 and (top["score"] - candidates[1]["score"]) < 0.06:
                    names = [Path(item["path"]).name for item in candidates[:3]]
                    return ActionResult(
                        False,
                        f"I found multiple files for {cleaned}: {', '.join(names)}.",
                        target_app="files",
                        metadata={"provider": self.name, "ambiguity": names},
                    )
                os.startfile(top["path"])
                return self.handled(f"Opened {Path(top['path']).name}.", target_app="files", user_visible_effects=[top["path"]])
        if any(token in normalized for token in ("open word", "open document", "open file", "focus word", "switch to word")):
            if "open word" in normalized:
                try:
                    os.startfile("winword")
                    return self.handled("Opened Word.", target_app="word", user_visible_effects=["word launch"])
                except OSError:
                    pass
            if any(token in normalized for token in ("focus word", "switch to word")):
                return WindowsActionSupport.focus_named_window(WindowsActionSupport.word_names, "word", self.name)
            return ActionResult(
                False,
                "I can open a document when you give me a concrete path or filename I can resolve.",
                target_app="files",
                metadata={"provider": self.name},
            )
        return None


class DesktopActionProvider(BaseActionProvider):
    name = "desktop"

    def try_execute(self, intent: str, normalized: str, context: ContextSnapshot) -> Optional[ActionResult]:
        screen_action = self._handle_screen_text_actions(intent, normalized, context)
        if screen_action is not None:
            return screen_action

        screenshot = self._handle_screenshot(intent, normalized)
        if screenshot is not None:
            return screenshot

        copy_action = self._handle_copy(normalized)
        if copy_action is not None:
            return copy_action

        type_action = self._handle_typing(intent, normalized)
        if type_action is not None:
            return type_action

        key_action = self._handle_keypress(normalized)
        if key_action is not None:
            return key_action

        return None

    def _handle_screen_text_actions(self, intent: str, normalized: str, context: ContextSnapshot) -> Optional[ActionResult]:
        ocr_available = bool(context.capability_flags.get("ocr_available"))
        ocr_backend = str(context.capability_flags.get("ocr_backend") or "none")

        def ocr_unavailable_result(action: str) -> ActionResult:
            backend_note = f" Current OCR backend: {ocr_backend}." if ocr_backend else ""
            return ActionResult(
                False,
                f"I cannot {action} because OCR is unavailable right now. Install Tesseract to enable screen text actions.{backend_note}",
                target_app="screen",
                metadata={"provider": self.name, "route": "ocr_unavailable", "ocr_backend": ocr_backend},
            )

        if any(token in normalized for token in ("ocr status", "screen text status", "screen vision status")):
            state = "ready" if ocr_available else "unavailable"
            return self.handled(
                f"OCR is {state}. Backend: {ocr_backend}.",
                target_app="screen",
                metadata={"route": "ocr_status", "ocr_backend": ocr_backend, "ocr_available": ocr_available},
            )

        if any(token in normalized for token in ("read visible text", "read screen text", "what text is on screen")):
            if not ocr_available:
                return ocr_unavailable_result("read visible text on screen")
            content = (context.ocr_text or "").strip()
            if not content:
                return ActionResult(False, "I could not read any visible text on screen right now.", target_app="screen", metadata={"provider": self.name, "route": "ocr_empty"})
            return self.handled(
                f"Visible text: {content[:300]}",
                target_app="screen",
                metadata={"route": "ocr_read"},
            )

        find_match = re.search(r"(?i)^(?:find|locate)\s+(.+?)\s+(?:on screen|on the screen)$", intent.strip())
        if find_match:
            if not ocr_available:
                return ocr_unavailable_result("find text on screen")
            query = find_match.group(1).strip().strip('"')
            matches = _match_ocr_regions(query, context)
            if not matches:
                return ActionResult(False, f"I could not find {query} on the screen.", target_app="screen", metadata={"provider": self.name, "route": "ocr_find"})
            region = matches[0]
            return self.handled(
                f"Found {query} on screen near ({region['center_x']}, {region['center_y']}).",
                target_app="screen",
                metadata={"route": "ocr_find", "ocr_match": region},
            )

        click_match = re.search(r"(?i)^(?:click|press)\s+(.+?)\s+(?:on screen|on the screen)$", intent.strip())
        if click_match:
            if not ocr_available:
                return ocr_unavailable_result("click text on screen")
            query = click_match.group(1).strip().strip('"')
            matches = _match_ocr_regions(query, context)
            if not matches:
                return ActionResult(False, f"I could not find {query} on the screen to click.", target_app="screen", metadata={"provider": self.name, "route": "ocr_click"})
            region = matches[0]
            pyautogui.click(region["center_x"], region["center_y"])
            return self.handled(
                f"Clicked {query} on screen.",
                target_app="screen",
                focus_changed=True,
                metadata={"route": "ocr_click", "ocr_match": region},
            )

        copy_match = re.search(r"(?i)^(?:copy|save)\s+(.+?)\s+(?:from screen|from the screen)$", intent.strip())
        if copy_match:
            if not ocr_available:
                return ocr_unavailable_result("copy text from screen")
            query = copy_match.group(1).strip().strip('"')
            matches = _match_ocr_regions(query, context)
            if not matches:
                return ActionResult(False, f"I could not find {query} on the screen to copy.", target_app="screen", metadata={"provider": self.name, "route": "ocr_copy"})
            captured = " | ".join(str(region.get("text", "")).strip() for region in matches[:5] if str(region.get("text", "")).strip())
            return self.handled(
                f"Captured visible screen text for {query}: {captured}",
                target_app="screen",
                metadata={"route": "ocr_copy", "captured_text": captured},
            )

        return None

    def _handle_screenshot(self, intent: str, normalized: str) -> Optional[ActionResult]:
        if not any(token in normalized for token in ("take screenshot", "capture screenshot", "save screenshot", "screen capture")):
            return None
        name_match = re.search(r"(?i)\b(?:called|named)\s+(.+)$", intent.strip())
        base = name_match.group(1).strip().strip('"') if name_match else f"screenshot-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
        safe_base = re.sub(r"[^a-zA-Z0-9._ -]+", "", base).strip().replace(" ", "-") or "screenshot"
        target = CAPTURES_DIR / f"{safe_base}.png"
        index = 2
        while target.exists():
            target = CAPTURES_DIR / f"{safe_base}-{index}.png"
            index += 1
        pyautogui.screenshot().save(target)
        return self.handled(
            f"Saved a screenshot as {target.name}.",
            target_app="desktop",
            user_visible_effects=[str(target)],
            metadata={"background_safe": True},
        )

    def _handle_copy(self, normalized: str) -> Optional[ActionResult]:
        if any(token in normalized for token in ("copy selected text", "copy selection", "copy current selection")):
            return WindowsActionSupport.copy_foreground_selection(self.name, "desktop", label="selection")
        return None

    def _handle_typing(self, intent: str, normalized: str) -> Optional[ActionResult]:
        paste_match = re.search(r"(?i)^(?:paste|type)\s+(.+)$", intent.strip())
        if not paste_match:
            return None
        text = paste_match.group(1).strip().strip('"')
        if not text:
            return ActionResult(False, "I need some text to type.", target_app="desktop", metadata={"provider": self.name})

        if normalized.startswith("paste "):
            if WindowsActionSupport.paste_text(text):
                return self.handled(f"Pasted text into the current app.", target_app="desktop", focus_changed=False)
            pyautogui.write(text, interval=0.01)
            return self.handled(f"Typed text into the current app.", target_app="desktop", focus_changed=False)

        pyautogui.write(text, interval=0.01)
        return self.handled(f"Typed text into the current app.", target_app="desktop", focus_changed=False)

    def _handle_keypress(self, normalized: str) -> Optional[ActionResult]:
        key_phrases = {
            "press enter": "enter",
            "hit enter": "enter",
            "press escape": "esc",
            "press esc": "esc",
            "press tab": "tab",
            "press backspace": "backspace",
        }
        for phrase, key in key_phrases.items():
            if phrase in normalized:
                pyautogui.press(key)
                return self.handled(f"Pressed {key}.", target_app="desktop", focus_changed=False)
        return None


class ProductivityActionProvider(BaseActionProvider):
    name = "productivity"

    def try_execute(self, intent: str, normalized: str, context: ContextSnapshot) -> Optional[ActionResult]:
        context_note = self._handle_context_note(intent, normalized, context)
        if context_note is not None:
            return context_note

        reminder = self._handle_reminder(intent, normalized)
        if reminder is not None:
            return reminder

        todo = self._handle_todos(intent, normalized)
        if todo is not None:
            return todo

        text_file = self._handle_text_file(intent, normalized)
        if text_file is not None:
            return text_file

        return None

    def _handle_context_note(self, intent: str, normalized: str, context: ContextSnapshot) -> Optional[ActionResult]:
        triggers = (
            "make it a note",
            "make this a note",
            "save this as a note",
            "turn this into a note",
            "copy this and make it a note",
        )
        if not any(trigger in normalized for trigger in triggers):
            return None

        content = (context.ocr_text or "").strip() or (context.summary or "").strip()
        if not content:
            return ActionResult(
                False,
                "I could not find enough visible screen content to turn into a note.",
                target_app="productivity",
                metadata={"provider": self.name},
            )

        source_name = _clean_target_query(context.active_app or context.window_title or "screen-note") or "screen-note"
        title = f"{source_name}-note"
        target = PRODUCTIVITY.create_text_file(title, content=content, extension=".md")
        return self.handled(
            f"Saved the current visible content as {target.name}.",
            target_app="productivity",
            user_visible_effects=[str(target)],
            metadata={"background_safe": True},
        )

    def _handle_reminder(self, intent: str, normalized: str) -> Optional[ActionResult]:
        if not normalized.startswith(("remind me", "set reminder", "set a reminder", "reminder")):
            if normalized not in {"list reminders", "show reminders", "show my reminders"}:
                return None

        if normalized in {"list reminders", "show reminders", "show my reminders"}:
            reminders = PRODUCTIVITY.list_reminders()
            if not reminders:
                return self.handled("You do not have any active reminders right now.", target_app="productivity")
            lines = []
            for item in reminders[:5]:
                when = item.get("fire_at", "")
                lines.append(f"{item.get('label', 'Reminder')} at {when[11:16] if len(when) >= 16 else when}")
            return self.handled("Active reminders: " + "; ".join(lines), target_app="productivity")

        item = PRODUCTIVITY.add_reminder(intent)
        if not item:
            return ActionResult(
                False,
                "I could not parse that reminder yet. Try something like 'remind me to stretch in 20 minutes' or 'remind me to call mom at 18:30'.",
                target_app="productivity",
                metadata={"provider": self.name},
            )
        when = datetime.fromisoformat(item["fire_at"]).strftime("%H:%M on %d %b")
        return self.handled(f"Reminder set for '{item['label']}' at {when}.", target_app="productivity", metadata={"background_safe": True})

    def _handle_todos(self, intent: str, normalized: str) -> Optional[ActionResult]:
        create_match = re.search(r"(?i)^(?:create|make)\s+(?:a\s+)?to\s*do\s+list(?:\s+called|\s+named)?\s+(.+)$", intent.strip())
        if create_match:
            name = create_match.group(1).strip().strip('"')
            key = PRODUCTIVITY.create_todo_list(name)
            return self.handled(f"Created todo list '{key}'.", target_app="productivity", metadata={"background_safe": True})

        add_match = re.search(r"(?i)^(?:add|put)\s+(.+?)\s+(?:to|into)\s+(?:my\s+)?(?:(.+?)\s+)?to\s*do\s+list$", intent.strip())
        if add_match:
            item_text = add_match.group(1).strip().strip('"')
            list_name = (add_match.group(2) or "personal").strip().strip('"')
            record = PRODUCTIVITY.add_todo(item_text, list_name=list_name)
            return self.handled(f"Added '{record['item']['text']}' to the {record['list']} todo list.", target_app="productivity", metadata={"background_safe": True})

        if normalized in {"show my todo list", "show todo list", "show my to do list", "list todos", "list my todos"}:
            items = PRODUCTIVITY.list_todos("personal")
            if not items:
                return self.handled("Your personal todo list is empty right now.", target_app="productivity")
            lines = [f"{index + 1}. {item['text']}" for index, item in enumerate(items[:8])]
            return self.handled("Personal todo list: " + " | ".join(lines), target_app="productivity")

        show_match = re.search(r"(?i)^(?:show|list)\s+(?:my\s+)?(.+?)\s+to\s*do\s+list$", intent.strip())
        if show_match:
            list_name = show_match.group(1).strip().strip('"')
            items = PRODUCTIVITY.list_todos(list_name)
            if not items:
                return self.handled(f"The {list_name} todo list is empty right now.", target_app="productivity")
            lines = [f"{index + 1}. {item['text']}" for index, item in enumerate(items[:8])]
            return self.handled(f"{list_name.title()} todo list: " + " | ".join(lines), target_app="productivity")

        return None

    def _handle_text_file(self, intent: str, normalized: str) -> Optional[ActionResult]:
        patterns = [
            r"(?i)^(?:create|make)\s+(?:a\s+)?text\s+file\s+(?:called|named)\s+(.+?)(?:\s+with\s+content\s+(.+))?$",
            r"(?i)^(?:create|make)\s+(?:a\s+)?note\s+(?:called|named)\s+(.+?)(?:\s+with\s+content\s+(.+))?$",
        ]
        for pattern in patterns:
            match = re.search(pattern, intent.strip())
            if not match:
                continue
            title = match.group(1).strip().strip('"')
            content = (match.group(2) or "").strip().strip('"')
            extension = ".md" if "note" in normalized else ".txt"
            target = PRODUCTIVITY.create_text_file(title, content=content, extension=extension)
            return self.handled(
                f"Created {target.name} in the background.",
                target_app="files",
                user_visible_effects=[str(target)],
                metadata={"background_safe": True},
            )
        return None


class ResearchActionProvider(BaseActionProvider):
    name = "research"
    SEARCH_ENGINE_HOSTS = ("google.", "bing.", "duckduckgo.", "search.yahoo.", "yahoo.")
    DOCUMENT_SUFFIXES = (".pdf", ".doc", ".docx", ".txt", ".md", ".rtf")

    def try_execute(self, intent: str, normalized: str, context: ContextSnapshot) -> Optional[ActionResult]:
        if not RESEARCH_WORKFLOWS_ENABLED:
            if normalized.startswith("research ") or "research" in normalized or "source collection" in normalized:
                return ActionResult(
                    False,
                    "Research workflows are temporarily disabled while I stabilize mixed-command execution.",
                    target_app="files",
                    metadata={"provider": self.name, "route": "research_temporarily_disabled"},
                )
            return None

        init_match = re.search(r"(?i)^initialize research workspace at\s+(.+)$", intent.strip())
        if init_match:
            workspace = Path(init_match.group(1).strip().strip('"'))
            workspace.mkdir(parents=True, exist_ok=True)
            return self.handled(
                f"Initialized research workspace at {workspace}.",
                target_app="files",
                metadata={"background_safe": True, "workspace_path": str(workspace)},
            )

        collect_match = re.search(r"(?i)^draft a source collection scaffold for\s+(.+?)\s+at\s+(.+)$", intent.strip())
        if collect_match:
            topic = collect_match.group(1).strip().strip('"')
            workspace = Path(collect_match.group(2).strip().strip('"'))
            spec = ResearchWorkflowManager.load_workspace_spec(str(workspace), fallback_topic=topic, raw_command=intent)
            target = ResearchWorkflowManager.draft_source_collection(spec)
            return self.handled(
                f"Drafted source collection scaffold at {target.name}.",
                target_app="files",
                user_visible_effects=[str(target)],
                metadata={"background_safe": True, "workspace_path": str(workspace)},
            )

        plan_match = re.search(r"(?i)^draft a structured content plan for\s+(.+?)\s+at\s+(.+)$", intent.strip())
        if plan_match:
            topic = plan_match.group(1).strip().strip('"')
            workspace = Path(plan_match.group(2).strip().strip('"'))
            spec = ResearchWorkflowManager.load_workspace_spec(str(workspace), fallback_topic=topic, raw_command=intent)
            target = ResearchWorkflowManager.draft_output_plan(spec)
            return self.handled(
                f"Drafted structured content plan at {target.name}.",
                target_app="files",
                user_visible_effects=[str(target)],
                metadata={"background_safe": True, "workspace_path": str(workspace)},
            )

        note_match = re.search(r"(?i)^draft a Hanabi-style research note for\s+(.+?)\s+at\s+(.+)$", intent.strip())
        if note_match:
            topic = note_match.group(1).strip().strip('"')
            workspace = Path(note_match.group(2).strip().strip('"'))
            spec = ResearchWorkflowManager.load_workspace_spec(str(workspace), fallback_topic=topic, raw_command=intent)
            target = ResearchWorkflowManager.draft_hanabi_note(spec)
            return self.handled(
                f"Drafted Hanabi-style research note at {target.name}.",
                target_app="files",
                user_visible_effects=[str(target)],
                metadata={"background_safe": True, "workspace_path": str(workspace)},
            )

        context_match = re.search(r"(?i)^draft research context for\s+(.+?)\s+at\s+(.+)$", intent.strip())
        if context_match:
            topic = context_match.group(1).strip().strip('"')
            workspace = Path(context_match.group(2).strip().strip('"'))
            spec = ResearchWorkflowManager.load_workspace_spec(str(workspace), fallback_topic=topic, raw_command=intent)
            target = ResearchWorkflowManager.draft_research_context(spec)
            return self.handled(
                f"Drafted research context at {target.name}.",
                target_app="files",
                user_visible_effects=[str(target)],
                metadata={"background_safe": True, "workspace_path": str(workspace), "route": "research_context"},
            )

        queue_match = re.search(r"(?i)^queue\s+research\s+urls?\s+(.+?)\s+(?:at|into)\s+(.+)$", intent.strip())
        if queue_match:
            raw_urls = queue_match.group(1).strip()
            workspace = self._resolve_workspace_from_hint(queue_match.group(2))
            spec = ResearchWorkflowManager.load_workspace_spec(str(workspace), fallback_topic=workspace.name, raw_command=intent)
            urls = re.findall(r"https?://\S+", raw_urls)
            if not urls:
                return ActionResult(False, "I need at least one valid URL to queue for research.", metadata={"provider": self.name, "route": "research_queue_empty"})
            target = ResearchWorkflowManager.queue_sources(spec, urls)
            return self.handled(
                f"Queued {len(urls)} research source(s) in {target.name}.",
                target_app="files",
                user_visible_effects=[str(target)],
                metadata={"background_safe": True, "workspace_path": str(workspace), "route": "research_queue_urls"},
            )

        queue_visible_match = re.search(r"(?i)^queue\s+visible\s+research\s+sources\s+(?:at|into)\s+(.+)$", intent.strip())
        if queue_visible_match:
            workspace = self._resolve_workspace_from_hint(queue_visible_match.group(1))
            spec = ResearchWorkflowManager.load_workspace_spec(str(workspace), fallback_topic=workspace.name, raw_command=intent)
            queued = self._queue_visible_sources(spec, context)
            return queued

        queue_visible_docs_match = re.search(r"(?i)^queue\s+visible\s+research\s+documents\s+(?:at|into)\s+(.+)$", intent.strip())
        if queue_visible_docs_match:
            workspace = self._resolve_workspace_from_hint(queue_visible_docs_match.group(1))
            spec = ResearchWorkflowManager.load_workspace_spec(str(workspace), fallback_topic=workspace.name, raw_command=intent)
            return self._queue_visible_sources(spec, context, documents_only=True)

        open_ingest_match = re.search(r'(?i)^open\s+and\s+ingest\s+research\s+url\s+(\S+)(?:\s+(?:at|into)\s+(.+))?$', intent.strip())
        if open_ingest_match:
            url = open_ingest_match.group(1).strip().strip('"')
            workspace = self._resolve_workspace_from_hint(open_ingest_match.group(2))
            spec = ResearchWorkflowManager.load_workspace_spec(str(workspace), fallback_topic=workspace.name, raw_command=intent)
            opened = WindowsActionSupport.drive_browser_address_bar(url, self.name, f"Opened research URL {url}.")
            if not opened.success:
                return opened
            WindowsActionSupport.sleep(2.2)
            return self._ingest_current_article(spec, context)

        open_match = re.search(r'(?i)^open\s+research\s+url\s+(\S+)(?:\s+(?:at|into)\s+(.+))?$', intent.strip())
        if open_match:
            url = open_match.group(1).strip().strip('"')
            workspace = self._resolve_workspace_from_hint(open_match.group(2))
            result = WindowsActionSupport.drive_browser_address_bar(url, self.name, f"Opened research URL {url}.")
            if result.success:
                result.metadata["workspace_path"] = str(workspace)
                result.metadata["route"] = "research_open_url"
            return result

        ingest_match = re.search(r'(?i)^(?:ingest|capture)\s+(?:this|current)\s+article\s+(?:into|for)\s+(?:research\s+)?(.+)?$', intent.strip())
        if ingest_match:
            workspace = self._resolve_workspace_from_hint(ingest_match.group(1))
            spec = ResearchWorkflowManager.load_workspace_spec(str(workspace), fallback_topic=workspace.name, raw_command=intent)
            return self._ingest_current_article(spec, context)

        file_ingest_match = re.search(r'(?i)^ingest\s+research\s+file\s+(.+?)\s+(?:at|into)\s+(.+)$', intent.strip())
        if file_ingest_match:
            raw_path = file_ingest_match.group(1).strip().strip('"')
            workspace = self._resolve_workspace_from_hint(file_ingest_match.group(2))
            spec = ResearchWorkflowManager.load_workspace_spec(str(workspace), fallback_topic=workspace.name, raw_command=intent)
            path = Path(raw_path)
            if not path.exists():
                return ActionResult(False, f"I could not find the research file {raw_path}.", target_app="files", metadata={"provider": self.name, "route": "research_file_missing"})
            try:
                content = hanabi_read_file(path)
            except Exception as exc:
                return ActionResult(False, f"Failed to parse {path.name}: {exc}", target_app="files", metadata={"provider": self.name, "route": "research_file_parse_failed"})
            digest = ResearchWorkflowManager.ingest_article(spec, path.resolve().as_uri(), path.stem, content, source_type="local document")
            pending = ResearchWorkflowManager.pending_source_count(spec.workspace_path)
            message = f"Ingested {path.name} into {digest.name}."
            if pending == 0:
                synthesized = ResearchWorkflowManager.synthesize_workspace(spec)
                message = f"{message} Queue complete, then synthesized into {synthesized.name}."
            return self.handled(
                message,
                target_app="files",
                user_visible_effects=[str(digest)],
                metadata={"background_safe": True, "workspace_path": spec.workspace_path, "route": "research_file_ingest"},
            )

        process_match = re.search(r'(?i)^process\s+next\s+research\s+source(?:\s+at\s+(.+))?$', intent.strip())
        if process_match:
            workspace = self._resolve_workspace_from_hint(process_match.group(1))
            spec = ResearchWorkflowManager.load_workspace_spec(str(workspace), fallback_topic=workspace.name, raw_command=intent)
            next_item = ResearchWorkflowManager.next_queued_source(spec.workspace_path)
            if not next_item:
                return self.handled(
                    "No queued research sources remain.",
                    target_app="files",
                    metadata={"background_safe": True, "workspace_path": spec.workspace_path, "route": "research_queue_empty"},
                )
            return self._ingest_queued_source(spec, context, next_item["url"])

        process_all_match = re.search(r'(?i)^process\s+all\s+queued\s+research\s+sources(?:\s+at\s+(.+))?$', intent.strip())
        if process_all_match:
            workspace = self._resolve_workspace_from_hint(process_all_match.group(1))
            spec = ResearchWorkflowManager.load_workspace_spec(str(workspace), fallback_topic=workspace.name, raw_command=intent)
            return self._process_all_queued_sources(spec, context)

        synth_match = re.search(r'(?i)^synthesize\s+research\s+workspace(?:\s+at\s+(.+))?$', intent.strip())
        if synth_match:
            workspace = self._resolve_workspace_from_hint(synth_match.group(1))
            spec = ResearchWorkflowManager.load_workspace_spec(str(workspace), fallback_topic=workspace.name, raw_command=intent)
            pending = ResearchWorkflowManager.pending_source_count(spec.workspace_path)
            if pending:
                return ActionResult(
                    False,
                    f"I still have {pending} queued research source(s) left to ingest before synthesis.",
                    target_app="files",
                    metadata={"provider": self.name, "route": "research_synthesis_blocked", "workspace_path": spec.workspace_path},
                )
            target = ResearchWorkflowManager.synthesize_workspace(spec)
            return self.handled(
                f"Synthesized the research workspace into {target.name}.",
                target_app="files",
                user_visible_effects=[str(target)],
                metadata={"background_safe": True, "workspace_path": spec.workspace_path, "route": "research_synthesis"},
            )

        return None

    def _resolve_workspace_from_hint(self, hint: Optional[str]) -> Path:
        if hint and hint.strip():
            return ResearchWorkflowManager.resolve_workspace(hint)
        latest = ResearchWorkflowManager.latest_workspace()
        if latest is not None:
            return latest
        return ResearchWorkflowManager.resolve_workspace("default-research")

    def _queue_visible_sources(self, spec: ResearchTaskSpec, context: ContextSnapshot, documents_only: bool = False) -> ActionResult:
        focused = WindowsActionSupport.focus_browser(self.name)
        if not focused.success:
            return focused
        captured = WindowsActionSupport.capture_foreground_document_text(self.name, "browser", "search results page")
        if not captured.success:
            return captured
        text_parts = [captured.metadata.get("captured_text", "").strip()]
        if context.ocr_text:
            text_parts.append(context.ocr_text.strip())
        if context.ui_hitboxes:
            hitbox_text = "\n".join(str(item.get("text", "")).strip() for item in context.ui_hitboxes if item.get("text"))
            if hitbox_text:
                text_parts.append(hitbox_text)
        page_text = "\n".join(part for part in text_parts if part)
        urls = self._extract_visible_urls(page_text, documents_only=documents_only)
        if not urls:
            return ActionResult(
                False,
                "I could not find visible source URLs on the current page to queue for research."
                if not documents_only
                else "I could not find visible document-style source URLs on the current page to queue for research.",
                target_app="browser",
                metadata={"provider": self.name, "route": "research_visible_queue_empty", "workspace_path": spec.workspace_path},
            )
        target = ResearchWorkflowManager.queue_sources(spec, urls)
        return self.handled(
            f"Queued {len(urls)} visible research {'document' if documents_only else 'source'}(s) from the current page.",
            target_app="files",
            user_visible_effects=[str(target)],
          metadata={"background_safe": True, "workspace_path": spec.workspace_path, "route": "research_visible_queue", "documents_only": documents_only},
        )

    def _extract_visible_urls(self, text: str, documents_only: bool = False) -> list[str]:
        candidates: list[str] = []
        seen = set()
        patterns = [
            r"https?://[^\s)\]>\"']+",
            r"\b(?:www\.)?[a-zA-Z0-9.-]+\.(?:gov|org|edu|com|net|int|eu)(?:/[^\s)\]>\"']*)?",
        ]
        for pattern in patterns:
            for match in re.findall(pattern, text):
                url = match.strip().strip('",.;:)]}>')
                if not url:
                    continue
                if not url.startswith(("http://", "https://")):
                    url = "https://" + url
                parsed = urlparse(url)
                host = (parsed.netloc or "").lower()
                if not host or any(token in host for token in self.SEARCH_ENGINE_HOSTS):
                    continue
                if url not in seen:
                    seen.add(url)
                    candidates.append(url)
        line_candidates = []
        for raw_line in text.splitlines():
            line = raw_line.strip()
            if not line or len(line) < 6:
                continue
            domain_match = re.search(r"\b([a-zA-Z0-9.-]+\.(?:gov|org|edu|com|net|int|eu))\b", line)
            if not domain_match:
                continue
            domain = domain_match.group(1).lower().strip(" .")
            if any(token in domain for token in self.SEARCH_ENGINE_HOSTS):
                continue
            path_match = re.search(r"\b/(?:[A-Za-z0-9._~:/?#\[\]@!$&'()*+,;=%-]+)", line)
            url = f"https://{domain}{path_match.group(0) if path_match else ''}"
            if url not in seen:
                seen.add(url)
                line_candidates.append(url)
        candidates.extend(line_candidates)
        if documents_only:
            candidates = [url for url in candidates if self._looks_like_document_url(url)]
        candidates = self._prioritize_visible_urls(candidates, documents_first=documents_only)
        return candidates[:12]

    def _prioritize_visible_urls(self, urls: list[str], documents_first: bool = False) -> list[str]:
        def score(url: str) -> tuple[int, float, int, str]:
            reliability = ResearchWorkflowManager.source_reliability(url)
            parsed = urlparse(url)
            path_depth = len([part for part in parsed.path.split("/") if part])
            document_bias = 0 if (documents_first and self._looks_like_document_url(url)) else 1
            return (document_bias, -float(reliability["score"]), -path_depth, url)

        deduped = []
        seen = set()
        for url in sorted(urls, key=score):
            if url not in seen:
                seen.add(url)
                deduped.append(url)
        return deduped

    def _looks_like_document_url(self, url: str) -> bool:
        lowered = url.lower()
        parsed = urlparse(lowered)
        if any(parsed.path.endswith(suffix) for suffix in self.DOCUMENT_SUFFIXES):
            return True
        if "filetype=pdf" in lowered or "format=pdf" in lowered:
            return True
        if any(token in lowered for token in ("/pdf", "/download", "download=", "attachment", "document")):
            return True
        return False

    def _download_research_document(self, spec: ResearchTaskSpec, url: str) -> tuple[Optional[Path], str]:
        workspace = Path(spec.workspace_path)
        downloads_dir = workspace / "downloads"
        downloads_dir.mkdir(parents=True, exist_ok=True)
        parsed = urlparse(url)
        name = Path(parsed.path).name or "downloaded-source"
        if "." not in name:
            name = f"{name}.pdf"
        target = downloads_dir / name
        stem = target.stem
        suffix = target.suffix
        counter = 2
        while target.exists():
            target = downloads_dir / f"{stem}-{counter}{suffix}"
            counter += 1
        try:
            request = urllib.request.Request(
                url,
                headers={
                    "User-Agent": (
                        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
                    )
                },
            )
            with urllib.request.urlopen(request, timeout=25) as response:
                content = response.read()
                content_type = (response.headers.get("Content-Type") or "").lower()
            if not content:
                return None, "empty download"
            if "text/html" in content_type and target.suffix.lower() not in {".html", ".htm"}:
                return None, "download resolved to html instead of a document"
            target.write_bytes(content)
            return target, ""
        except Exception as exc:
            return None, str(exc)

    def _process_all_queued_sources(self, spec: ResearchTaskSpec, context: ContextSnapshot) -> ActionResult:
        processed = 0
        digests: list[str] = []
        while True:
            next_item = ResearchWorkflowManager.next_queued_source(spec.workspace_path)
            if not next_item:
                break
            url = next_item["url"]
            ingested = self._ingest_queued_source(spec, context, url, allow_auto_synthesis=False)
            if not ingested.success:
                return ingested
            processed += 1
            if ingested.user_visible_effects:
                digests.extend(ingested.user_visible_effects[:1])
            WindowsActionSupport.sleep(0.45)

        pending = ResearchWorkflowManager.pending_source_count(spec.workspace_path)
        if pending:
            return ActionResult(
                False,
                f"I stopped with {pending} queued research source(s) still pending.",
                target_app="files",
                user_visible_effects=digests,
                metadata={"provider": self.name, "route": "research_queue_partial", "workspace_path": spec.workspace_path},
            )

        target = ResearchWorkflowManager.synthesize_workspace(spec)
        return self.handled(
            f"Processed {processed} research source(s) and synthesized the workspace into {target.name}.",
            target_app="files",
            user_visible_effects=digests + [str(target)],
            metadata={"background_safe": True, "workspace_path": spec.workspace_path, "route": "research_process_all"},
        )

    def _ingest_current_article(
        self,
        spec: ResearchTaskSpec,
        context: ContextSnapshot,
        url_hint: str = "",
        allow_auto_synthesis: bool = True,
    ) -> ActionResult:
        focused = WindowsActionSupport.focus_browser(self.name)
        if not focused.success:
            return focused
        captured_url = WindowsActionSupport.capture_browser_url(self.name)
        if not captured_url.success:
            return captured_url
        captured_text = WindowsActionSupport.capture_foreground_document_text(self.name, "browser", "browser article")
        if not captured_text.success:
            return captured_text
        url = url_hint or captured_url.metadata.get("captured_url", "").strip() or captured_url.followup_text.strip()
        article_text = captured_text.metadata.get("captured_text", "").strip()
        title = (context.window_title or urlparse(url).netloc or spec.topic).strip()
        digest = ResearchWorkflowManager.ingest_article(spec, url, title, article_text)
        pending = ResearchWorkflowManager.pending_source_count(spec.workspace_path)
        message = f"Ingested the current article into {digest.name}."
        if pending == 0 and allow_auto_synthesis:
            synthesized = ResearchWorkflowManager.synthesize_workspace(spec)
            message = f"{message} Queue complete, then synthesized into {synthesized.name}."
        return self.handled(
            message,
            target_app="files",
            user_visible_effects=[str(digest)],
            metadata={"background_safe": True, "workspace_path": spec.workspace_path, "route": "research_ingest_article", "pending_sources": pending},
        )

    def _ingest_queued_source(
        self,
        spec: ResearchTaskSpec,
        context: ContextSnapshot,
        url: str,
        allow_auto_synthesis: bool = True,
    ) -> ActionResult:
        ResearchWorkflowManager.mark_source_status(spec.workspace_path, url, "in_progress", "acquiring source")
        if self._looks_like_document_url(url):
            downloaded, error = self._download_research_document(spec, url)
            if downloaded is not None:
                try:
                    content = hanabi_read_file(downloaded)
                except Exception as exc:
                    ResearchWorkflowManager.mark_source_status(spec.workspace_path, url, "retry", f"parse failed: {exc}")
                    return ActionResult(
                        False,
                        f"Downloaded {downloaded.name} but could not parse it: {exc}",
                        target_app="files",
                        metadata={"provider": self.name, "route": "research_document_parse_failed", "workspace_path": spec.workspace_path},
                    )
                digest = ResearchWorkflowManager.ingest_article(
                    spec,
                    url,
                    downloaded.stem,
                    content,
                    source_type="downloaded document",
                )
                pending = ResearchWorkflowManager.pending_source_count(spec.workspace_path)
                message = f"Downloaded and ingested {downloaded.name} into {digest.name}."
                if pending == 0 and allow_auto_synthesis:
                    synthesized = ResearchWorkflowManager.synthesize_workspace(spec)
                    message = f"{message} Queue complete, then synthesized into {synthesized.name}."
                return self.handled(
                    message,
                    target_app="files",
                    user_visible_effects=[str(digest), str(downloaded)],
                    metadata={
                        "background_safe": True,
                        "workspace_path": spec.workspace_path,
                        "route": "research_document_download_ingest",
                        "pending_sources": pending,
                    },
                )
            ResearchWorkflowManager.mark_source_status(spec.workspace_path, url, "retry", f"download failed: {error or 'unknown'}")

        ResearchWorkflowManager.mark_source_status(spec.workspace_path, url, "in_progress", "opening in browser")
        opened = WindowsActionSupport.drive_browser_address_bar(url, self.name, f"Opened research URL {url}.")
        if not opened.success:
            ResearchWorkflowManager.mark_source_status(spec.workspace_path, url, "retry", "failed to open")
            return opened
        WindowsActionSupport.sleep(2.2)
        ingested = self._ingest_current_article(spec, context, url_hint=url, allow_auto_synthesis=allow_auto_synthesis)
        if not ingested.success:
            ResearchWorkflowManager.mark_source_status(spec.workspace_path, url, "retry", "ingestion failed")
        return ingested


class VolumeProvider(BaseActionProvider):
    name = "volume"
    controller = VolumeController()

    def try_execute(self, intent: str, normalized: str, context: ContextSnapshot) -> Optional[ActionResult]:
        delta_match = re.search(
            r"(?i)\b(?:increase|decrease|lower|raise|turn)\s+volume(?:\s+(?:up|down))?(?:\s+by)?\s+(\d{1,3})(?:\s*percent)?\b",
            intent,
        )
        if delta_match:
            amount = max(0, min(100, int(delta_match.group(1))))
            direction = -1 if any(token in normalized for token in ("decrease", "lower", "down")) else 1
            result = self.controller.change_percent(direction * amount)
            return ActionResult(
                result.ok,
                result.message,
                target_app="volume",
                metadata={"provider": self.name, "used_api": result.used_api},
            )

        set_match = re.search(r"(?i)\bset\s+volume\s+to\s+(\d{1,3})(?:\s*percent)?\b", intent)
        if set_match:
            target = max(0, min(100, int(set_match.group(1))))
            result = self.controller.set_percent(target)
            return ActionResult(
                result.ok,
                result.message,
                target_app="volume",
                metadata={"provider": self.name, "used_api": result.used_api},
            )

        if any(token in normalized for token in ("volume up", "turn up", "louder", "increase volume")):
            return WindowsActionSupport.press_key("volumeup", "volume", "Turned volume up.", self.name)
        if any(token in normalized for token in ("volume down", "quieter", "softer", "decrease volume")):
            return WindowsActionSupport.press_key("volumedown", "volume", "Turned volume down.", self.name)
        return None


class AppLaunchProvider(BaseActionProvider):
    name = "launcher"

    def try_execute(self, intent: str, normalized: str, context: ContextSnapshot) -> Optional[ActionResult]:
        if normalized.startswith("open research url ") or normalized.startswith("open and ingest research url "):
            return None
        match = re.search(r"(?i)^(?:open|launch|start)\s+(.+)$", intent.strip())
        if not match:
            return None
        target = match.group(1).strip().strip('"')
        maybe_path = Path(target)
        if maybe_path.exists():
            return None
        return WindowsActionSupport.launch_app(target)


class BackgroundWindowProvider(BaseActionProvider):
    name = "window_state"

    def try_execute(self, intent: str, normalized: str, context: ContextSnapshot) -> Optional[ActionResult]:
        if any(token in normalized for token in ("todo list", "to do list", "reminder", "reminders")):
            return None
        command_text = normalized or intent.strip().lower()
        patterns = [
            (r"(?i)^(?:minimize|minimise)\s+(.+)$", "minimize"),
            (r"(?i)^(?:restore|show)\s+(.+)$", "restore"),
            (r"(?i)^(?:hide)\s+(.+)$", "hide"),
            (r"(?i)^(?:maximize|maximise)\s+(.+)$", "maximize"),
        ]
        for pattern, state in patterns:
            match = re.search(pattern, command_text)
            if match:
                query = match.group(1).strip().strip('"')
                return WindowsActionSupport.set_window_state(query, state)
        return None


class AppFocusProvider(BaseActionProvider):
    name = "focus"

    def try_execute(self, intent: str, normalized: str, context: ContextSnapshot) -> Optional[ActionResult]:
        WindowsActionSupport.initialize_registry()
        match = re.search(r"(?i)\b(?:focus|switch to)\s+([a-z0-9 _-]+)$", intent.strip())
        if not match:
            return None
        app_name = match.group(1).strip().lower()
        if app_name in WindowsActionSupport.app_focus_names:
            return WindowsActionSupport.focus_named_window(WindowsActionSupport.app_focus_names[app_name], app_name, self.name)
        window_match = WindowsActionSupport.find_window_by_query(app_name)
        if window_match and WIN32_AVAILABLE:
            hwnd, title, exe = window_match
            try:
                win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
                win32gui.SetForegroundWindow(hwnd)
                return ActionResult(
                    True,
                    f"Focused {title}.",
                    focus_changed=True,
                    target_app=exe or app_name,
                    metadata={"provider": self.name},
                )
            except Exception:
                pass
        return ActionResult(
            False,
            f"I do not have a native focus adapter for {app_name} yet.",
            target_app=app_name,
            metadata={"provider": self.name},
        )


class ActionRouter:
    def __init__(self):
        self.providers = [
            BackgroundWindowProvider(),
            AppLaunchProvider(),
            VolumeProvider(),
            MediaActionProvider(),
            ResearchActionProvider(),
            BrowserActionProvider(),
            DesktopActionProvider(),
            ProductivityActionProvider(),
            FileActionProvider(),
            AppFocusProvider(),
        ]
        self._provider_by_name = {provider.name: provider for provider in self.providers}

    def apply_runtime_policy(self, provider_priority: list[str]):
        if not provider_priority:
            return
        ordered = []
        seen = set()
        for name in provider_priority:
            provider = self._provider_by_name.get(name)
            if provider and name not in seen:
                ordered.append(provider)
                seen.add(name)
        for provider in self.providers:
            if provider.name not in seen:
                ordered.append(provider)
                seen.add(provider.name)
        self.providers = ordered

    @staticmethod
    def requires_ocr(intent: str) -> bool:
        normalized = _canonicalize_command(intent)
        if any(token in normalized for token in ("ocr status", "screen text status", "screen vision status", "read visible text", "read screen text", "what text is on screen")):
            return True
        if RESEARCH_WORKFLOWS_ENABLED and any(token in normalized for token in ("queue visible research sources", "queue visible research documents", "process all queued research sources", "process next research source")):
            return True
        if re.search(r"(?i)^(?:find|locate)\s+.+?\s+(?:on screen|on the screen)$", intent.strip()):
            return True
        if re.search(r"(?i)^(?:click|press)\s+.+?\s+(?:on screen|on the screen)$", intent.strip()):
            return True
        if re.search(r"(?i)^(?:copy|save)\s+.+?\s+(?:from screen|from the screen)$", intent.strip()):
            return True
        if any(trigger in normalized for trigger in ("make it a note", "make this a note", "save this as a note", "turn this into a note", "copy this and make it a note")):
            return True
        return False

    def execute(self, intent: str, context: ContextSnapshot) -> ActionResult:
        normalized = _canonicalize_command(intent)
        for provider in self.providers:
            result = provider.try_execute(intent, normalized, context)
            if result is not None:
                return result
        return ActionResult(
            False,
            "I do not have an execution path for that command yet.",
            metadata={"route": "unhandled", "provider": "none"},
        )
