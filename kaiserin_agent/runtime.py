"""
Shared runtime contracts for Alice.
"""

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class CapabilityFlags:
    hotword_available: bool = False
    manual_available: bool = True
    ocr_available: bool = False
    ocr_backend: str = "none"
    model_backend: str = "none"
    browser_integration: bool = False
    spotify_integration: bool = False
    desktop_automation: bool = True


@dataclass
class ContextSnapshot:
    active_app: str = ""
    window_title: str = ""
    ocr_text: str = ""
    ocr_regions: List[Dict[str, Any]] = field(default_factory=list)
    ui_hitboxes: List[Dict[str, Any]] = field(default_factory=list)
    summary: str = ""
    last_updated: float = 0.0
    capability_flags: Dict[str, Any] = field(default_factory=dict)
    last_change_score: float = 0.0


@dataclass
class ActionResult:
    success: bool
    message: str
    focus_changed: bool = False
    restored_focus: bool = False
    target_app: str = ""
    user_visible_effects: List[str] = field(default_factory=list)
    followup_text: str = ""
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class Suggestion:
    suggestion_text: str
    confidence: float
    action_hint: str = ""


@dataclass
class AssistantState:
    widget_state: str = "collapsed"
    voice_state: str = "idle"
    screen_state: str = "idle"
    model_state: str = "disconnected"
    active_task: str = ""
    latest_result: str = ""
    latest_suggestion: Optional[Suggestion] = None
    focus_policy: str = "brief_focus_allowed"
