"""
Local discovery helpers for apps, windows, and files.
"""

from __future__ import annotations

import difflib
import os
import shutil
from pathlib import Path
from typing import Iterable, List, Optional

import psutil

from config import FILE_SEARCH_ROOTS

try:
    import win32gui
    import win32process

    WIN32_AVAILABLE = True
except ImportError:
    WIN32_AVAILABLE = False


LOCAL_APPDATA = Path(os.environ.get("LOCALAPPDATA", ""))
PROGRAM_FILES = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
PROGRAM_FILES_X86 = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
HOME = Path.home()
APPDATA = Path(os.environ.get("APPDATA", ""))
PROGRAMDATA = Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData"))


def existing_path(*candidates: str):
    for candidate in candidates:
        if not candidate:
            continue
        path = Path(os.path.expandvars(candidate))
        if path.exists():
            return str(path)
    return None


def command_or_fallback(*names: str):
    for name in names:
        resolved = shutil.which(name)
        if resolved:
            return resolved
    return names[0] if names else None


def curated_app_registry():
    spotify_shortcut = existing_path(
        str(APPDATA / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Spotify.lnk"),
        str(PROGRAMDATA / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Spotify.lnk"),
    )
    return {
        "spotify": spotify_shortcut or "spotify:",
        "browser": existing_path(
            str(LOCAL_APPDATA / "Programs" / "Opera GX" / "opera.exe"),
            str(PROGRAM_FILES / "Opera GX" / "opera.exe"),
            str(PROGRAM_FILES_X86 / "Opera GX" / "opera.exe"),
            shutil.which("msedge.exe") or "",
            shutil.which("chrome.exe") or "",
            shutil.which("firefox.exe") or "",
        ),
        "opera": existing_path(
            str(LOCAL_APPDATA / "Programs" / "Opera GX" / "opera.exe"),
            str(PROGRAM_FILES / "Opera GX" / "opera.exe"),
            str(PROGRAM_FILES_X86 / "Opera GX" / "opera.exe"),
        ),
        "opera gx": existing_path(
            str(LOCAL_APPDATA / "Programs" / "Opera GX" / "opera.exe"),
            str(PROGRAM_FILES / "Opera GX" / "opera.exe"),
            str(PROGRAM_FILES_X86 / "Opera GX" / "opera.exe"),
        ),
        "chrome": shutil.which("chrome.exe"),
        "edge": shutil.which("msedge.exe"),
        "firefox": shutil.which("firefox.exe"),
        "word": command_or_fallback("winword.exe"),
        "notepad": r"C:\Windows\System32\notepad.exe",
        "calculator": "ms-calculator:",
        "calc": "ms-calculator:",
        "settings": "ms-settings:",
        "explorer": r"C:\Windows\explorer.exe",
        "file explorer": r"C:\Windows\explorer.exe",
        "files": r"C:\Windows\explorer.exe",
        "terminal": command_or_fallback("wt.exe", "powershell.exe"),
        "powershell": command_or_fallback("powershell.exe"),
        "paint": command_or_fallback("mspaint.exe"),
        "task manager": command_or_fallback("taskmgr.exe"),
        "claude": "claude:",
        "chatgpt": "chatgpt:",
    }


def normalize_name(value: str) -> str:
    return value.lower().replace(".exe", "").strip()


def search_start_menu_apps(query: str, limit: int = 20) -> List[dict]:
    query_lower = normalize_name(query)
    search_paths = [
        Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start" / "Programs",
        Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData")) / "Microsoft" / "Windows" / "Start" / "Programs",
    ]
    results = []
    for search_dir in search_paths:
        if not search_dir.exists():
            continue
        for lnk in search_dir.rglob("*.lnk"):
            name = normalize_name(lnk.stem)
            if query_lower in name:
                score = 1.0 if query_lower == name else 0.7
                results.append({"name": lnk.stem, "path": str(lnk), "source": "start_menu", "score": score})
    results.sort(key=lambda item: item["score"], reverse=True)
    deduped = []
    seen = set()
    for item in results:
        key = (normalize_name(item["name"]), item["path"])
        if key not in seen:
            seen.add(key)
            deduped.append(item)
    return deduped[:limit]


def search_running_apps(query: str, limit: int = 10) -> List[dict]:
    query_lower = normalize_name(query)
    results = []
    for proc in psutil.process_iter(["name", "pid"]):
        try:
            name = normalize_name(proc.info["name"] or "")
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
        if not name:
            continue
        if query_lower == name or query_lower in name:
            score = 1.0 if query_lower == name else 0.72
            results.append({"name": proc.info["name"], "pid": proc.info["pid"], "source": "running_process", "score": score})
    return results[:limit]


def search_windows(query: str, limit: int = 10) -> List[dict]:
    if not WIN32_AVAILABLE:
        return []
    query_lower = query.lower().strip()
    results = []

    def callback(hwnd, _):
        if not win32gui.IsWindowVisible(hwnd):
            return
        title = win32gui.GetWindowText(hwnd)
        if not title:
            return
        try:
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            exe = psutil.Process(pid).name()
        except Exception:
            pid = 0
            exe = ""
        haystack = f"{title} {exe}".lower()
        if query_lower in haystack:
            score = 0.95 if query_lower in title.lower() else 0.75
            results.append({"title": title, "process": exe, "pid": pid, "hwnd": hwnd, "source": "window", "score": score})

    try:
        win32gui.EnumWindows(callback, None)
    except Exception:
        return []
    results.sort(key=lambda item: item["score"], reverse=True)
    return results[:limit]


def resolve_app_candidates(query: str, limit: int = 10) -> List[dict]:
    registry = curated_app_registry()
    query_lower = normalize_name(query)
    results: List[dict] = []
    if query_lower in registry:
        results.append({"name": query_lower, "path": registry[query_lower], "source": "registry", "score": 1.0})
    else:
        for key, path in registry.items():
            if query_lower in normalize_name(key):
                results.append({"name": key, "path": path, "source": "registry", "score": 0.8})

    results.extend(search_running_apps(query, limit=limit))
    results.extend(search_windows(query, limit=limit))
    results.extend(search_start_menu_apps(query, limit=limit))

    results.sort(key=lambda item: item.get("score", 0.0), reverse=True)
    deduped = []
    seen = set()
    for item in results:
        key = (
            normalize_name(item.get("name") or item.get("title") or item.get("process") or ""),
            item.get("path") or item.get("pid") or item.get("hwnd"),
        )
        if key not in seen:
            seen.add(key)
            deduped.append(item)
    return deduped[:limit]


def common_file_roots(workspace_root: Optional[Path] = None) -> List[Path]:
    roots = []
    for root in FILE_SEARCH_ROOTS:
        path = Path(root).expanduser()
        if path.exists():
            roots.append(path)
    for path in [
        HOME / "OneDrive" / "Desktop",
        HOME / "Desktop",
        HOME / "Documents",
        HOME / "Downloads",
    ]:
        if path.exists():
            roots.append(path)
    if workspace_root and workspace_root.exists():
        roots.append(workspace_root)

    deduped = []
    seen = set()
    for root in roots:
        root_key = str(root.resolve())
        if root_key not in seen:
            seen.add(root_key)
            deduped.append(root)
    return deduped


def score_file_match(query: str, candidate_name: str) -> float:
    query_lower = query.lower().strip()
    candidate_lower = candidate_name.lower().strip()
    if query_lower == candidate_lower:
        return 1.0
    if query_lower == Path(candidate_lower).stem:
        return 0.97
    if query_lower in candidate_lower:
        return 0.85
    if query_lower in Path(candidate_lower).stem:
        return 0.8
    return difflib.SequenceMatcher(None, query_lower, Path(candidate_lower).stem).ratio()


def search_files(query: str, roots: Iterable[Path], limit: int = 20, max_per_root: int = 5000) -> List[dict]:
    query = query.strip().strip('"')
    if not query:
        return []
    maybe_path = Path(query)
    if maybe_path.exists():
        return [{"name": maybe_path.name, "path": str(maybe_path), "source": "explicit_path", "score": 1.0}]

    results: List[dict] = []
    for root in roots:
        seen_files = 0
        try:
            for dirpath, _, filenames in os.walk(root):
                for filename in filenames:
                    seen_files += 1
                    if seen_files > max_per_root:
                        break
                    score = score_file_match(query, filename)
                    if score >= 0.72:
                        full_path = str(Path(dirpath) / filename)
                        results.append({"name": filename, "path": full_path, "source": str(root), "score": score})
                if seen_files > max_per_root:
                    break
        except Exception:
            continue

    results.sort(key=lambda item: item["score"], reverse=True)
    deduped = []
    seen = set()
    for item in results:
        key = item["path"].lower()
        if key not in seen:
            seen.add(key)
            deduped.append(item)
    return deduped[:limit]
