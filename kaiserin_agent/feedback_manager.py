"""
Markdown-backed human feedback queue for Alice.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import List

from config import DATA_DIR


FEEDBACK_DIR = DATA_DIR / "feedback"
FEEDBACK_DIR.mkdir(exist_ok=True)
FEEDBACK_QUEUE = FEEDBACK_DIR / "reinforce_queue.md"


@dataclass
class FeedbackEntry:
    task_id: str
    command: str
    result: str
    reward: str
    strategy: str
    note: str
    source: str
    timestamp: str


class FeedbackManager:
    def __init__(self, path: Path = FEEDBACK_QUEUE):
        self.path = path
        self._ensure_queue_file()

    def record(
        self,
        task_id: str,
        command: str,
        result: str,
        reward: str,
        strategy: str = "",
        note: str = "",
        source: str = "",
    ) -> FeedbackEntry:
        entry = FeedbackEntry(
            task_id=task_id,
            command=command.strip(),
            result=result.strip(),
            reward=reward.strip().lower(),
            strategy=strategy.strip(),
            note=note.strip(),
            source=source.strip(),
            timestamp=datetime.now().isoformat(timespec="seconds"),
        )
        block = self._format_entry(entry)
        existing = self.path.read_text(encoding="utf-8").rstrip()
        if existing.endswith("- None"):
            existing = existing[:-6].rstrip()
        payload = existing + ("\n\n" if existing else "") + block + "\n"
        self.path.write_text(payload, encoding="utf-8")
        return entry

    def pending_entries(self) -> List[FeedbackEntry]:
        text = self.path.read_text(encoding="utf-8")
        entries: List[FeedbackEntry] = []
        raw_blocks = [chunk.strip() for chunk in text.split("\n## Feedback Entry") if chunk.strip()]
        for chunk in raw_blocks:
            lines = [line.strip() for line in chunk.splitlines() if line.strip()]
            data = {
                "task_id": "",
                "command": "",
                "result": "",
                "reward": "",
                "strategy": "",
                "note": "",
                "source": "",
                "timestamp": "",
            }
            for line in lines:
                if line.startswith("- Task:"):
                    data["task_id"] = line.split(":", 1)[1].strip()
                elif line.startswith("- Source:"):
                    data["source"] = line.split(":", 1)[1].strip()
                elif line.startswith("- Reward:"):
                    data["reward"] = line.split(":", 1)[1].strip()
                elif line.startswith("- Time:"):
                    data["timestamp"] = line.split(":", 1)[1].strip()
                elif line.startswith("### Command"):
                    data["command"] = self._extract_section(lines, "### Command")
                elif line.startswith("### Result"):
                    data["result"] = self._extract_section(lines, "### Result")
                elif line.startswith("### Strategy"):
                    data["strategy"] = self._extract_section(lines, "### Strategy")
                elif line.startswith("### Note"):
                    data["note"] = self._extract_section(lines, "### Note")
            if data["task_id"]:
                entries.append(FeedbackEntry(**data))
        return entries

    def pending_count(self) -> int:
        return len(self.pending_entries())

    def clear(self):
        self.path.write_text(
            "# Alice Reinforcement Queue\n\nPending feedback for scheduled reinforcement runs.\n\n- None\n",
            encoding="utf-8",
        )

    def _ensure_queue_file(self):
        if not self.path.exists():
            self.clear()

    @staticmethod
    def _format_entry(entry: FeedbackEntry) -> str:
        note_text = entry.note or "(none)"
        strategy_text = entry.strategy or "(none)"
        return (
            "## Feedback Entry\n"
            f"- Task: {entry.task_id}\n"
            f"- Source: {entry.source or 'unknown'}\n"
            f"- Reward: {entry.reward}\n"
            f"- Time: {entry.timestamp}\n\n"
            "### Command\n"
            f"{entry.command}\n\n"
            "### Result\n"
            f"{entry.result}\n\n"
            "### Strategy\n"
            f"{strategy_text}\n\n"
            "### Note\n"
            f"{note_text}"
        )

    @staticmethod
    def _extract_section(lines: List[str], heading: str) -> str:
        try:
            index = lines.index(heading)
        except ValueError:
            return ""
        captured: List[str] = []
        for line in lines[index + 1 :]:
            if line.startswith("### "):
                break
            if line.startswith("- ") and ":" in line:
                break
            captured.append(line)
        return "\n".join(captured).strip()
