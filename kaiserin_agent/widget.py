"""
Alice desktop sidecar built on a pywebview shell.
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from typing import Any, Dict, List, Optional

import pystray
import webview
from PIL import Image, ImageDraw

from agent import AliceAgent

try:
    import pyautogui
except Exception:
    pyautogui = None

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

NAVY_0 = "#07101d"
NAVY_1 = "#0b1728"
NAVY_2 = "#102033"
NAVY_3 = "#19314a"
NAVY_4 = "#294866"
OAK_0 = "#708d63"
OAK_1 = "#94b08a"
TEXT_MAIN = "#eef4ff"
TEXT_MUTED = "#93a8c2"
TEXT_SOFT = "#7d8fa6"
ACCENT_BLUE = "#67a3da"

CURRENT_SHELL = None

WIDGET_HTML = f"""
<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<style>
* {{ box-sizing: border-box; margin: 0; padding: 0; }}
html, body {{
  width: 100vw;
  height: 100vh;
  overflow: hidden;
  background: transparent;
  font-family: sans-serif;
}}

#widget {{
  width: 100%;
  height: 100%;
  border-radius: 20px;
  position: relative;
  background:
    linear-gradient(180deg, rgba(102, 18, 28, 0.98), rgba(58, 12, 22, 0.99)),
    linear-gradient(135deg, rgba(164, 30, 44, 0.22), rgba(118, 12, 26, 0.12));
  border: 1px solid rgba(199, 78, 92, 0.28);
  display: flex;
  align-items: center;
  overflow: hidden;
  backdrop-filter: blur(20px);
  -webkit-backdrop-filter: blur(20px);
  box-shadow: 0 10px 30px rgba(3, 8, 16, 0.28);
}}

#ghost-layer {{
  position: absolute;
  inset: 0;
  pointer-events: none;
  overflow: hidden;
}}

.ghost-grid {{
  position: absolute;
  left: 10px;
  top: 10px;
  bottom: 10px;
  width: 112px;
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  grid-auto-rows: 1fr;
  gap: 6px;
  opacity: 0.9;
}}

.ghost-cell {{
  border-radius: 6px;
  background: rgba(255,255,255,0.028);
  border: 1px solid rgba(173,205,240,0.07);
  box-shadow: inset 0 1px 0 rgba(255,255,255,0.03);
}}

.ghost-cell:nth-child(2),
.ghost-cell:nth-child(4),
.ghost-cell:nth-child(8) {{
  background: rgba(103,163,218,0.05);
}}

.ghost-cell:nth-child(6),
.ghost-cell:nth-child(9) {{
  background: rgba(148,176,138,0.05);
}}

#listen-zone {{
  position: relative;
  z-index: 1;
  width: 100%;
  height: 100%;
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 9px;
}}

.pulse-wrap {{
  position: relative;
  width: 14px;
  height: 14px;
  flex-shrink: 0;
  margin-top: 5px;
}}

.pulse-dot {{
  width: 14px;
  height: 14px;
  border-radius: 50%;
  background: {ACCENT_BLUE};
  position: absolute;
}}

.pulse-ring {{
  width: 14px;
  height: 14px;
  border-radius: 50%;
  border: 2px solid {ACCENT_BLUE};
  position: absolute;
  opacity: 0.18;
  animation: pulse 1.6s ease-out infinite;
}}

body[data-listening="true"] .pulse-dot {{
  background: {OAK_1};
  box-shadow: 0 0 18px rgba(148,176,138,0.32);
}}

body[data-listening="true"] .pulse-ring {{
  border-color: {OAK_1};
  animation: pulse 0.95s ease-out infinite;
}}

@keyframes pulse {{
  0% {{ transform: scale(1); opacity: 0.58; }}
  100% {{ transform: scale(2.35); opacity: 0; }}
}}

.side-name {{
  color: #ff5a67;
  font-size: 14px;
  font-weight: 800;
  letter-spacing: 0.04em;
  white-space: nowrap;
  text-shadow: 0 0 10px rgba(255, 90, 103, 0.18);
}}

.alice-card {{
  min-width: 0;
  flex: 1;
  height: 100%;
  border-radius: 14px;
  background:
    linear-gradient(180deg, rgba(8,16,29,0.72), rgba(12,25,42,0.92));
  border: 1px solid rgba(120,157,196,0.12);
  display: flex;
  flex-direction: row;
  align-items: center;
  justify-content: flex-start;
  gap: 10px;
  padding: 12px 14px;
  cursor: pointer;
  box-shadow: inset 0 0 0 1px rgba(170, 152, 218, 0.52);
}}

.alice-row {{
  display: flex;
  align-items: flex-end;
  gap: 10px;
  transform: translateY(-3px);
}}

.name-card {{
  width: 108px;
  height: 100%;
  flex-shrink: 0;
  border-radius: 14px;
  background:
    linear-gradient(180deg, rgba(27,46,72,0.96), rgba(15,24,39,0.98)),
    radial-gradient(circle at top left, rgba(148,176,138,0.18), transparent 42%);
  border: 1px solid rgba(148,176,138,0.24);
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 3px;
  padding: 0 10px;
  cursor: pointer;
  box-shadow: inset 0 0 0 1px rgba(176, 158, 226, 0.56);
}}

.title {{
  color: {TEXT_MAIN};
  font-size: 13px;
  font-weight: 700;
  line-height: 1.1;
}}

.launch-hint {{
  color: {OAK_1};
  font-size: 8px;
  font-weight: 700;
  letter-spacing: 0.05em;
  text-transform: uppercase;
  opacity: 0.92;
}}

body[data-busy="true"] #widget {{
  border-color: rgba(148,176,138,0.54);
}}
</style>
</head>
<body data-listening="false" data-busy="false">
  <div id="widget">
    <div id="ghost-layer">
      <div class="ghost-grid">
        <div class="ghost-cell"></div>
        <div class="ghost-cell"></div>
        <div class="ghost-cell"></div>
        <div class="ghost-cell"></div>
        <div class="ghost-cell"></div>
        <div class="ghost-cell"></div>
        <div class="ghost-cell"></div>
        <div class="ghost-cell"></div>
        <div class="ghost-cell"></div>
      </div>
    </div>
    <div id="listen-zone">
      <div class="alice-card" id="alice-card">
        <div class="alice-row">
          <div class="pulse-wrap">
            <div class="pulse-dot"></div>
            <div class="pulse-ring"></div>
          </div>
          <div class="title">Alice</div>
        </div>
      </div>
      <div class="name-card" id="launch-zone">
        <div class="side-name">Aratrika</div>
        <div class="launch-hint">double tap</div>
      </div>
    </div>
  </div>

<script>
let clickTimer = null;
let launchTapTimer = null;
let launchTapCount = 0;

const body = document.body;
const aliceCard = document.getElementById("alice-card");
const launchZone = document.getElementById("launch-zone");

async function refreshState() {{
  try {{
    const state = await window.pywebview.api.get_widget_state();
    body.dataset.listening = state.is_manual_listening ? "true" : "false";
    body.dataset.busy = state.busy ? "true" : "false";
  }} catch (_err) {{}}
}}

aliceCard.addEventListener("click", async event => {{
  event.preventDefault();
  if (clickTimer) {{
    clearTimeout(clickTimer);
    clickTimer = null;
  }}
  clickTimer = setTimeout(async () => {{
    await window.pywebview.api.toggle_listen();
    clickTimer = null;
  }}, 220);
}});

launchZone.addEventListener("click", async event => {{
  event.preventDefault();
  launchTapCount += 1;
  if (launchTapTimer) {{
    clearTimeout(launchTapTimer);
  }}
  if (launchTapCount >= 3) {{
    launchTapCount = 0;
    launchTapTimer = null;
    await window.pywebview.api.show_reinforce_prompt();
    return;
  }}
  launchTapTimer = setTimeout(async () => {{
    if (launchTapCount >= 2) {{
      await window.pywebview.api.toggle_panel();
    }}
    launchTapCount = 0;
    launchTapTimer = null;
  }}, 420);
}});

refreshState();
setInterval(refreshState, 500);
</script>
</body>
</html>
"""

PANEL_HTML = f"""
<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<style>
* {{ box-sizing: border-box; margin: 0; padding: 0; }}
html, body {{
  width: 100vw;
  height: 100vh;
  overflow: hidden;
  background: transparent;
  font-family: sans-serif;
}}

#shell {{
  width: 100%;
  height: 100%;
  border-radius: 16px;
  overflow: hidden;
  border: 1px solid rgba(148,176,138,0.24);
  background:
    linear-gradient(180deg, rgba(37,14,22,0.98), rgba(13,18,29,0.99)),
    radial-gradient(circle at top left, rgba(103,163,218,0.20), transparent 34%),
    radial-gradient(circle at bottom right, rgba(112,141,99,0.14), transparent 28%);
  box-shadow: 0 14px 38px rgba(4, 8, 14, 0.34);
  padding: 10px;
}}

.composer {{
  width: 100%;
  height: 100%;
  border-radius: 12px;
  background: rgba(12, 20, 33, 0.96);
  border: 1px solid rgba(120,157,196,0.16);
  display: flex;
  align-items: stretch;
  gap: 8px;
  padding: 10px;
}}

.prompt {{
  color: {OAK_1};
  font-size: 11px;
  font-weight: 700;
  letter-spacing: 0.04em;
  text-transform: uppercase;
  flex-shrink: 0;
}}

.composer-body {{
  display: flex;
  flex: 1;
  min-width: 0;
  gap: 8px;
}}

.command-input {{
  flex: 1;
  min-width: 0;
  height: 100%;
  min-height: 72px;
  background: rgba(16, 26, 40, 0.98);
  border: 1px solid rgba(120,157,196,0.18);
  border-radius: 8px;
  color: {TEXT_MAIN};
  padding: 10px 12px;
  font-size: 13px;
  outline: none;
  resize: none;
}}

.feedback-wrap {{
  display: none;
  flex: 1;
  min-width: 0;
  flex-direction: column;
  gap: 8px;
}}

.reinforce-wrap {{
  display: none;
  flex: 1;
  min-width: 0;
  flex-direction: column;
  gap: 8px;
}}

.feedback-text {{
  color: {TEXT_MAIN};
  font-size: 12px;
  line-height: 1.35;
  padding: 7px 10px;
  border-radius: 8px;
  background: rgba(16, 26, 40, 0.98);
  border: 1px solid rgba(120,157,196,0.18);
  min-height: 38px;
}}

.feedback-actions {{
  display: flex;
  gap: 6px;
}}

.reinforce-text {{
  color: {TEXT_MAIN};
  font-size: 12px;
  line-height: 1.35;
  padding: 7px 10px;
  border-radius: 8px;
  background: rgba(16, 26, 40, 0.98);
  border: 1px solid rgba(120,157,196,0.18);
  min-height: 38px;
}}

.reinforce-actions {{
  display: flex;
  gap: 6px;
}}

button {{
  appearance: none;
  border: 1px solid rgba(148,176,138,0.24);
  border-radius: 8px;
  background: linear-gradient(135deg, rgba(74,112,146,0.96), rgba(112,141,99,0.92));
  color: {TEXT_MAIN};
  height: 32px;
  padding: 0 12px;
  font-size: 12px;
  font-weight: 700;
  cursor: pointer;
}}

.composer-body > button {{
  height: 100%;
}}

button.ghost {{
  background: rgba(28, 18, 24, 0.96);
  border-color: rgba(170,108,122,0.26);
}}

.feedback-actions button,
.reinforce-actions button {{
  flex: 1;
}}

body[data-mode="feedback"] .composer-body {{
  display: none;
}}

body[data-mode="feedback"] .feedback-wrap {{
  display: flex;
}}

body[data-mode="reinforce"] .composer-body,
body[data-mode="reinforce"] .feedback-wrap {{
  display: none;
}}

body[data-mode="reinforce"] .reinforce-wrap {{
  display: flex;
}}
</style>
</head>
<body data-mode="command">
  <div id="shell">
    <div class="composer">
      <div class="prompt">Alice</div>
      <div class="composer-body">
        <textarea class="command-input" id="command-input" placeholder="Type one or more commands. Use ';' to chain them."></textarea>
        <button id="send-btn">Send</button>
        <button class="ghost" id="hide-btn">Hide</button>
      </div>
      <div class="feedback-wrap">
        <div class="feedback-text" id="feedback-text">Was that useful?</div>
        <div class="feedback-actions">
          <button id="reward-good-btn">Good</button>
          <button id="reward-partial-btn">Partial</button>
          <button class="ghost" id="reward-bad-btn">Bad</button>
        </div>
      </div>
      <div class="reinforce-wrap">
        <div class="reinforce-text" id="reinforce-text">Run scheduled reinforcement now?</div>
        <div class="reinforce-actions">
          <button id="reinforce-yes-btn">Yes</button>
          <button class="ghost" id="reinforce-no-btn">No</button>
        </div>
      </div>
    </div>
  </div>

<script>
const body = document.body;
const hideBtn = document.getElementById("hide-btn");
const sendBtn = document.getElementById("send-btn");
const input = document.getElementById("command-input");
const feedbackText = document.getElementById("feedback-text");
const rewardGoodBtn = document.getElementById("reward-good-btn");
const rewardPartialBtn = document.getElementById("reward-partial-btn");
const rewardBadBtn = document.getElementById("reward-bad-btn");
const reinforceText = document.getElementById("reinforce-text");
const reinforceYesBtn = document.getElementById("reinforce-yes-btn");
const reinforceNoBtn = document.getElementById("reinforce-no-btn");
let pendingFeedbackId = "";

async function refreshPanelState() {{
  try {{
    const state = await window.pywebview.api.get_panel_state();
    if (state.pending_feedback) {{
      body.dataset.mode = "feedback";
      pendingFeedbackId = state.pending_feedback.task_id || "";
      feedbackText.textContent = state.pending_feedback.message || "Was that useful?";
    }} else if (state.reinforce_prompt) {{
      body.dataset.mode = "reinforce";
      reinforceText.textContent = state.reinforce_prompt.message || "Run scheduled reinforcement now?";
    }} else {{
      body.dataset.mode = "command";
      pendingFeedbackId = "";
    }}
  }} catch (_err) {{}}
}}

hideBtn.addEventListener("click", async () => {{
  await window.pywebview.api.hide_panel();
}});

sendBtn.addEventListener("click", async () => {{
  const value = input.value.trim();
  if (!value) return;
  input.value = "";
  await window.pywebview.api.submit_command(value);
}});

rewardGoodBtn.addEventListener("click", async () => {{
  if (!pendingFeedbackId) return;
  await window.pywebview.api.submit_feedback(pendingFeedbackId, "good", "");
  pendingFeedbackId = "";
  body.dataset.mode = "command";
  input.focus();
}});

rewardPartialBtn.addEventListener("click", async () => {{
  if (!pendingFeedbackId) return;
  await window.pywebview.api.submit_feedback(pendingFeedbackId, "partial", "");
  pendingFeedbackId = "";
  body.dataset.mode = "command";
  input.focus();
}});

rewardBadBtn.addEventListener("click", async () => {{
  if (!pendingFeedbackId) return;
  await window.pywebview.api.submit_feedback(pendingFeedbackId, "bad", "");
  pendingFeedbackId = "";
  body.dataset.mode = "command";
  input.focus();
}});

reinforceYesBtn.addEventListener("click", async () => {{
  await window.pywebview.api.run_reinforcement();
  body.dataset.mode = "command";
}});

reinforceNoBtn.addEventListener("click", async () => {{
  await window.pywebview.api.clear_reinforce_prompt();
  body.dataset.mode = "command";
  input.focus();
}});

input.addEventListener("keydown", async event => {{
  if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) {{
    event.preventDefault();
    sendBtn.click();
  }}
}});
window.addEventListener("load", () => {{
  input.focus();
  refreshPanelState();
  setInterval(refreshPanelState, 500);
}});
</script>
</body>
</html>
"""


class AliceShell:
    def __init__(self):
        self.agent: Optional[AliceAgent] = None
        self.running = True
        self.panel_visible = False
        self.is_manual_listening = False
        self.widget_x = 1020
        self.widget_y = 600
        self.widget_width = 260
        self.widget_height = 58
        self.panel_width = 420
        self.panel_height = 158
        self.panel_gap = 10
        self.widget_window = None
        self.panel_window = None
        self.tray = None
        self.status_history: List[str] = []
        self.state_lock = threading.Lock()
        self.ui_state: Dict[str, Any] = {
            "status_pill": "Starting",
            "context": "Waiting for local services",
            "backend": "Backend: probing",
            "suggestion": "No suggestion yet",
            "result": "No actions yet",
            "listen_hint": "Click once to listen",
            "logs": "Starting Alice...",
            "busy": False,
            "is_manual_listening": False,
            "pending_feedback": None,
            "reinforce_prompt": None,
        }

    def bind_windows(self, widget_window, panel_window):
        self.widget_window = widget_window
        self.panel_window = panel_window

    def _screen_size(self):
        if pyautogui is not None:
            try:
                size = pyautogui.size()
                return int(size.width), int(size.height)
            except Exception:
                pass
        return 1440, 900

    def start(self):
        threading.Thread(target=self._init_agent, daemon=True).start()
        threading.Thread(target=self._queue_loop, daemon=True).start()

    def _init_agent(self):
        try:
            self.agent = AliceAgent()
            self.agent.start_background_monitoring()
            runtime = self.agent.get_runtime_status()
            backend = runtime["backend"]["backend"]
            model = runtime["backend"]["model"] or "none"
            stt_backend = runtime["stt"]["backend"] or "none"
            trigger_mode = runtime["trigger"]["activate_source"]
            self._update_state(
                backend=f"Model: {backend} ({model}) | STT: {stt_backend}",
                context=f"Sidecar armed in {trigger_mode} mode.",
                status_pill="Ready",
                busy=False,
            )
            self._log("Alice initialized")
        except Exception as exc:
            logger.exception("Alice startup failed")
            self._update_state(status_pill="Degraded", context=str(exc), busy=False)
            self._log(f"Startup error: {exc}")

    def _queue_loop(self):
        while self.running:
            if not self.agent:
                time.sleep(0.15)
                continue
            self._drain_agent_queues()
            time.sleep(0.18)

    def _drain_agent_queues(self):
        while True:
            try:
                status = self.agent.status_queue.get_nowait()
            except queue.Empty:
                break
            self._apply_status(status)

        while True:
            try:
                result = self.agent.result_queue.get_nowait()
            except queue.Empty:
                break
            self._apply_result(result)

        while True:
            try:
                voice_cmd = self.agent.command_queue.get_nowait()
            except queue.Empty:
                break
            self._log(f"[Voice] {voice_cmd}")
            task = self.agent.submit_command(voice_cmd, source="voice")
            self._update_state(
                status_pill="Queued",
                context=f"{task.id} queued from voice.",
                busy=False,
            )

    def _apply_status(self, status: Dict[str, Any]):
        source = status.get("source", "")
        message = status.get("message", "")
        state = str(status.get("state", "idle")).lower()
        signature = f"{source}:{state}:{message}"
        if self.status_history[-1:] == [signature]:
            return
        self.status_history.append(signature)

        updates: Dict[str, Any] = {"context": message}
        if state in {"listening", "recording"}:
            updates["status_pill"] = "Listening"
            updates["busy"] = True
        elif state == "processing":
            updates["status_pill"] = "Thinking"
            updates["busy"] = True
        elif state == "queued":
            updates["status_pill"] = "Queued"
            updates["busy"] = False
        elif state == "degraded":
            updates["status_pill"] = "Degraded"
            updates["busy"] = False
        elif state in {"ready", "idle", "stopped"} and not self.is_manual_listening:
            updates["status_pill"] = "Ready"
            updates["busy"] = False

        self._update_state(**updates)
        self._log(f"[{source}] {message}")

    def _apply_result(self, result: Dict[str, Any]):
        if result.get("type") == "suggestion":
            suggestion = str(result.get("message", "")).strip()
            if suggestion:
                self._update_state(suggestion=self._shorten(suggestion, 96))
            return

        if result.get("type") == "feedback_request":
            payload = {
                "task_id": result.get("task_id", ""),
                "message": result.get("message", "Was that useful?"),
                "command": result.get("command", ""),
            }
            self._update_state(
                pending_feedback=payload,
                reinforce_prompt=None,
                status_pill="Reward",
                context=payload["message"],
                busy=False,
            )
            self.show_panel()
            self._log(f"[Reward] {payload['message']}")
            return

        if result.get("type") == "reinforce_complete":
            message = str(result.get("message", "")).strip() or "Reinforcement complete."
            self._update_state(
                reinforce_prompt=None,
                pending_feedback=None,
                result=self._shorten(message, 96),
                context=self._shorten(message, 180),
                status_pill="Ready",
                busy=False,
            )
            self.hide_panel()
            self._log(f"[Reinforce] {message}")
            return

        if result.get("type") == "task_complete":
            message = str(result.get("message", "")).strip() or "Done"
            self._update_state(
                result=self._shorten(message, 96),
                context=self._shorten(message, 180),
                status_pill="Ready",
                busy=False,
                is_manual_listening=False,
            )
            self._log(f"Alice: {message}")
            return

        message = str(result.get("message", "")).strip() or "Done"
        self.is_manual_listening = False
        self._update_state(
            result=self._shorten(message, 96),
            context="Alice briefly took control to complete that action." if result.get("focus_changed") else self._shorten(message, 180),
            status_pill="Ready",
            listen_hint="Click once to listen",
            busy=False,
            is_manual_listening=False,
        )
        self._log(f"Alice: {message}")

    def toggle_listen(self):
        if not self.agent:
            self._log("Alice is still starting up.")
            return self.get_widget_state()

        state = self.agent.toggle_manual_capture()
        if state.get("recording"):
            self.is_manual_listening = True
            self._update_state(
                status_pill="Listening",
                context="Alice is listening. Click again when you're done speaking.",
                listen_hint="Click again to transcribe",
                busy=True,
                is_manual_listening=True,
            )
        else:
            self.is_manual_listening = False
            if state.get("command"):
                self._update_state(
                    status_pill="Thinking",
                    context="Transcribing and handling your request in the background.",
                    listen_hint="Click once to listen",
                    busy=True,
                    is_manual_listening=False,
                )
                self._log(f"[Manual] {state['command']}")
            else:
                self._update_state(
                    status_pill="Ready",
                    context="No speech captured.",
                    listen_hint="Click once to listen",
                    busy=False,
                    is_manual_listening=False,
                )
        return self.get_widget_state()

    def submit_command(self, command: str):
        command = command.strip()
        if not command:
            return self.get_panel_state()
        if not self.agent:
            self._log("Alice is still starting up.")
            return self.get_panel_state()
        self._log(f"You: {command}")
        task = self.agent.submit_command(command, source="typed")
        self._update_state(
            status_pill="Queued",
            context=f"{task.id} queued in the background.",
            busy=False,
        )
        return self.get_panel_state()

    def submit_feedback(self, task_id: str, reward: str, note: str = ""):
        if not self.agent:
            return self.get_panel_state()
        self.agent.submit_feedback(task_id, reward, note)
        self._update_state(
            pending_feedback=None,
            status_pill="Ready",
            context="Feedback noted.",
            busy=False,
        )
        self.hide_panel()
        return self.get_panel_state()

    def show_reinforce_prompt(self):
        if not self.agent:
            self._log("Alice is still starting up.")
            return self.get_panel_state()
        summary = self.agent.reinforcement_manager.get_pending_summary()
        count = int(summary.get("pending_count", 0))
        seconds = int(summary.get("estimated_seconds", 0))
        message = (
            f"Reinforcement will process {count} feedback item(s) in about {seconds} second(s). "
            "This is the scheduled local learning pass for task decomposition and desktop action selection. Proceed?"
        )
        self._update_state(
            reinforce_prompt={"message": message, "pending_count": count, "estimated_seconds": seconds},
            pending_feedback=None,
            status_pill="Reinforce",
            context=message,
            busy=False,
        )
        self.show_panel()
        self._log("[Reinforce] Prompt opened.")
        return self.get_panel_state()

    def clear_reinforce_prompt(self):
        self._update_state(
            reinforce_prompt=None,
            status_pill="Ready",
            busy=False,
            context="Reinforcement prompt dismissed.",
        )
        self.hide_panel()
        return self.get_panel_state()

    def run_reinforcement(self):
        if not self.agent:
            return self.get_panel_state()
        self._update_state(
            reinforce_prompt=None,
            pending_feedback=None,
            status_pill="Reinforce",
            context="Running scheduled reinforcement on Alice's local feedback queue.",
            busy=True,
        )
        self._log("[Reinforce] Scheduled run started.")

        def _work():
            try:
                self.agent.run_reinforcement_cycle()
            except Exception as exc:
                logger.exception("Reinforcement run failed")
                self._update_state(status_pill="Error", context=str(exc), busy=False)
                self._log(f"Reinforcement error: {exc}")

        threading.Thread(target=_work, daemon=True).start()
        return self.get_panel_state()

    def capture_screen(self):
        if not self.agent:
            self._log("Alice is still starting up.")
            return self.get_panel_state()

        self._update_state(status_pill="Scanning", context="Capturing current screen context.", busy=True)

        def _work():
            try:
                snapshot = self.agent.capture_context_snapshot()
                summary = snapshot.summary or "No OCR text available."
                self._update_state(
                    result=self._shorten(summary, 96),
                    context=self._shorten(summary, 180),
                    status_pill="Ready",
                    busy=False,
                )
                self._log(f"Screen capture: {summary}")
            except Exception as exc:
                logger.exception("Screen capture failed")
                self._update_state(status_pill="Error", context=str(exc), busy=False)
                self._log(f"Screen capture error: {exc}")

        threading.Thread(target=_work, daemon=True).start()
        return self.get_panel_state()

    def get_widget_state(self):
        with self.state_lock:
            return {
                "listen_hint": self.ui_state["listen_hint"],
                "context": self.ui_state["context"],
                "busy": self.ui_state["busy"],
                "is_manual_listening": self.ui_state["is_manual_listening"],
                "x": self.widget_x,
                "y": self.widget_y,
            }

    def get_panel_state(self):
        with self.state_lock:
            return dict(self.ui_state)

    def toggle_panel(self):
        if self.panel_visible:
            self.hide_panel()
        else:
            self._update_state(reinforce_prompt=None)
            self.show_panel()
        return {"panel_visible": self.panel_visible}

    def show_panel(self):
        self.panel_visible = True
        if self.panel_window:
            self._move_panel()
            try:
                self.panel_window.show()
                self.panel_window.restore()
                self.panel_window.bring_to_front()
                self.panel_window.evaluate_js("document.getElementById('command-input').focus();")
            except Exception:
                try:
                    self.panel_window.show()
                except Exception:
                    pass

    def hide_panel(self):
        self.panel_visible = False
        if self.panel_window:
            try:
                self.panel_window.hide()
            except Exception:
                pass
        return {"panel_visible": False}

    def begin_widget_drag(self):
        return {"x": self.widget_x, "y": self.widget_y}

    def set_widget_position(self, x: int, y: int):
        self.widget_x = int(x)
        self.widget_y = int(y)
        if self.widget_window:
            try:
                self.widget_window.move(self.widget_x, self.widget_y)
            except Exception:
                pass
        return {"x": self.widget_x, "y": self.widget_y}

    def _move_panel(self):
        if not self.panel_window:
            return
        screen_width, _screen_height = self._screen_size()
        panel_x = self.widget_x + self.widget_width - self.panel_width
        panel_x = max(16, min(panel_x, screen_width - self.panel_width - 16))
        panel_y = self.widget_y - self.panel_height - self.panel_gap
        try:
            self.panel_window.move(panel_x, panel_y)
        except Exception:
            pass

    def show_from_tray(self, icon=None, item=None):
        if self.tray:
            try:
                self.tray.stop()
            except Exception:
                pass
        self.tray = None
        if self.widget_window:
            try:
                self.widget_window.show()
                self.widget_window.restore()
            except Exception:
                pass

    def quit(self, icon=None, item=None):
        self.running = False
        if self.agent:
            try:
                self.agent.stop_background_monitoring()
            except Exception:
                pass
        if self.tray:
            try:
                self.tray.stop()
            except Exception:
                pass
        try:
            if self.panel_window:
                self.panel_window.destroy()
        except Exception:
            pass
        try:
            if self.widget_window:
                self.widget_window.destroy()
        except Exception:
            pass
        raise SystemExit

    def _create_tray(self):
        img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        draw.rounded_rectangle([8, 10, 56, 54], radius=14, fill=NAVY_1, outline=OAK_1, width=3)
        draw.text((24, 22), "A", fill=OAK_1)
        menu = pystray.Menu(
            pystray.MenuItem("Show Alice", self.show_from_tray, default=True),
            pystray.MenuItem("Exit", self.quit),
        )
        self.tray = pystray.Icon("alice", img, "Alice", menu)
        threading.Thread(target=self.tray.run, daemon=True).start()

    def _update_state(self, **updates):
        with self.state_lock:
            self.ui_state.update(updates)

    def _log(self, message: str):
        timestamp = time.strftime("%H:%M:%S")
        line = f"[{timestamp}] {message}"
        with self.state_lock:
            lines = self.ui_state["logs"].splitlines() if self.ui_state["logs"] else []
            lines.append(line)
            self.ui_state["logs"] = "\n".join(lines[-12:])

    @staticmethod
    def _shorten(text: str, limit: int) -> str:
        text = text.strip()
        if len(text) <= limit:
            return text
        return text[: limit - 3].rstrip() + "..."


class AliceApi:
    def toggle_listen(self):
        return CURRENT_SHELL.toggle_listen()

    def toggle_panel(self):
        return CURRENT_SHELL.toggle_panel()

    def hide_panel(self):
        return CURRENT_SHELL.hide_panel()

    def begin_widget_drag(self):
        return CURRENT_SHELL.begin_widget_drag()

    def set_widget_position(self, x, y):
        return CURRENT_SHELL.set_widget_position(x, y)

    def submit_command(self, command: str):
        return CURRENT_SHELL.submit_command(command)

    def submit_feedback(self, task_id: str, reward: str, note: str = ""):
        return CURRENT_SHELL.submit_feedback(task_id, reward, note)

    def show_reinforce_prompt(self):
        return CURRENT_SHELL.show_reinforce_prompt()

    def clear_reinforce_prompt(self):
        return CURRENT_SHELL.clear_reinforce_prompt()

    def run_reinforcement(self):
        return CURRENT_SHELL.run_reinforcement()

    def capture_screen(self):
        return CURRENT_SHELL.capture_screen()

    def get_widget_state(self):
        return CURRENT_SHELL.get_widget_state()

    def get_panel_state(self):
        return CURRENT_SHELL.get_panel_state()


def main():
    global CURRENT_SHELL

    shell = AliceShell()
    CURRENT_SHELL = shell
    api = AliceApi()

    widget_window = webview.create_window(
        "Alice Widget",
        html=WIDGET_HTML,
        width=shell.widget_width,
        height=shell.widget_height,
        x=shell.widget_x,
        y=shell.widget_y,
        resizable=False,
        on_top=True,
        frameless=True,
        easy_drag=False,
        js_api=api,
    )

    panel_window = webview.create_window(
        "Alice Command",
        html=PANEL_HTML,
        width=shell.panel_width,
        height=shell.panel_height,
        x=shell.widget_x,
        y=shell.widget_y - shell.panel_height - shell.panel_gap,
        resizable=False,
        on_top=True,
        frameless=True,
        hidden=False,
        js_api=api,
    )

    shell.bind_windows(widget_window, panel_window)
    shell._move_panel()
    shell.start()

    def on_widget_loaded():
        try:
            panel_window.hide()
        except Exception:
            pass

    def on_panel_loaded():
        try:
            panel_window.hide()
        except Exception:
            pass

    widget_window.events.loaded += on_widget_loaded
    panel_window.events.loaded += on_panel_loaded
    widget_window.events.closing += lambda: shell.quit()

    webview.start()


if __name__ == "__main__":
    main()
