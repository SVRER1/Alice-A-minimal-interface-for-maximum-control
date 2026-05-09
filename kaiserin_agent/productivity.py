"""
Local background productivity helpers for reminders, todos, and simple text files.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional

from config import DATA_DIR


PRODUCTIVITY_DIR = DATA_DIR / "productivity"
PRODUCTIVITY_DIR.mkdir(exist_ok=True)
REMINDERS_PATH = PRODUCTIVITY_DIR / "reminders.json"
TODOS_PATH = PRODUCTIVITY_DIR / "todos.json"
NOTES_DIR = PRODUCTIVITY_DIR / "notes"
NOTES_DIR.mkdir(exist_ok=True)
HANABI_ROOT = Path.home() / "OneDrive" / "Desktop" / "New Folder"
HANABI_NOTES_DIR = HANABI_ROOT / "data" / "notes"
HANABI_NOTE_META_DIR = HANABI_ROOT / "data" / "note_meta"


def _load_json(path: Path, default):
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _save_json(path: Path, payload):
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9._ -]+", "", value).strip().lower()
    slug = re.sub(r"\s+", "-", slug)
    return slug or "untitled"


def parse_reminder(text: str) -> Optional[dict]:
    cleaned = text.lower().strip()
    for prefix in ("remind me to", "remind me", "set reminder", "set a reminder", "reminder"):
        if cleaned.startswith(prefix):
            cleaned = cleaned[len(prefix):].strip()
            break

    fire_at = None
    label = cleaned
    now = datetime.now()

    match = re.search(r"\bin\s+(\d+)\s*(minute|minutes|min|hour|hours|hr|day|days)\b", cleaned)
    if match:
        amount = int(match.group(1))
        unit = match.group(2)
        if unit.startswith(("hour", "hr")):
            fire_at = now + timedelta(hours=amount)
        elif unit.startswith("day"):
            fire_at = now + timedelta(days=amount)
        else:
            fire_at = now + timedelta(minutes=amount)
        label = cleaned[: match.start()].strip(" ,.-")

    if not fire_at:
        match = re.search(r"\b(?:at|for)\s+(\d{1,2}):(\d{2})(?:\s*(am|pm))?\b", cleaned)
        if match:
            hour = int(match.group(1))
            minute = int(match.group(2))
            meridiem = match.group(3)
            if meridiem:
                if meridiem == "pm" and hour != 12:
                    hour += 12
                elif meridiem == "am" and hour == 12:
                    hour = 0
            fire_at = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
            if fire_at < now:
                fire_at += timedelta(days=1)
            label = cleaned[: match.start()].strip(" ,.-")

    if not fire_at:
        match = re.search(r"\b(?:tomorrow)\s+at\s+(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\b", cleaned)
        if match:
            hour = int(match.group(1))
            minute = int(match.group(2) or 0)
            meridiem = match.group(3)
            if meridiem:
                if meridiem == "pm" and hour != 12:
                    hour += 12
                elif meridiem == "am" and hour == 12:
                    hour = 0
            tomorrow = now + timedelta(days=1)
            fire_at = tomorrow.replace(hour=hour, minute=minute, second=0, microsecond=0)
            label = re.sub(r"\btomorrow\s+at\s+\d{1,2}(?::\d{2})?\s*(?:am|pm)?\b", "", cleaned).strip(" ,.-")

    if not fire_at or not label:
        return None

    return {"label": label.strip(), "fire_at": fire_at}


@dataclass
class ReminderItem:
    id: str
    label: str
    fire_at: str
    fired: bool = False


class ProductivityManager:
    def __init__(self):
        self._reminders: List[dict] = _load_json(REMINDERS_PATH, [])
        self._todos: Dict[str, List[dict]] = _load_json(TODOS_PATH, {"personal": []})

    def add_reminder(self, raw_text: str) -> Optional[dict]:
        parsed = parse_reminder(raw_text)
        if not parsed:
            return None
        item = {
            "id": f"rem-{int(datetime.now().timestamp() * 1000)}",
            "label": parsed["label"],
            "fire_at": parsed["fire_at"].isoformat(),
            "fired": False,
        }
        self._reminders.append(item)
        _save_json(REMINDERS_PATH, self._reminders)
        return item

    def list_reminders(self) -> List[dict]:
        active = [item for item in self._reminders if not item.get("fired")]
        active.sort(key=lambda item: item.get("fire_at", ""))
        return active

    def pop_due_reminders(self) -> List[dict]:
        now = datetime.now()
        due = []
        changed = False
        for item in self._reminders:
            if item.get("fired"):
                continue
            try:
                fire_at = datetime.fromisoformat(item["fire_at"])
            except Exception:
                continue
            if fire_at <= now:
                item["fired"] = True
                due.append(item)
                changed = True
        if changed:
            _save_json(REMINDERS_PATH, self._reminders)
        return due

    def create_todo_list(self, name: str) -> str:
        key = _slugify(name)
        self._todos.setdefault(key, [])
        _save_json(TODOS_PATH, self._todos)
        return key

    def add_todo(self, item_text: str, list_name: str = "personal") -> dict:
        key = _slugify(list_name)
        self._todos.setdefault(key, [])
        item = {
            "id": f"todo-{int(datetime.now().timestamp() * 1000)}",
            "text": item_text.strip(),
            "done": False,
            "created_at": datetime.now().isoformat(),
        }
        self._todos[key].append(item)
        _save_json(TODOS_PATH, self._todos)
        return {"list": key, "item": item}

    def list_todos(self, list_name: str = "personal") -> List[dict]:
        return list(self._todos.get(_slugify(list_name), []))

    def create_text_file(self, title: str, content: str = "", extension: str = ".txt") -> Path:
        ext = extension if extension.startswith(".") else f".{extension}"
        base = _slugify(title)
        target_dir = self._resolve_target_dir(ext)
        target = target_dir / f"{base}{ext}"
        index = 2
        while target.exists():
            target = target_dir / f"{base}-{index}{ext}"
            index += 1
        target.write_text(content, encoding="utf-8")
        if ext == ".md":
            self._write_hanabi_note_meta(target, title=title)
        return target

    @staticmethod
    def _resolve_target_dir(extension: str) -> Path:
        if extension == ".md" and HANABI_NOTES_DIR.exists() and HANABI_NOTE_META_DIR.exists():
            HANABI_NOTES_DIR.mkdir(exist_ok=True)
            HANABI_NOTE_META_DIR.mkdir(exist_ok=True)
            return HANABI_NOTES_DIR
        NOTES_DIR.mkdir(exist_ok=True)
        return NOTES_DIR

    @staticmethod
    def _write_hanabi_note_meta(target: Path, title: str):
        if target.parent != HANABI_NOTES_DIR or not HANABI_NOTE_META_DIR.exists():
            return
        meta_path = HANABI_NOTE_META_DIR / f"{target.stem}.json"
        now = datetime.now().isoformat()
        payload = {
            "title": title.strip() or target.stem.replace("-", " "),
            "created_at": now,
            "tags": [],
            "domains": [],
            "backlinks": [],
            "citations": [],
            "sources": [],
            "updated_at": now,
        }
        meta_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
