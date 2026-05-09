"""
Scheduled reinforcement artifacts and heuristic policy updates for Alice.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Dict, List

from config import DATA_DIR
from feedback_manager import FeedbackEntry, FeedbackManager


FEEDBACK_DIR = DATA_DIR / "feedback"
FEEDBACK_DIR.mkdir(exist_ok=True)
POLICY_PATH = FEEDBACK_DIR / "reinforce_policy.md"
RUN_HISTORY_PATH = FEEDBACK_DIR / "reinforce_runs.md"

DEFAULT_PROVIDER_PRIORITY = [
    "window_state",
    "launcher",
    "volume",
    "media",
    "browser",
    "desktop",
    "productivity",
    "files",
    "focus",
]


@dataclass
class ReinforcementPolicy:
    updated_at: str = ""
    long_command_threshold: int = 100
    split_connectors: bool = True
    decompose_research_tasks: bool = True
    prefer_existing_windows: bool = True
    provider_priority: List[str] = field(default_factory=lambda: list(DEFAULT_PROVIDER_PRIORITY))
    notes: List[str] = field(default_factory=list)


class ReinforcementManager:
    def __init__(self, feedback_manager: FeedbackManager | None = None):
        self.feedback_manager = feedback_manager or FeedbackManager()
        self._ensure_policy_file()
        self._ensure_run_history_file()

    def get_pending_summary(self) -> Dict[str, object]:
        count = self.feedback_manager.pending_count()
        return {
            "pending_count": count,
            "estimated_seconds": max(0, count * 4),
            "policy": self.load_policy(),
        }

    def load_policy(self) -> ReinforcementPolicy:
        text = POLICY_PATH.read_text(encoding="utf-8")
        policy = ReinforcementPolicy()

        line_patterns = {
            "updated_at": r"- Updated:\s*(.+)",
            "long_command_threshold": r"- Long command threshold:\s*(\d+)",
            "split_connectors": r"- Split connectors:\s*(yes|no)",
            "decompose_research_tasks": r"- Decompose research tasks:\s*(yes|no)",
            "prefer_existing_windows": r"- Prefer existing windows:\s*(yes|no)",
            "provider_priority": r"- Provider priority:\s*(.+)",
        }

        for field_name, pattern in line_patterns.items():
            match = re.search(pattern, text)
            if not match:
                continue
            value = match.group(1).strip()
            if field_name == "long_command_threshold":
                policy.long_command_threshold = int(value)
            elif field_name in {"split_connectors", "decompose_research_tasks", "prefer_existing_windows"}:
                setattr(policy, field_name, value.lower() == "yes")
            elif field_name == "provider_priority":
                policy.provider_priority = [item.strip() for item in value.split(",") if item.strip()]
            else:
                setattr(policy, field_name, value)

        notes_match = re.search(r"## Notes\s+([\s\S]+)$", text)
        if notes_match:
            notes = []
            for line in notes_match.group(1).splitlines():
                stripped = line.strip()
                if stripped.startswith("- "):
                    notes.append(stripped[2:])
            policy.notes = notes

        if not policy.provider_priority:
            policy.provider_priority = list(DEFAULT_PROVIDER_PRIORITY)
        return policy

    def process_pending_feedback(self) -> Dict[str, object]:
        entries = self.feedback_manager.pending_entries()
        if not entries:
            return {
                "processed": 0,
                "estimated_seconds": 0,
                "message": "No pending reinforcement feedback to process.",
                "policy": self.load_policy(),
            }

        policy = self._derive_policy(entries)
        self._write_policy(policy)
        self._append_run_history(entries, policy)
        self.feedback_manager.clear()
        return {
            "processed": len(entries),
            "estimated_seconds": max(1, len(entries) * 4),
            "message": f"Processed {len(entries)} feedback item(s) into Alice's local policy.",
            "policy": policy,
        }

    def _derive_policy(self, entries: List[FeedbackEntry]) -> ReinforcementPolicy:
        reward_weight = {"good": 2, "partial": 1, "bad": -2}
        provider_scores = {name: 0 for name in DEFAULT_PROVIDER_PRIORITY}
        provider_seen = {name: 0 for name in DEFAULT_PROVIDER_PRIORITY}

        long_negative = 0
        long_positive = 0
        connector_negative = 0
        research_negative = 0
        notes: List[str] = []

        for entry in entries:
            weight = reward_weight.get(entry.reward, 0)
            normalized = entry.command.lower()
            providers = self._extract_strategy_values(entry.strategy, "providers")
            routes = self._extract_strategy_values(entry.strategy, "routes")
            explicit_steps = self._extract_strategy_int(entry.strategy, "steps")

            for provider in providers:
                provider_scores.setdefault(provider, 0)
                provider_seen[provider] = provider_seen.get(provider, 0) + 1
                provider_scores[provider] += weight

            is_long = len(entry.command) >= 100
            has_connectors = any(token in normalized for token in (" and then ", " then ", " and make ", " and create ", " and save "))
            is_research = any(token in normalized for token in ("article", "articles", "document", "documents", "research", "structured"))

            if is_long:
                if weight <= 0:
                    long_negative += 1
                else:
                    long_positive += 1
            if has_connectors and weight <= 0 and explicit_steps <= 1:
                connector_negative += 1
            if is_research and weight <= 0:
                research_negative += 1

            if "existing_browser" in routes and weight > 0:
                notes.append("Existing browser routing continues to pay off.")
            if "window_title_match" in routes and weight > 0:
                notes.append("Window-title matching is earning positive feedback for browser targeting.")
            if "llm" in routes and weight < 0:
                notes.append("Fallback reasoning is underperforming on some commands; direct tooling should keep expanding.")

        priority = sorted(
            provider_scores,
            key=lambda name: (provider_scores.get(name, 0), provider_seen.get(name, 0), -DEFAULT_PROVIDER_PRIORITY.index(name) if name in DEFAULT_PROVIDER_PRIORITY else 0),
            reverse=True,
        )
        ordered_priority = []
        for name in priority + DEFAULT_PROVIDER_PRIORITY:
            if name not in ordered_priority:
                ordered_priority.append(name)

        long_threshold = 100
        if long_negative > long_positive:
            long_threshold = 80
            notes.append("Long background tasks should be decomposed earlier instead of being treated as one shot.")

        split_connectors = connector_negative > 0
        if split_connectors:
            notes.append("Commands that braid multiple intents together should split at connective phrases before execution.")

        decompose_research_tasks = True
        if research_negative > 0:
            notes.append("Research-style requests should break into search, collect, and structure stages.")

        if not notes:
            notes.append("Current reinforcement run preserved the existing heuristics with only a refreshed provider ranking.")

        deduped_notes = []
        for note in notes:
            if note not in deduped_notes:
                deduped_notes.append(note)

        return ReinforcementPolicy(
            updated_at=datetime.now().isoformat(timespec="seconds"),
            long_command_threshold=long_threshold,
            split_connectors=split_connectors,
            decompose_research_tasks=decompose_research_tasks,
            prefer_existing_windows=True,
            provider_priority=ordered_priority,
            notes=deduped_notes[:8],
        )

    def _write_policy(self, policy: ReinforcementPolicy):
        lines = [
            "# Alice Reinforcement Policy",
            "",
            "This file is refreshed by scheduled reinforcement passes.",
            "",
            f"- Updated: {policy.updated_at or datetime.now().isoformat(timespec='seconds')}",
            f"- Long command threshold: {policy.long_command_threshold}",
            f"- Split connectors: {'yes' if policy.split_connectors else 'no'}",
            f"- Decompose research tasks: {'yes' if policy.decompose_research_tasks else 'no'}",
            f"- Prefer existing windows: {'yes' if policy.prefer_existing_windows else 'no'}",
            f"- Provider priority: {', '.join(policy.provider_priority)}",
            "",
            "## Notes",
        ]
        if policy.notes:
            for note in policy.notes:
                lines.append(f"- {note}")
        else:
            lines.append("- None")
        lines.append("")
        POLICY_PATH.write_text("\n".join(lines), encoding="utf-8")

    def _append_run_history(self, entries: List[FeedbackEntry], policy: ReinforcementPolicy):
        text = RUN_HISTORY_PATH.read_text(encoding="utf-8").rstrip()
        processed = len(entries)
        reward_counts: Dict[str, int] = {"good": 0, "partial": 0, "bad": 0}
        for entry in entries:
            reward_counts[entry.reward] = reward_counts.get(entry.reward, 0) + 1
        block = [
            "## Reinforcement Run",
            f"- Time: {datetime.now().isoformat(timespec='seconds')}",
            f"- Processed: {processed}",
            f"- Good: {reward_counts.get('good', 0)}",
            f"- Partial: {reward_counts.get('partial', 0)}",
            f"- Bad: {reward_counts.get('bad', 0)}",
            f"- Provider priority: {', '.join(policy.provider_priority)}",
            "",
            "### Notes",
        ]
        for note in policy.notes:
            block.append(f"- {note}")
        if not policy.notes:
            block.append("- None")
        payload = text + ("\n\n" if text else "") + "\n".join(block) + "\n"
        RUN_HISTORY_PATH.write_text(payload, encoding="utf-8")

    def _ensure_policy_file(self):
        if not POLICY_PATH.exists():
            self._write_policy(ReinforcementPolicy(updated_at=datetime.now().isoformat(timespec="seconds")))

    def _ensure_run_history_file(self):
        if not RUN_HISTORY_PATH.exists():
            RUN_HISTORY_PATH.write_text(
                "# Alice Reinforcement Runs\n\nHistorical summaries of scheduled reinforcement passes.\n",
                encoding="utf-8",
            )

    @staticmethod
    def _extract_strategy_values(strategy: str, key: str) -> List[str]:
        match = re.search(rf"{re.escape(key)}=([^\n]+)", strategy)
        if not match:
            return []
        value = match.group(1).strip()
        if value.lower() in {"", "none"}:
            return []
        return [item.strip() for item in value.split(",") if item.strip()]

    @staticmethod
    def _extract_strategy_int(strategy: str, key: str) -> int:
        match = re.search(rf"{re.escape(key)}=(\d+)", strategy)
        if not match:
            return 0
        return int(match.group(1))
