"""
Hitbox-oriented screen targeting helpers for OCR-driven execution.
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional


@dataclass
class UIHitbox:
    text: str
    left: int
    top: int
    width: int
    height: int
    center_x: int
    center_y: int
    confidence: float = 0.0
    source: str = "ocr"
    kind: str = "line"
    tokens: List[str] = field(default_factory=list)
    tags: List[str] = field(default_factory=list)
    children: List[Dict] = field(default_factory=list)

    def to_dict(self) -> Dict:
        return {
            "text": self.text,
            "left": self.left,
            "top": self.top,
            "width": self.width,
            "height": self.height,
            "center_x": self.center_x,
            "center_y": self.center_y,
            "confidence": self.confidence,
            "source": self.source,
            "kind": self.kind,
            "tokens": list(self.tokens),
            "tags": list(self.tags),
            "children": list(self.children),
        }


def query_tokens(query: str) -> List[str]:
    return [token for token in re.split(r"[^a-z0-9]+", query.lower().strip()) if len(token) > 1]


def contains_query_tokens(text: str, query: str, minimum_matches: int = 2) -> bool:
    lowered = text.lower().strip()
    if not lowered:
        return False
    tokens = query_tokens(query)
    if not tokens:
        return False
    matched = sum(1 for token in tokens if token in lowered)
    required = min(len(tokens), max(1, minimum_matches))
    return matched >= required


def score_text_match(query: str, text: str) -> float:
    q = query.lower().strip()
    t = text.lower().strip()
    if not q or not t:
        return 0.0
    if q == t:
        return 10.0
    score = 0.0
    if q in t:
        score += 6.0
    q_tokens = query_tokens(q)
    text_tokens = {token for token in re.split(r"[^a-z0-9]+", t) if token}
    if not q_tokens:
        return score
    matched = sum(1 for token in q_tokens if token in text_tokens or token in t)
    score += matched * 1.4
    score += difflib.SequenceMatcher(None, q, t).ratio() * 2.0
    if matched == len(q_tokens):
        score += 2.5
    return score


def group_ocr_regions_into_hitboxes(regions: Iterable[Dict]) -> List[Dict]:
    region_list = list(regions)
    if not region_list:
        return []
    ordered = sorted(region_list, key=lambda region: (int(region.get("top", 0)), int(region.get("left", 0))))
    average_height = max(12, int(sum(max(1, int(region.get("height", 0))) for region in ordered) / max(1, len(ordered))))
    line_threshold = max(12, int(average_height * 0.7))
    lines: List[List[Dict]] = []
    for region in ordered:
        center_y = int(region.get("center_y", region.get("top", 0)))
        if not lines:
            lines.append([region])
            continue
        last_line = lines[-1]
        baseline = int(sum(int(item.get("center_y", item.get("top", 0))) for item in last_line) / len(last_line))
        if abs(center_y - baseline) <= line_threshold:
            last_line.append(region)
        else:
            lines.append([region])

    hitboxes: List[Dict] = []
    for line in lines:
        ordered_line = sorted(line, key=lambda region: int(region.get("left", 0)))
        parts: List[str] = []
        previous_right: Optional[int] = None
        confidences = []
        for region in ordered_line:
            text = str(region.get("text", "")).strip()
            if not text:
                continue
            confidences.append(float(region.get("confidence", 0.0) or 0.0))
            current_left = int(region.get("left", 0))
            if previous_right is not None and current_left - previous_right > average_height:
                parts.append(" ")
            parts.append(text)
            previous_right = current_left + int(region.get("width", 0))
        text = "".join(parts).strip()
        if not text:
            continue
        left = min(int(region.get("left", 0)) for region in ordered_line)
        top = min(int(region.get("top", 0)) for region in ordered_line)
        right = max(int(region.get("left", 0)) + int(region.get("width", 0)) for region in ordered_line)
        bottom = max(int(region.get("top", 0)) + int(region.get("height", 0)) for region in ordered_line)
        hitboxes.append(
            UIHitbox(
                text=text,
                left=left,
                top=top,
                width=max(1, right - left),
                height=max(1, bottom - top),
                center_x=left + max(1, right - left) // 2,
                center_y=top + max(1, bottom - top) // 2,
                confidence=(sum(confidences) / len(confidences)) if confidences else 0.0,
                source="ocr",
                kind="line",
                tokens=query_tokens(text),
                children=list(ordered_line),
            ).to_dict()
        )
    return hitboxes


def find_best_hitbox(
    query: str,
    hitboxes: Iterable[Dict],
    *,
    banned_fragments: Iterable[str] = (),
    min_score: float = 0.0,
    left_bias_range: tuple[int, int] | None = None,
    top_bias_range: tuple[int, int] | None = None,
) -> Optional[Dict]:
    candidates = []
    query_lower = query.lower().strip()
    for hitbox in hitboxes:
        text = str(hitbox.get("text", "")).strip()
        lowered = text.lower()
        if not text:
            continue
        if any(fragment in lowered for fragment in banned_fragments):
            continue
        score = score_text_match(query_lower, text)
        if score <= 0:
            continue
        left = int(hitbox.get("left", 0))
        top = int(hitbox.get("top", 0))
        if left_bias_range and left_bias_range[0] <= left <= left_bias_range[1]:
            score += 0.9
        if top_bias_range and top_bias_range[0] <= top <= top_bias_range[1]:
            score += 0.6
        candidates.append((score, hitbox))
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0], reverse=True)
    if candidates[0][0] < min_score:
        return None
    return candidates[0][1]
