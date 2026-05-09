"""
Lightweight markdown-backed task orchestration for Alice.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
import re
from threading import RLock
from typing import List, Optional

from config import DATA_DIR, RESEARCH_WORKFLOWS_ENABLED
from research_workflow import ResearchTaskSpec, ResearchWorkflowManager
from reinforcement_manager import ReinforcementManager, ReinforcementPolicy


TASK_LEDGER_PATH = DATA_DIR / "alice_tasks.md"


@dataclass
class TaskItem:
    id: str
    raw_command: str
    source: str
    steps: List[str]
    done_steps: List[bool] = field(default_factory=list)
    created_at: str = ""
    started_at: str = ""
    status: str = "queued"
    wants_feedback: bool = False
    task_kind: str = "generic"
    metadata: dict = field(default_factory=dict)
    failed_step_index: int = -1
    last_error: str = ""
    last_attempts: int = 0

    def __post_init__(self):
        if not self.done_steps:
            self.done_steps = [False for _ in self.steps]
        if not self.created_at:
            self.created_at = datetime.now().isoformat(timespec="seconds")

    @property
    def pending_count(self) -> int:
        return sum(1 for done in self.done_steps if not done)

    def mark_step_done(self, index: int):
        if 0 <= index < len(self.done_steps):
            self.done_steps[index] = True

    @property
    def next_pending_index(self) -> int:
        for index, done in enumerate(self.done_steps):
            if not done:
                return index
        return len(self.done_steps)


class TaskOrchestrator:
    def __init__(self, ledger_path: Path = TASK_LEDGER_PATH):
        self.ledger_path = ledger_path
        self.lock = RLock()
        self.active_task: Optional[TaskItem] = None
        self.queued_tasks: List[TaskItem] = []
        self.failed_tasks: List[TaskItem] = []
        self.counter = 1
        self.reinforcement = ReinforcementManager()
        self._write_ledger()

    def submit(self, raw_command: str, source: str = "typed") -> TaskItem:
        command = raw_command.strip()
        policy = self.reinforcement.load_policy()
        steps, task_kind, metadata = self._build_steps_for_command(command, policy)
        with self.lock:
            task = TaskItem(
                id=f"T-{self.counter:03d}",
                raw_command=command,
                source=source,
                steps=steps,
                wants_feedback=self._should_request_feedback(command, steps),
                task_kind=task_kind,
                metadata=metadata,
            )
            self.counter += 1
            self.queued_tasks.append(task)
            self._write_ledger()
            return task

    def _build_steps_for_command(self, command: str, policy: ReinforcementPolicy) -> tuple[List[str], str, dict]:
        explicit_parts = [part.strip() for part in command.split(";") if part.strip()]
        if len(explicit_parts) > 1:
            all_steps: List[str] = []
            research_workspaces = []
            primary_metadata = {}
            saw_research = False
            for part in explicit_parts:
                research_spec = ResearchWorkflowManager.parse(part) if RESEARCH_WORKFLOWS_ENABLED else None
                if research_spec is not None:
                    ResearchWorkflowManager.initialize_workspace(research_spec)
                    all_steps.extend(ResearchWorkflowManager.build_execution_steps(research_spec))
                    saw_research = True
                    research_workspaces.append(research_spec.workspace_path)
                    if not primary_metadata:
                        primary_metadata = {
                            "workspace_path": research_spec.workspace_path,
                            "topic": research_spec.topic,
                            "source_limit": research_spec.source_limit,
                            "output_format": research_spec.output_format,
                            "aspects": list(research_spec.aspects),
                            "source_urls": list(research_spec.source_urls),
                        }
                else:
                    all_steps.extend(self._decompose_command(part, policy))

            if saw_research:
                metadata = dict(primary_metadata)
                if len(research_workspaces) > 1:
                    metadata["research_workspaces"] = research_workspaces
                return all_steps, "mixed", metadata
            return all_steps, "generic", {}

        research_spec = ResearchWorkflowManager.parse(command) if RESEARCH_WORKFLOWS_ENABLED else None
        if research_spec is not None:
            ResearchWorkflowManager.initialize_workspace(research_spec)
            metadata = {
                "workspace_path": research_spec.workspace_path,
                "topic": research_spec.topic,
                "source_limit": research_spec.source_limit,
                "output_format": research_spec.output_format,
                "aspects": list(research_spec.aspects),
                "source_urls": list(research_spec.source_urls),
            }
            return ResearchWorkflowManager.build_execution_steps(research_spec), "research", metadata

        return self._decompose_command(command, policy), "generic", {}

    @staticmethod
    def _should_request_feedback(command: str, steps: List[str]) -> bool:
        if len(steps) > 1:
            return True
        if len(command) >= 90:
            return True
        lowered = command.lower()
        if any(token in lowered for token in ("article", "document", "structured", "note", "research", "summarize", "summary")):
            return True
        return False

    def _decompose_command(self, command: str, policy: ReinforcementPolicy) -> List[str]:
        if ";" in command:
            explicit = [part.strip() for part in command.split(";") if part.strip()]
            return explicit

        connective_parts = self._split_connectors(command, policy)
        if len(connective_parts) > 1:
            return connective_parts

        if RESEARCH_WORKFLOWS_ENABLED and policy.decompose_research_tasks:
            research_parts = self._decompose_research_task(command, policy)
            if research_parts:
                return research_parts

        return [command]

    @staticmethod
    def _split_connectors(command: str, policy: ReinforcementPolicy) -> List[str]:
        if not policy.split_connectors:
            return [command]
        parts = re.split(r"(?i)\s+(?:and then|then|after that)\s+", command)
        if len(parts) > 1:
            return [part.strip(" ,") for part in parts if part.strip(" ,")]

        make_match = re.search(
            r"(?i)\b(and)\s+((?:make|create|write|save|turn|open|maximize|minimize|restore|hide)\b.+)$",
            command,
        )
        if make_match:
            head = command[: make_match.start(1)].strip(" ,")
            tail = make_match.group(2).strip(" ,")
            if head and tail:
                return [head, tail]
        return [command]

    @staticmethod
    def _decompose_research_task(command: str, policy: ReinforcementPolicy) -> List[str]:
        lowered = command.lower()
        if len(command) < policy.long_command_threshold and not any(
            token in lowered for token in ("article", "articles", "document", "documents", "research", "structured")
        ):
            return []

        if not re.search(r"(?i)\b(search|find)\b", command):
            return []

        output_match = re.search(r"(?i)\b(?:and|then)\s+((?:make|create|write|save|turn)\b.+)$", command)
        output_step = output_match.group(1).strip(" ,") if output_match else ""
        search_step = command[: output_match.start()].strip(" ,") if output_match else command.strip()

        topic = search_step
        topic = re.sub(
            r"(?i)^(?:search|find)\s+(?:the\s+)?(?:top\s+\d+\s+)?(?:most\s+)?(?:relevant\s+)?(?:articles?|documents?|sources?|papers?)\s+(?:about|on|regarding|for)\s+",
            "",
            topic,
        ).strip(" ,")
        if not topic:
            return []

        steps = [
            search_step,
            f"collect the most relevant findings about {topic}",
        ]
        if output_step:
            steps.append(output_step)
        return [step for step in steps if step]

    def start_next_task(self) -> Optional[TaskItem]:
        with self.lock:
            if self.active_task is not None or not self.queued_tasks:
                return None
            task = self.queued_tasks.pop(0)
            task.status = "active"
            task.started_at = datetime.now().isoformat(timespec="seconds")
            self.active_task = task
            self._write_ledger()
            return task

    def mark_step_done(self, task_id: str, index: int):
        with self.lock:
            if self.active_task and self.active_task.id == task_id:
                self.active_task.mark_step_done(index)
                self._write_ledger()

    def complete_active_task(self):
        with self.lock:
            self.active_task = None
            self._write_ledger()

    def fail_active_task(self, task_id: str, step_index: int, error_message: str, attempts: int = 0):
        with self.lock:
            if self.active_task and self.active_task.id == task_id:
                self.active_task.status = "failed"
                self.active_task.failed_step_index = step_index
                self.active_task.last_error = error_message
                self.active_task.last_attempts = attempts
                self.failed_tasks.insert(0, self.active_task)
                self.active_task = None
                self._write_ledger()

    def resume_failed_task(self, task_id: str = "") -> Optional[TaskItem]:
        with self.lock:
            if not self.failed_tasks:
                return None
            match: Optional[TaskItem] = None
            if task_id:
                for item in self.failed_tasks:
                    if item.id == task_id:
                        match = item
                        break
            else:
                match = self.failed_tasks[0]
            if match is None:
                return None
            self.failed_tasks = [item for item in self.failed_tasks if item.id != match.id]
            match.status = "queued"
            match.last_error = ""
            match.last_attempts = 0
            match.failed_step_index = match.next_pending_index
            self.queued_tasks.insert(0, match)
            self._write_ledger()
            return match

    def snapshot(self) -> dict:
        with self.lock:
            return {
                "active": self.active_task,
                "queued_count": len(self.queued_tasks),
                "queued": list(self.queued_tasks),
                "failed_count": len(self.failed_tasks),
                "failed": list(self.failed_tasks),
            }

    def _write_ledger(self):
        lines = [
            "# Alice Task Ledger",
            "",
            "This file is refreshed while Alice works. Completed tasks are removed after notification.",
            "",
        ]

        if self.active_task:
            task = self.active_task
            lines.extend(
                [
                    "## Active",
                    f"- [ ] {task.id} ({task.source}/{task.task_kind}) {task.raw_command}",
                ]
            )
            if task.metadata.get("workspace_path"):
                lines.append(f"  - workspace: {task.metadata['workspace_path']}")
            for done, step in zip(task.done_steps, task.steps):
                mark = "x" if done else " "
                lines.append(f"  - [{mark}] {step}")
            lines.append("")
        else:
            lines.extend(["## Active", "- None", ""])

        lines.append("## Queued")
        if self.queued_tasks:
            for task in self.queued_tasks:
                lines.append(f"- [ ] {task.id} ({task.source}/{task.task_kind}) {task.raw_command}")
        else:
            lines.append("- None")
        lines.append("")

        lines.append("## Failed")
        if self.failed_tasks:
            for task in self.failed_tasks:
                lines.append(f"- [!] {task.id} ({task.source}/{task.task_kind}) {task.raw_command}")
                if task.failed_step_index >= 0 and task.failed_step_index < len(task.steps):
                    lines.append(f"  - failed_step: {task.failed_step_index + 1}/{len(task.steps)}")
                    lines.append(f"  - retry_from: {task.steps[task.failed_step_index]}")
                if task.last_attempts:
                    lines.append(f"  - attempts: {task.last_attempts}")
                if task.last_error:
                    lines.append(f"  - error: {task.last_error}")
        else:
            lines.append("- None")
        lines.append("")

        self.ledger_path.write_text("\n".join(lines), encoding="utf-8")
