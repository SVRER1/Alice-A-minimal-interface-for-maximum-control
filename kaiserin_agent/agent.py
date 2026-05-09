"""
Main Alice sidecar runtime.
"""

from __future__ import annotations

import json
import logging
import os
import queue
import shutil
import sys
import threading
import time
from pathlib import Path
from typing import Dict, Optional

import psutil

sys.path.insert(0, str(Path(__file__).parent))

try:
    import pytesseract  # noqa: F401

    TESSERACT_IMPORT_AVAILABLE = True
except ImportError:
    TESSERACT_IMPORT_AVAILABLE = False

from actions import ActionRouter
from config import (
    ALLOWED_FILE_EXTENSIONS,
    BACKGROUND_BUDGET_ACTIVE_MS,
    BACKGROUND_BUDGET_IDLE_MS,
    HOTWORD_END,
    HOTWORD_START,
    LOG_FORMAT,
    LOG_LEVEL,
    LOGS_DIR,
    MAX_FILE_SIZE_MB,
    PROACTIVE_ASSISTANCE_ENABLED,
    TASK_STEP_MAX_ATTEMPTS,
    TASK_STEP_BUFFER_SECONDS,
    TASK_STEP_RETRY_SECONDS,
    TESSERACT_CMD,
)
from context_provider import ScreenContextProvider
from feedback_manager import FeedbackManager
from inference import InferenceBackendAdapter
from productivity import ProductivityManager
from reinforcement_manager import ReinforcementManager
from runtime import ActionResult, AssistantState, CapabilityFlags, ContextSnapshot, Suggestion
from task_orchestrator import TaskItem, TaskOrchestrator
from triggers import TriggerManager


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
if TESSERACT_IMPORT_AVAILABLE and TESSERACT_BINARY:
    import pytesseract as _pytesseract_runtime

    _pytesseract_runtime.pytesseract.tesseract_cmd = TESSERACT_BINARY

logging.basicConfig(
    level=getattr(logging, LOG_LEVEL),
    format=LOG_FORMAT,
    handlers=[
        logging.FileHandler(LOGS_DIR / "agent.log"),
        logging.StreamHandler(sys.stdout),
    ],
)
logger = logging.getLogger(__name__)


class AliceAgent:
    def __init__(self):
        self.running = False
        self.command_queue: "queue.Queue[str]" = queue.Queue()
        self.result_queue: "queue.Queue[Dict[str, object]]" = queue.Queue()
        self.status_queue: "queue.Queue[Dict[str, object]]" = queue.Queue()
        self.state = AssistantState()
        self.task_orchestrator = TaskOrchestrator()
        self.feedback_manager = FeedbackManager()
        self.reinforcement_manager = ReinforcementManager(self.feedback_manager)
        self.pending_feedback: Dict[str, Dict[str, str]] = {}

        self.capabilities = CapabilityFlags(
            ocr_available=TESSERACT_IMPORT_AVAILABLE and bool(TESSERACT_BINARY),
            ocr_backend="tesseract" if TESSERACT_IMPORT_AVAILABLE and bool(TESSERACT_BINARY) else "none",
            browser_integration=True,
            spotify_integration=True,
            desktop_automation=True,
        )

        self.backend = InferenceBackendAdapter()
        backend_status = self.backend.get_status()
        self.capabilities.model_backend = str(backend_status["backend"])

        self.context_provider = ScreenContextProvider(self.capabilities, self._handle_screen_status)
        self.action_router = ActionRouter()
        self._apply_runtime_policy()
        self.productivity = ProductivityManager()
        self.trigger_manager = TriggerManager(
            on_command_callback=self._handle_triggered_command,
            on_status_callback=self._handle_voice_status,
        )
        self.voice_processor = self.trigger_manager.voice_processor
        self.last_suggestion_key = ""
        self.last_suggestion_at = 0.0

        trigger_status = self.trigger_manager.get_status()
        self.capabilities.hotword_available = bool(trigger_status.get("hotword_available"))
        self.scheduler_thread: Optional[threading.Thread] = None
        self.task_thread: Optional[threading.Thread] = None
        logger.info("Alice Agent initialized")
        if self.capabilities.model_backend == "none":
            self._queue_status("degraded", "No active model backend. Start LM Studio and load the model.", source="agent")
        if not self.capabilities.ocr_available:
            self._queue_status("degraded", "OCR backend unavailable. Install Tesseract to enable screen text actions.", source="agent")

    def start_background_monitoring(self):
        if self.running:
            return
        self.running = True
        self.context_provider.start()
        self.trigger_manager.arm()
        self.scheduler_thread = threading.Thread(target=self._background_scheduler_loop, daemon=True)
        self.scheduler_thread.start()
        self.task_thread = threading.Thread(target=self._task_worker_loop, daemon=True)
        self.task_thread.start()
        backend_status = self.backend.get_status()
        self.capabilities.model_backend = str(backend_status["backend"])
        self._queue_status("ready", "Alice is ready for manual listen mode.", source="agent")
        logger.info("Background monitoring started")

    def stop_background_monitoring(self):
        self.running = False
        self.trigger_manager.disarm()
        self.context_provider.stop()
        if self.scheduler_thread:
            self.scheduler_thread.join(timeout=5)
        if self.task_thread:
            self.task_thread.join(timeout=5)
        self._queue_status("idle", "Alice is stopped.", source="agent")
        logger.info("Background monitoring stopped")

    def submit_command(self, command: str, source: str = "typed") -> TaskItem:
        lowered = command.strip().lower()
        if lowered in {"resume last failed task", "resume failed task", "retry last failed task"}:
            resumed = self.task_orchestrator.resume_failed_task()
            if resumed is None:
                self._queue_status("ready", "There is no failed task to resume right now.", source="agent")
                return TaskItem(id="T-000", raw_command=command, source=source, steps=[command], status="noop")
            self._queue_status("queued", f"{resumed.id} moved back into the queue from its failed step.", source="agent")
            return resumed
        task_id_match = None
        if lowered.startswith("resume task ") or lowered.startswith("retry task "):
            task_id_match = command.strip().split()[-1].upper()
        if task_id_match:
            resumed = self.task_orchestrator.resume_failed_task(task_id_match)
            if resumed is None:
                self._queue_status("ready", f"I could not find a failed task called {task_id_match}.", source="agent")
                return TaskItem(id="T-000", raw_command=command, source=source, steps=[command], status="noop")
            self._queue_status("queued", f"{resumed.id} moved back into the queue from its failed step.", source="agent")
            return resumed

        task = self.task_orchestrator.submit(command, source=source)
        snapshot = self.task_orchestrator.snapshot()
        active = snapshot.get("active")
        if active is None:
            self._queue_status("queued", f"{task.id} accepted. Alice will start it next.", source="agent")
        else:
            self._queue_status(
                "queued",
                f"{task.id} queued behind {active.id}. {snapshot.get('queued_count', 0)} task(s) waiting.",
                source="agent",
            )
        return task

    def submit_feedback(self, task_id: str, reward: str, note: str = "") -> Optional[dict]:
        payload = self.pending_feedback.pop(task_id, None)
        if not payload:
            return None
        entry = self.feedback_manager.record(
            task_id=task_id,
            command=payload.get("command", ""),
            result=payload.get("result", ""),
            reward=reward,
            strategy=payload.get("strategy", ""),
            note=note,
            source=payload.get("source", ""),
        )
        self._queue_status("ready", f"Feedback recorded for {task_id} as {reward}.", source="agent")
        return entry

    def run_reinforcement_cycle(self) -> Dict[str, object]:
        summary = self.reinforcement_manager.process_pending_feedback()
        self._apply_runtime_policy()
        self.result_queue.put(
            {
                "type": "reinforce_complete",
                "message": str(summary.get("message", "Reinforcement complete.")),
                "processed": summary.get("processed", 0),
            }
        )
        self._queue_status("ready", str(summary.get("message", "Reinforcement complete.")), source="agent")
        return summary

    def process_command(self, command: str) -> str:
        parts = [part.strip() for part in command.split(";") if part.strip()]
        if len(parts) > 1:
            self.state.active_task = command
            self.state.widget_state = "thinking"
            self._queue_status("processing", f"Handling {len(parts)} chained commands.", source="agent")
            responses = []
            for index, part in enumerate(parts, start=1):
                trace = self._run_single_command(part)
                responses.append(f"{index}. {trace['message']}")
            final = "\n".join(responses)
            self.state.latest_result = final
            self._queue_status("ready", "Ready", source="agent")
            return final

        return self._run_single_command(command)["message"]

    def _task_worker_loop(self):
        while self.running:
            try:
                task = self.task_orchestrator.start_next_task()
                if not task:
                    time.sleep(0.08)
                    continue
                self._execute_task(task)
            except Exception as exc:
                logger.error("Task worker error: %s", exc)
                self._queue_status("error", f"Task worker error: {exc}", source="agent")
                time.sleep(0.3)

    def _execute_task(self, task: TaskItem):
        self.state.active_task = task.raw_command
        self.state.widget_state = "thinking"
        self._queue_status("processing", f"Working on {task.id}.", source="agent")
        responses = []
        traces = []
        failed_trace = None
        try:
            for index, step in enumerate(task.steps):
                trace = self._run_step_until_settled(task, step, index)
                traces.append(trace)
                responses.append(f"{index + 1}. {trace['message']}")
                if trace["success"]:
                    self.task_orchestrator.mark_step_done(task.id, index)
                else:
                    failed_trace = trace
                    break
                if index < len(task.steps) - 1:
                    time.sleep(TASK_STEP_BUFFER_SECONDS)
            if failed_trace is not None:
                final = "\n".join(responses)
                self.state.latest_result = final
                self.result_queue.put(
                    {
                        "type": "task_failed",
                        "task_id": task.id,
                        "message": final,
                        "failed_step_index": failed_trace.get("step_index", -1),
                        "failed_step": task.steps[failed_trace.get("step_index", -1)] if failed_trace.get("step_index", -1) >= 0 else "",
                        "focus_changed": failed_trace.get("focus_changed", False),
                        "restored_focus": False,
                        "target_app": failed_trace.get("target_app", ""),
                    }
                )
                self.task_orchestrator.fail_active_task(
                    task.id,
                    failed_trace.get("step_index", -1),
                    str(failed_trace.get("message", "Task failed.")),
                    int(failed_trace.get("attempt", 0) or 0),
                )
                self._queue_status("error", f"{task.id} stopped on step {failed_trace['step_index'] + 1}.", source="agent")
                return

            final = "\n".join(responses) if len(responses) > 1 else (responses[0][3:] if responses else "Done")
            self.state.latest_result = final
            self.result_queue.put(
                {
                    "type": "task_complete",
                    "task_id": task.id,
                    "message": final,
                    "focus_changed": False,
                    "restored_focus": False,
                    "target_app": "",
                }
            )
            if task.wants_feedback:
                providers = sorted({trace.get("provider", "") for trace in traces if trace.get("provider")})
                routes = sorted({trace.get("route", "") for trace in traces if trace.get("route")})
                focus_events = sum(1 for trace in traces if trace.get("focus_changed"))
                strategy = (
                    f"steps={len(task.steps)}\n"
                    f"providers={', '.join(providers) if providers else 'none'}\n"
                    f"routes={', '.join(routes) if routes else 'none'}\n"
                    f"focus_events={focus_events}"
                )
                self.pending_feedback[task.id] = {
                    "command": task.raw_command,
                    "result": final,
                    "source": task.source,
                    "strategy": strategy,
                }
                self.result_queue.put(
                    {
                        "type": "feedback_request",
                        "task_id": task.id,
                        "message": f"{task.id} finished. Was that a good result?",
                        "command": task.raw_command,
                    }
                )
            self._queue_status("ready", f"{task.id} finished.", source="agent")
        finally:
            if self.task_orchestrator.active_task and self.task_orchestrator.active_task.id == task.id:
                self.task_orchestrator.complete_active_task()
            snapshot = self.task_orchestrator.snapshot()
            queued_count = snapshot.get("queued_count", 0)
            if queued_count:
                self._queue_status("queued", f"{queued_count} queued task(s) remaining.", source="agent")
            else:
                self.state.active_task = ""

    def _run_step_until_settled(self, task: TaskItem, step: str, index: int) -> Dict[str, object]:
        attempts = max(1, TASK_STEP_MAX_ATTEMPTS)
        last_trace: Dict[str, object] | None = None
        for attempt in range(1, attempts + 1):
            trace = self._run_single_command(step)
            trace["attempt"] = attempt
            trace["step_index"] = index
            last_trace = trace
            if trace["success"]:
                if attempt > 1:
                    trace["message"] = f"{trace['message']} (succeeded on retry {attempt})"
                return trace

            retryable = trace.get("route") not in {"unhandled", "research_parse_error"}
            if attempt < attempts and retryable:
                self._queue_status(
                    "processing",
                    f"{task.id} retrying step {index + 1}/{len(task.steps)}: {step}",
                    source="agent",
                )
                time.sleep(TASK_STEP_RETRY_SECONDS)
                continue

            trace["message"] = (
                f"{trace['message']} (step {index + 1} failed after {attempt} attempt"
                f"{'' if attempt == 1 else 's'})"
            )
            return trace

        return last_trace or {
            "success": False,
            "message": f"Failed to execute step {index + 1}: {step}",
            "provider": "",
            "route": "internal",
            "focus_changed": False,
            "target_app": "",
            "step_index": index,
        }

    def _run_single_command(self, command: str) -> Dict[str, object]:
        normalized = command.lower().strip()
        self.state.active_task = command
        self.state.widget_state = "thinking"
        self._queue_status("processing", f"Thinking about: {command}", source="agent")

        if normalized in {"what am i looking at", "what am i looking at?", "describe my screen"}:
            context = self.context_provider.get_current_context(force_ocr=True)
            message = self._answer_from_context("Describe the current screen context briefly.", context)
            return {"success": True, "message": message, "provider": "context", "route": "context", "focus_changed": False, "target_app": ""}

        if "system info" in normalized or normalized.startswith("system") or normalized == "info":
            message = self._get_system_info()
            return {"success": True, "message": message, "provider": "system", "route": "system", "focus_changed": False, "target_app": ""}

        force_ocr = self.action_router.requires_ocr(command)
        action_result = self.action_router.execute(command, self.context_provider.get_current_context(force_ocr=force_ocr))
        if action_result.success:
            return {
                "success": True,
                "message": self._complete_action(action_result),
                "provider": action_result.metadata.get("provider", ""),
                "route": action_result.metadata.get("route", "action"),
                "focus_changed": action_result.focus_changed,
                "target_app": action_result.target_app,
            }

        return {
            "success": False,
            "message": self._complete_action(action_result),
            "provider": action_result.metadata.get("provider", ""),
            "route": action_result.metadata.get("route", "action"),
            "focus_changed": action_result.focus_changed,
            "target_app": action_result.target_app,
        }

    def trigger_manual_capture(self):
        self.trigger_manager.trigger_once("manual")

    def toggle_manual_capture(self):
        return self.trigger_manager.toggle_manual_capture()

    def capture_context_snapshot(self) -> ContextSnapshot:
        return self.context_provider.get_current_context(force_ocr=True)

    def get_current_context(self):
        context = self.context_provider.get_current_context()
        return {
            "active_app": context.active_app,
            "window_title": context.window_title,
            "ocr_text": context.ocr_text,
            "ocr_regions": context.ocr_regions,
            "ui_hitboxes": context.ui_hitboxes,
            "summary": context.summary,
            "last_updated": context.last_updated,
            "capability_flags": context.capability_flags,
        }

    def get_runtime_status(self):
        trigger_status = self.trigger_manager.get_status()
        backend_status = self.backend.get_status()
        stt_status = {
            "backend": self.voice_processor.transcriber.backend,
            "available": self.voice_processor.transcriber.available,
            "message": self.voice_processor.transcriber.status.message,
        }
        return {
            "trigger": trigger_status,
            "backend": backend_status,
            "stt": stt_status,
            "pending_feedback": dict(self.pending_feedback),
            "reinforcement": self.reinforcement_manager.get_pending_summary(),
            "state": {
                "widget_state": self.state.widget_state,
                "voice_state": self.state.voice_state,
                "screen_state": self.state.screen_state,
                "active_task": self.state.active_task,
                "latest_result": self.state.latest_result,
            },
        }

    def _background_scheduler_loop(self):
        while self.running:
            try:
                self._maybe_emit_suggestion()
                budget_ms = BACKGROUND_BUDGET_ACTIVE_MS if self.state.active_task else BACKGROUND_BUDGET_IDLE_MS
                time.sleep(max(budget_ms / 1000.0, 0.05))
            except Exception as exc:
                logger.error("Scheduler error: %s", exc)
                self._queue_status("error", f"Scheduler error: {exc}", source="agent")
                time.sleep(0.5)

    def _maybe_emit_suggestion(self):
        self._emit_due_reminders()
        if not PROACTIVE_ASSISTANCE_ENABLED:
            return
        context = self.context_provider.get_current_context()
        if not context.window_title:
            return
        suggestion = self._build_suggestion(context)
        if suggestion:
            suggestion_key = f"{suggestion.action_hint}:{suggestion.suggestion_text}"
            if suggestion_key == self.last_suggestion_key and (time.time() - self.last_suggestion_at) < 15:
                return
            self.last_suggestion_key = suggestion_key
            self.last_suggestion_at = time.time()
            self.state.latest_suggestion = suggestion
            self.result_queue.put(
                {
                    "type": "suggestion",
                    "message": suggestion.suggestion_text,
                    "confidence": suggestion.confidence,
                    "action_hint": suggestion.action_hint,
                }
            )

    def _emit_due_reminders(self):
        due = self.productivity.pop_due_reminders()
        for item in due:
            label = str(item.get("label", "Reminder")).strip() or "Reminder"
            self.result_queue.put(
                {
                    "type": "suggestion",
                    "message": f"Reminder: {label}",
                    "confidence": 1.0,
                    "action_hint": "reminder",
                }
            )
            self._queue_status("ready", f"Reminder due: {label}", source="agent")

    def _build_suggestion(self, context: ContextSnapshot) -> Optional[Suggestion]:
        title = context.window_title.lower()
        if "spotify" in title:
            return Suggestion("Alice notices Spotify is open. Ask for volume or playback changes anytime.", 0.41, "spotify")
        if any(token in title for token in ("chrome", "edge", "firefox", "brave")):
            return Suggestion("Alice can help with tabs, navigation, or a quick summary of the page you're on.", 0.44, "browser")
        if "word" in title:
            return Suggestion("Alice can help summarize or rewrite what is on screen in Word.", 0.42, "document")
        return None

    def _needs_ocr(self, normalized: str) -> bool:
        return any(
            token in normalized
            for token in ("screen", "looking at", "read this", "what is on my", "summarize this", "ocr")
        )

    def _build_reasoning_prompt(self, command: str, context: ContextSnapshot) -> str:
        return (
            "You are Alice, a local Windows sidecar assistant.\n"
            "Keep answers short and practical.\n"
            f"Current app: {context.active_app}\n"
            f"Window title: {context.window_title}\n"
            f"OCR text: {context.ocr_text[:2000]}\n"
            f"Recent context summary: {context.summary}\n\n"
            f"User request: {command}"
        )

    def _answer_from_context(self, task: str, context: ContextSnapshot) -> str:
        prompt = self._build_reasoning_prompt(task, context)
        response = self.backend.generate(prompt, {"context": context.summary})
        self.state.latest_result = response
        self.result_queue.put({"success": True, "message": response, "focus_changed": False, "restored_focus": False, "target_app": "screen"})
        self._queue_status("ready", "Ready", source="agent")
        return response

    def _get_system_info(self) -> str:
        info = {
            "system": os.name,
            "cpu_count": psutil.cpu_count(),
            "cpu_percent": psutil.cpu_percent(interval=1),
            "memory_total_gb": round(psutil.virtual_memory().total / (1024**3), 2),
            "memory_available_gb": round(psutil.virtual_memory().available / (1024**3), 2),
            "model_backend": self.capabilities.model_backend,
            "ocr_available": self.capabilities.ocr_available,
        }
        result = json.dumps(info, indent=2)
        self.state.latest_result = result
        self.result_queue.put({"success": True, "message": result, "focus_changed": False, "restored_focus": False, "target_app": "system"})
        self._queue_status("ready", "Ready", source="agent")
        return result

    def _complete_action(self, action_result: ActionResult) -> str:
        self.state.latest_result = action_result.message
        self.state.widget_state = "acting" if action_result.focus_changed else "expanded"
        self.result_queue.put(
            {
                "success": action_result.success,
                "message": action_result.message,
                "focus_changed": action_result.focus_changed,
                "restored_focus": action_result.restored_focus,
                "target_app": action_result.target_app,
                "followup_text": action_result.followup_text or action_result.message,
                "user_visible_effects": action_result.user_visible_effects,
            }
        )
        self._queue_status("ready", "Ready", source="agent")
        return action_result.message

    def _apply_runtime_policy(self):
        policy = self.reinforcement_manager.load_policy()
        self.action_router.apply_runtime_policy(policy.provider_priority)

    def _handle_triggered_command(self, command: str):
        logger.info("Voice command received: %s", command)
        self.command_queue.put(command)

    def _handle_voice_status(self, state: str, message: str):
        self.state.voice_state = state
        self._queue_status(state, message, source="voice")

    def _handle_screen_status(self, state: str, message: str):
        self.state.screen_state = state
        self._queue_status(state, message, source="screen")

    def _queue_status(self, state: str, message: str, source: str):
        self.status_queue.put({"state": state, "message": message, "timestamp": time.time(), "source": source})


def main():
    print("=" * 50)
    print("Alice Agent - Friction-Reducing AI Assistant")
    print("=" * 50)
    agent = AliceAgent()
    agent.start_background_monitoring()
    print(f"Say '{HOTWORD_START} [your command] {HOTWORD_END}' to interact.")
    try:
        while True:
            try:
                voice_cmd = agent.command_queue.get(timeout=1)
                print("\n[Voice Command]: " + voice_cmd)
                print(agent.process_command(voice_cmd))
            except queue.Empty:
                pass
    except KeyboardInterrupt:
        print("\nShutting down Alice Agent...")
    finally:
        agent.stop_background_monitoring()


if __name__ == "__main__":
    main()
