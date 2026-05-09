"""
Alice Agent - Voice-triggered friction-reducing assistant.
"""

__version__ = "0.1.0"
__author__ = "Project Agent"

from .agent import AliceAgent
from .runtime import ActionResult, AssistantState, CapabilityFlags, ContextSnapshot, Suggestion
from .config import *

__all__ = ["AliceAgent", "ActionResult", "AssistantState", "CapabilityFlags", "ContextSnapshot", "Suggestion"]
