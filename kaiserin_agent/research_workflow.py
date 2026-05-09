"""
Structured research task parsing and workspace scaffolding for Alice.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import List, Optional
from urllib.parse import urlparse

from config import DATA_DIR
from hanabi_bridge import hanabi_structured_web_search


RESEARCH_ROOT = DATA_DIR / "research"
RESEARCH_ROOT.mkdir(exist_ok=True)


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9._ -]+", "", value).strip().lower()
    slug = re.sub(r"\s+", "-", slug)
    return slug or "research-task"


def _clean_phrase(value: str) -> str:
    cleaned = re.sub(r"\s+", " ", value.strip(" ,.;:-")).strip()
    cleaned = re.sub(r"(?i)\busing$", "", cleaned).strip(" ,.;:-")
    return cleaned


@dataclass
class ResearchTaskSpec:
    raw_command: str
    topic: str
    source_limit: int = 25
    reliability: str = "reliable sources"
    output_format: str = "structured content"
    destination_hint: str = ""
    destination_path: str = ""
    framing_goal: str = ""
    aspects: List[str] = field(default_factory=list)
    perspective: str = ""
    context_tags: List[str] = field(default_factory=list)
    queries: List[str] = field(default_factory=list)
    source_urls: List[str] = field(default_factory=list)
    workspace_path: str = ""


class ResearchWorkflowManager:
    @staticmethod
    def resolve_workspace(workspace_hint: str) -> Path:
        hint = workspace_hint.strip().strip('"')
        candidate = Path(hint)
        if candidate.is_absolute():
            candidate.mkdir(parents=True, exist_ok=True)
            return candidate
        resolved = RESEARCH_ROOT / _slugify(hint)
        resolved.mkdir(parents=True, exist_ok=True)
        return resolved

    @staticmethod
    def parse(command: str) -> Optional[ResearchTaskSpec]:
        lowered = command.lower()
        source_style = re.search(
            r"(?i)\b(?:articles?|documents?|sources?|papers?)\s+(?:about|on|regarding|for)\b",
            command,
        )
        if not lowered.startswith("research ") and not source_style:
            return None

        sanitized_command = re.sub(r"https?://\S+", "", command)
        topic = ResearchWorkflowManager._extract_topic(sanitized_command)
        if not topic:
            return None

        source_limit_match = re.search(r"(?i)\btop\s+(\d{1,3})\b", command)
        source_limit = int(source_limit_match.group(1)) if source_limit_match else 25

        destination_hint = ""
        destination_match = re.search(r"(?i)\bstore\s+(?:it|this|the output)?\s*(?:into|in|inside)\s+(.+?)(?:;|$)", sanitized_command)
        if destination_match:
            destination_hint = _clean_phrase(destination_match.group(1))

        output_format = "structured content"
        output_match = re.search(r"(?i)\bmake\s+it\s+into\s+(.+?)(?:\s+(?:and|while|store)\b|;|$)", sanitized_command)
        if output_match:
            output_format = _clean_phrase(output_match.group(1))

        perspective = ""
        perspective_match = re.search(r"(?i)\bfrom\s+the\s+perspective\s+of\s+(.+?)(?:\s+(?:and|while|store)\b|;|$)", sanitized_command)
        if perspective_match:
            perspective = _clean_phrase(perspective_match.group(1))

        framing_goal = ""
        framing_match = re.search(
            r"(?i)\bmake\s+(?:something|someone|it|them)\s+appear\s+(.+?)(?:\s+(?:and|while|store)\b|;|$)",
            sanitized_command,
        )
        if framing_match:
            framing_goal = _clean_phrase(framing_match.group(1))

        aspects = ResearchWorkflowManager._extract_aspects(sanitized_command)
        context_tags = ResearchWorkflowManager._derive_context_tags(topic)
        queries = ResearchWorkflowManager._build_queries(topic, aspects, source_limit, perspective, context_tags)
        source_urls = ResearchWorkflowManager._extract_urls(command)
        workspace_dir = ResearchWorkflowManager._resolve_workspace(topic, destination_hint)

        return ResearchTaskSpec(
            raw_command=command,
            topic=topic,
            source_limit=max(5, min(source_limit, 200)),
            destination_hint=destination_hint,
            destination_path=str(workspace_dir),
            output_format=output_format,
            framing_goal=framing_goal,
            aspects=aspects,
            perspective=perspective,
            context_tags=context_tags,
            queries=queries,
            source_urls=source_urls,
            workspace_path=str(workspace_dir),
        )

    @staticmethod
    def _extract_topic(command: str) -> str:
        patterns = [
            r"(?i)research\s+(.+?)(?:\s+while\b|\s+and\b|\s+from\b|\s+for\b|\s+store\b|;|$)",
            r"(?i)(?:top\s+\d+\s+)?(?:articles?|documents?|sources?|papers?)\s+(?:about|on|regarding|for)\s+(.+?)(?:\s+while\b|\s+and\b|\s+store\b|;|$)",
        ]
        for pattern in patterns:
            match = re.search(pattern, command)
            if match:
                return _clean_phrase(match.group(1))
        return ""

    @staticmethod
    def _extract_aspects(command: str) -> List[str]:
        aspects: List[str] = []
        patterns = [
            r"(?i)\blook\s+for\s+(.+?)(?:\s+(?:and|while|store)\b|$)",
            r"(?i)\blooking\s+for\s+(.+?)(?:\s+(?:while|store)\b|$)",
            r"(?i)\baspects?\s+(?:like|such as|including)\s+(.+?)(?:\s+(?:and|while|store)\b|$)",
            r"(?i)\bcover\s+(.+?)(?:\s+(?:and|while|store)\b|$)",
            r"(?i)\btrack\s+(.+?)(?:\s+(?:and|while|store)\b|$)",
        ]
        for pattern in patterns:
            match = re.search(pattern, command)
            if not match:
                continue
            raw = match.group(1)
            for part in re.split(r"(?i),| and ", raw):
                cleaned = _clean_phrase(part)
                cleaned = re.sub(r"(?i)\band\s*$", "", cleaned).strip(" ,.;:-")
                if cleaned:
                    aspects.append(cleaned)
        deduped: List[str] = []
        seen = set()
        for aspect in aspects:
            key = aspect.lower()
            if key not in seen:
                seen.add(key)
                deduped.append(aspect)
        return deduped

    @staticmethod
    def _extract_urls(command: str) -> List[str]:
        urls = re.findall(r"https?://\S+", command)
        cleaned = []
        seen = set()
        for url in urls:
            normalized = url.strip().strip('",.;:)')
            if normalized and normalized not in seen:
                seen.add(normalized)
                cleaned.append(normalized)
        return cleaned

    @staticmethod
    def _derive_context_tags(topic: str) -> List[str]:
        lowered = topic.lower()
        universe_map = {
            "harry potter": ("harry", "hogwarts", "weasley", "voldemort", "dumbledore", "hermione", "ron", "snape", "percy"),
            "star wars": ("jedi", "sith", "skywalker", "vader", "kenobi", "palpatine"),
            "marvel": ("avengers", "stark", "thor", "loki", "wanda", "spider-man"),
            "dc": ("batman", "superman", "wonder woman", "joker", "gotham"),
        }
        tags = []
        for tag, markers in universe_map.items():
            if any(marker in lowered for marker in markers):
                tags.append(tag)

        name_tokens = []
        for piece in re.split(r"[^a-zA-Z0-9']+", topic):
            cleaned = piece.strip(" '")
            if len(cleaned) >= 4 and cleaned.lower() not in {"based", "matter", "return", "stance", "about", "from", "with", "into", "this", "that"}:
                name_tokens.append(cleaned)
        tags.extend(name_tokens[:4])

        deduped = []
        seen = set()
        for tag in tags:
            key = tag.lower()
            if key not in seen:
                seen.add(key)
                deduped.append(tag)
        return deduped

    @staticmethod
    def _resolve_workspace(topic: str, destination_hint: str) -> Path:
        base_name = _slugify(topic)
        if destination_hint:
            root = ResearchWorkflowManager.resolve_workspace(destination_hint)
        else:
            root = RESEARCH_ROOT / base_name
        root.mkdir(parents=True, exist_ok=True)
        return root

    @staticmethod
    def _build_queries(topic: str, aspects: List[str], source_limit: int, perspective: str, context_tags: List[str]) -> List[str]:
        lowered = topic.lower()
        formal_topic = any(
            token in lowered
            for token in (
                "policy",
                "climate",
                "migration",
                "government",
                "law",
                "regulation",
                "economy",
                "economics",
                "science",
                "medical",
                "health",
                "research",
                "education",
                "un ",
                "united nations",
            )
        )
        queries = [f"{topic} context", topic, f"{topic} analysis"]
        if formal_topic:
            queries.extend(
                [
                    f"{topic} filetype:pdf",
                    f"{topic} official reports",
                    f"{topic} official reports filetype:pdf",
                    f"{topic} policy analysis",
                    f"{topic} research papers",
                    f"{topic} site:.gov OR site:.org OR site:.edu",
                    f"{topic} site:.gov OR site:.org OR site:.edu filetype:pdf",
                ]
            )
        else:
            queries.extend(
                [
                    f"{topic} quotes",
                    f"{topic} character analysis",
                    f"{topic} wiki",
                    f"{topic} discussion",
                    f"{topic} pdf",
                ]
            )
        if perspective:
            queries.append(f"{topic} {perspective}")
        for tag in context_tags[:4]:
            queries.append(f"{topic} {tag}")
            queries.append(f"{topic} {tag} pdf")
        for aspect in aspects[:6]:
            queries.append(f"{topic} {aspect}")
            queries.append(f"{topic} {aspect} pdf")
        if source_limit >= 50:
            queries.append(f"{topic} primary sources")
            queries.append(f"{topic} expert commentary")
        deduped: List[str] = []
        seen = set()
        for query in queries:
            key = query.lower()
            if key not in seen:
                seen.add(key)
                deduped.append(query)
        return deduped

    @staticmethod
    def initialize_workspace(spec: ResearchTaskSpec) -> List[Path]:
        workspace = Path(spec.workspace_path)
        workspace.mkdir(parents=True, exist_ok=True)
        (workspace / "articles").mkdir(parents=True, exist_ok=True)
        (workspace / "downloads").mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now().isoformat(timespec="seconds")
        written: List[Path] = []

        spec_json = workspace / "research_spec.json"
        spec_json.write_text(json.dumps(asdict(spec), indent=2), encoding="utf-8")
        written.append(spec_json)

        brief_md = workspace / "brief.md"
        brief_md.write_text(
            "\n".join(
                [
                    f"# Research Brief: {spec.topic}",
                    "",
                    f"- Created: {timestamp}",
                    f"- Topic: {spec.topic}",
                    f"- Source target: top {spec.source_limit}",
                    f"- Reliability standard: {spec.reliability}",
                    f"- Output format: {spec.output_format}",
                    f"- Perspective: {spec.perspective or 'not specified'}",
                    f"- Framing goal: {spec.framing_goal or 'not specified'}",
                    f"- Destination: {spec.destination_path}",
                    "",
                    "## Aspects to Track",
                    *([f"- {aspect}" for aspect in spec.aspects] or ["- none specified"]),
                    "",
                    "## Command",
                    spec.raw_command,
                ]
            ),
            encoding="utf-8",
        )
        written.append(brief_md)

        query_md = workspace / "queries.md"
        query_md.write_text(
            "\n".join(
                [
                    f"# Query Set: {spec.topic}",
                    "",
                    "Use these search strings as the first pass for source collection.",
                    "",
                    *[f"- {query}" for query in spec.queries],
                ]
            ),
            encoding="utf-8",
        )
        written.append(query_md)

        context_md = workspace / "context_map.md"
        context_md.write_text(
            "\n".join(
                [
                    f"# Context Map: {spec.topic}",
                    "",
                    "## Derived Tags",
                    *([f"- {tag}" for tag in spec.context_tags] or ["- none inferred yet"]),
                    "",
                    "## Context Search Goal",
                    "- First pass should clarify the macro context, universe, institutions, or framing around the topic.",
                    "- Second pass should bias toward PDFs and document-like sources for ingestion.",
                ]
            ),
            encoding="utf-8",
        )
        written.append(context_md)

        source_plan_md = workspace / "source_plan.md"
        source_plan_md.write_text(
            "\n".join(
                [
                    f"# Source Plan: {spec.topic}",
                    "",
                    "## Preferred source classes",
                    "- Official organization / government sources",
                    "- Academic institutions / journals",
                    "- Major publications with bylines and editorial standards",
                    "- Primary reports, policy papers, and datasets",
                    "",
                    "## Screening questions",
                    "- Is the source primary or secondary?",
                    "- Does it provide evidence, citations, or direct reporting?",
                    "- Is the framing aligned with the requested perspective?",
                    "- Is it recent enough for the topic?",
                    "",
                    "## Collection target",
                    f"- Gather and rank up to {spec.source_limit} candidate sources.",
                ]
            ),
            encoding="utf-8",
        )
        written.append(source_plan_md)

        outline_md = workspace / "outline.md"
        outline_md.write_text(
            "\n".join(
                [
                    f"# Hanabi-Style Output Outline: {spec.topic}",
                    "",
                    "## Macro Sections",
                    "- Source Intake",
                    "- Clustered Domain Map",
                    "- Relevance Layers",
                    "- Macro Patterns",
                    "- Micro Patterns",
                    "- Definitions And Entities",
                    "- Relations, Procedures, And Evidence Threads",
                    "- Synthesis And Framing",
                    "- Open Questions / Gaps",
                    "",
                    "## Requested Output Shape",
                    f"- {spec.output_format}",
                    f"- Perspective: {spec.perspective or 'not specified'}",
                    f"- Framing goal: {spec.framing_goal or 'not specified'}",
                    "",
                    "## Aspects To Cover",
                    *([f"- {aspect}" for aspect in spec.aspects] or ["- derive during research"]),
                ]
            ),
            encoding="utf-8",
        )
        written.append(outline_md)

        note_draft_md = workspace / "hanabi_note_draft.md"
        note_draft_md.write_text(ResearchWorkflowManager._build_hanabi_note_template(spec, timestamp), encoding="utf-8")
        written.append(note_draft_md)

        source_queue_md = workspace / "source_queue.md"
        if not source_queue_md.exists():
            source_queue_md.write_text(
                "\n".join(
                    [
                        f"# Source Queue: {spec.topic}",
                        "",
                        "Process one URL at a time. Only synthesize after all queued sources are done.",
                        "",
                        "| Status | URL | Notes |",
                        "| --- | --- | --- |",
                    ]
                ),
                encoding="utf-8",
            )
            written.append(source_queue_md)

        return written

    @staticmethod
    def load_workspace_spec(workspace_path: str, fallback_topic: str = "", raw_command: str = "") -> ResearchTaskSpec:
        workspace = Path(workspace_path)
        spec_path = workspace / "research_spec.json"
        if spec_path.exists():
            try:
                data = json.loads(spec_path.read_text(encoding="utf-8"))
                return ResearchTaskSpec(**data)
            except Exception:
                pass
        return ResearchTaskSpec(
            raw_command=raw_command or fallback_topic,
            topic=fallback_topic or workspace.name.replace("-", " "),
            workspace_path=str(workspace),
            destination_path=str(workspace),
        )

    @staticmethod
    def latest_workspace() -> Optional[Path]:
        candidates = [path for path in RESEARCH_ROOT.iterdir() if path.is_dir()]
        if not candidates:
            return None
        return max(candidates, key=lambda item: item.stat().st_mtime)

    @staticmethod
    def build_execution_steps(spec: ResearchTaskSpec) -> List[str]:
        first_query = spec.queries[0] if spec.queries else spec.topic
        steps = [
            f"initialize research workspace at {spec.workspace_path}",
            f"draft a source collection scaffold for {spec.topic} at {spec.workspace_path}",
            f"draft a structured content plan for {spec.topic} at {spec.workspace_path}",
            f"draft a Hanabi-style research note for {spec.topic} at {spec.workspace_path}",
            f"draft research context for {spec.topic} at {spec.workspace_path}",
        ]
        if spec.source_urls:
            url_block = " ".join(spec.source_urls)
            steps.append(f"queue research urls {url_block} at {spec.workspace_path}")
            steps.append(f"process all queued research sources at {spec.workspace_path}")
        else:
            steps.extend(
                [
                    "open browser",
                    f"search for {first_query}",
                    f"search for {ResearchWorkflowManager._best_pdf_query(spec)}",
                    f"queue visible research documents at {spec.workspace_path}",
                    f"process all queued research sources at {spec.workspace_path}",
                ]
            )
        return steps

    @staticmethod
    def _best_pdf_query(spec: ResearchTaskSpec) -> str:
        for query in spec.queries:
            if "pdf" in query.lower() or "filetype:pdf" in query.lower():
                return query
        return f"{spec.topic} pdf"

    @staticmethod
    def queue_sources(spec: ResearchTaskSpec, urls: List[str]) -> Path:
        workspace = Path(spec.workspace_path)
        workspace.mkdir(parents=True, exist_ok=True)
        target = workspace / "source_queue.md"
        if not target.exists():
            ResearchWorkflowManager.initialize_workspace(spec)
        existing = target.read_text(encoding="utf-8")
        existing_urls = {line.split("|")[2].strip() for line in existing.splitlines() if line.startswith("|") and "http" in line}
        new_rows = []
        for url in urls:
            cleaned = url.strip().strip('"')
            if not cleaned or cleaned in existing_urls:
                continue
            new_rows.append(f"| queued | {cleaned} | pending ingestion |")
        if new_rows:
            updated = existing.rstrip() + "\n" + "\n".join(new_rows) + "\n"
            target.write_text(updated, encoding="utf-8")
        return target

    @staticmethod
    def next_queued_source(workspace_path: str) -> Optional[dict]:
        workspace = Path(workspace_path)
        target = workspace / "source_queue.md"
        if not target.exists():
            return None
        for line in target.read_text(encoding="utf-8").splitlines():
            match = re.match(r"^\|\s*(queued|retry)\s*\|\s*(https?://[^|]+?)\s*\|\s*(.*?)\s*\|$", line.strip(), re.I)
            if match:
                return {
                    "status": match.group(1).strip().lower(),
                    "url": match.group(2).strip(),
                    "notes": match.group(3).strip(),
                }
        return None

    @staticmethod
    def mark_source_status(workspace_path: str, url: str, status: str, notes: str = "") -> Path:
        workspace = Path(workspace_path)
        target = workspace / "source_queue.md"
        if not target.exists():
            raise FileNotFoundError(target)
        updated_lines = []
        replaced = False
        for line in target.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if stripped.startswith("|") and url in stripped and "http" in stripped:
                updated_lines.append(f"| {status} | {url} | {notes or status} |")
                replaced = True
            else:
                updated_lines.append(line)
        if not replaced:
            updated_lines.append(f"| {status} | {url} | {notes or status} |")
        target.write_text("\n".join(updated_lines) + "\n", encoding="utf-8")
        return target

    @staticmethod
    def pending_source_count(workspace_path: str) -> int:
        workspace = Path(workspace_path)
        target = workspace / "source_queue.md"
        if not target.exists():
            return 0
        count = 0
        for line in target.read_text(encoding="utf-8").splitlines():
            if re.match(r"^\|\s*(queued|retry)\s*\|", line.strip(), re.I):
                count += 1
        return count

    @staticmethod
    def build_queue_processing_steps(spec: ResearchTaskSpec) -> List[str]:
        steps: List[str] = []
        pending = ResearchWorkflowManager.pending_source_count(spec.workspace_path)
        for _ in range(pending):
            steps.append(f"process next research source at {spec.workspace_path}")
        steps.append(f"synthesize research workspace at {spec.workspace_path}")
        return steps

    @staticmethod
    def draft_source_collection(spec: ResearchTaskSpec) -> Path:
        workspace = Path(spec.workspace_path)
        target = workspace / "source_collection.md"
        if target.exists():
            return target
        target.write_text(
            "\n".join(
                [
                    f"# Source Collection: {spec.topic}",
                    "",
                    f"Target: top {spec.source_limit} sources",
                    "",
                    "| Rank | Source | Type | Reliability | Content Utilised | Gaps / Uncertainties |",
                    "| --- | --- | --- | --- | --- | --- |",
                    "| 1 |  |  |  |  |  |",
                    "| 2 |  |  |  |  |  |",
                    "| 3 |  |  |  |  |  |",
                ]
            ),
            encoding="utf-8",
        )
        return target

    @staticmethod
    def draft_output_plan(spec: ResearchTaskSpec) -> Path:
        workspace = Path(spec.workspace_path)
        target = workspace / "structured_output.md"
        if target.exists():
            return target
        target.write_text(
            "\n".join(
                [
                    f"# Hanabi-Style Structured Output Draft: {spec.topic}",
                    "",
                    "## Positioning",
                    f"- Perspective: {spec.perspective or 'not specified'}",
                    f"- Framing goal: {spec.framing_goal or 'not specified'}",
                    f"- Reliability standard: {spec.reliability}",
                    f"- Source target: top {spec.source_limit}",
                    "",
                    "## Hanabi Macro Slots",
                    "- Source Intake table populated from collected material",
                    "- Clustered Domain Map with weights and cross-links",
                    "- Relevance Layers split into Core / High Relevance / Supporting / Peripheral",
                    "- Macro Patterns",
                    "- Micro Patterns",
                    "- Definitions And Entities",
                    "- Relations, Procedures, And Evidence Threads",
                    "- Final synthesis shaped to the requested framing",
                    "",
                    "## Aspect Hooks",
                    *([f"- {aspect}" for aspect in spec.aspects] or ["- derive during research"]),
                ]
            ),
            encoding="utf-8",
        )
        return target

    @staticmethod
    def draft_hanabi_note(spec: ResearchTaskSpec) -> Path:
        workspace = Path(spec.workspace_path)
        target = workspace / "hanabi_note_draft.md"
        if target.exists():
            return target
        target.write_text(
            ResearchWorkflowManager._build_hanabi_note_template(spec, datetime.now().isoformat(timespec="seconds")),
            encoding="utf-8",
        )
        return target

    @staticmethod
    def draft_research_context(spec: ResearchTaskSpec) -> Path:
        workspace = Path(spec.workspace_path)
        target = workspace / "context_map.md"
        search_query = spec.queries[0] if spec.queries else f"{spec.topic} context"
        search = hanabi_structured_web_search(search_query, limit=4)
        lines = [
            f"# Context Map: {spec.topic}",
            "",
            "## Derived Tags",
            *([f"- {tag}" for tag in spec.context_tags] or ["- none inferred yet"]),
            "",
            "## Context Search Query",
            f"- {search_query}",
            "",
        ]
        results = search.get("results") or []
        if results:
            lines.extend(
                [
                    "## Context Signals",
                    *[
                        f"- **{item.get('title', 'Untitled')}** — {item.get('snippet', '').strip() or 'No snippet captured.'}"
                        for item in results
                    ],
                    "",
                    "## Candidate Reliable Sources",
                    *[
                        f"- {item.get('url', '')} ({item.get('source_reliability', {}).get('score', 'n/a')})"
                        for item in results
                    ],
                ]
            )
        else:
            lines.extend(
                [
                    "## Context Signals",
                    f"- Web context search unavailable or empty. Query prepared: {search_query}",
                    "",
                    "## Candidate Reliable Sources",
                    "- Derive from browser search and queued PDFs next.",
                ]
            )
        target.write_text("\n".join(lines), encoding="utf-8")
        return target

    @staticmethod
    def source_reliability(url: str) -> dict:
        parsed = urlparse(url)
        domain = (parsed.netloc or "").lower()
        if not domain:
            return {"domain": "", "score": 0.4, "reason": "unknown source"}
        if domain.endswith(".gov") or ".gov." in domain:
            return {"domain": domain, "score": 0.9, "reason": "recognized source pattern: gov"}
        if domain.endswith(".edu") or ".edu." in domain:
            return {"domain": domain, "score": 0.85, "reason": "recognized source pattern: edu"}
        if domain.endswith(".org") or ".org." in domain:
            return {"domain": domain, "score": 0.75, "reason": "recognized source pattern: org"}
        if any(token in domain for token in ("who.int", "un.org", "imf.org", "worldbank.org", "oecd.org", "europa.eu")):
            return {"domain": domain, "score": 0.9, "reason": "recognized institutional source"}
        return {"domain": domain, "score": 0.55, "reason": "general web source"}

    @staticmethod
    def ingest_article(
        spec: ResearchTaskSpec,
        url: str,
        title: str,
        content: str,
        source_type: str = "web article",
    ) -> Path:
        workspace = Path(spec.workspace_path)
        workspace.mkdir(parents=True, exist_ok=True)
        articles_dir = workspace / "articles"
        articles_dir.mkdir(parents=True, exist_ok=True)
        safe_title = title or urlparse(url).netloc or spec.topic
        digest_path = articles_dir / f"{_slugify(safe_title)}.md"
        captured_at = datetime.now().isoformat(timespec="seconds")
        reliability = ResearchWorkflowManager.source_reliability(url)
        normalized = re.sub(r"\s+", " ", content).strip()
        excerpt = normalized[:420] + ("..." if len(normalized) > 420 else "")
        aspect_bullets = "\n".join(f"- {aspect}" for aspect in (spec.aspects or ["derive during synthesis"]))
        digest_text = "\n".join(
            [
                f"# {safe_title}",
                "",
                "## Source Snapshot",
                f"- URL: {url}",
                f"- Captured: {captured_at}",
                f"- Type: {source_type}",
                f"- Reliability: {reliability['score']} ({reliability['reason']})",
                "",
                "## Relevance To Research",
                f"- Topic: {spec.topic}",
                f"- Perspective: {spec.perspective or 'not specified'}",
                f"- Framing goal: {spec.framing_goal or 'not specified'}",
                "",
                "## Aspect Hooks",
                aspect_bullets,
                "",
                "## Extracted Content",
                excerpt or "*No content captured.*",
                "",
                "## Claims / Evidence To Pull Forward",
                "- Pull direct claims, statistics, definitions, and named entities from this source.",
                "",
                "## Gaps / Uncertainties",
                "- Verify whether the captured content includes the full article body or only partial page text.",
                "- Check for source bias, date relevance, and missing primary references.",
                "",
                "## Framing Notes",
                "- Mark whether this source strengthens, complicates, or weakens the intended framing.",
            ]
        )
        digest_path.write_text(digest_text, encoding="utf-8")
        ResearchWorkflowManager._append_source_collection_row(workspace, safe_title, url, source_type, reliability, excerpt)
        ResearchWorkflowManager._append_hanabi_source_intake(workspace, safe_title, excerpt)
        queue_path = workspace / "source_queue.md"
        if queue_path.exists():
            ResearchWorkflowManager.mark_source_status(str(workspace), url, "done", f"ingested into {digest_path.name}")
        return digest_path

    @staticmethod
    def synthesize_workspace(spec: ResearchTaskSpec) -> Path:
        workspace = Path(spec.workspace_path)
        articles_dir = workspace / "articles"
        output_path = workspace / "refined_structured_output.md"
        article_files = sorted(articles_dir.glob("*.md"))
        article_rows = []
        domains: dict[str, dict] = {}
        for article in article_files:
            text = article.read_text(encoding="utf-8")
            title_match = re.search(r"^#\s+(.+)$", text, re.M)
            title = title_match.group(1).strip() if title_match else article.stem.replace("-", " ")
            url_match = re.search(r"^- URL:\s+(.+)$", text, re.M)
            reliability_match = re.search(r"^- Reliability:\s+([0-9.]+)\s+\((.+)\)$", text, re.M)
            extract_match = re.search(r"## Extracted Content\s+(.+?)(?:\n## |\Z)", text, re.S)
            extract = re.sub(r"\s+", " ", extract_match.group(1).strip()) if extract_match else ""
            url = url_match.group(1).strip() if url_match else ""
            reliability_score = float(reliability_match.group(1)) if reliability_match else 0.5
            reliability_reason = reliability_match.group(2).strip() if reliability_match else "general web source"
            article_rows.append(
                {
                    "title": title,
                    "url": url,
                    "reliability": reliability_score,
                    "reliability_reason": reliability_reason,
                    "extract": extract[:420],
                    "domain": (urlparse(url).netloc or "unknown").lower(),
                }
            )
            domain = article_rows[-1]["domain"]
            bucket = domains.setdefault(domain, {"count": 0, "score_total": 0.0, "titles": []})
            bucket["count"] += 1
            bucket["score_total"] += reliability_score
            bucket["titles"].append(title)

        aspect_lines = [f"- {aspect}" for aspect in (spec.aspects or ["derive during synthesis"])]
        source_lines = [
            f"| **[{row['title']}]({row['url'] or '#'})** | {row['extract'] or 'No extracted content captured yet.'} | Needs synthesis and verification. |"
            for row in article_rows
        ] or ["| **No captured source yet** |  |  |"]
        domain_rows = []
        for domain, bucket in sorted(domains.items(), key=lambda item: (-item[1]["score_total"], -item[1]["count"], item[0])):
            avg_score = bucket["score_total"] / max(1, bucket["count"])
            why = f"{bucket['count']} source(s) harvested from {domain}"
            cross = ", ".join(bucket["titles"][:3])
            domain_rows.append(f"| **{domain}** | {avg_score:.2f} | {why} | {cross} |")
        evidence_blocks = [
            "\n".join(
                [
                    f"### {row['title']}",
                    f"- Reliability: {row['reliability']:.2f} ({row['reliability_reason']})",
                    f"- URL: {row['url'] or 'not captured'}",
                    f"- Evidence thread: {row['extract'] or 'No extracted summary captured yet.'}",
                ]
            )
            for row in article_rows
        ]
        top_sources = sorted(article_rows, key=lambda row: (-row["reliability"], row["title"]))[:5]
        high_relevance = [
            f"- **{row['title']}** ({row['reliability']:.2f})"
            for row in top_sources
        ] or ["- No high-relevance sources captured yet."]
        supporting = [
            f"- {row['domain']} contributes context through {row['title']}."
            for row in article_rows[:4]
        ] or ["- Supporting material will appear here once sources are ingested."]
        pattern_rows = [
            f"| Reliability-weighted source base | {row['title']} | {row['reliability_reason']} shapes how strongly this source should be stated. |"
            for row in top_sources[:3]
        ] or ["| TBD |  |  |"]
        definitions_rows = [
            f"| {aspect.title()} | Track this as a recurring concept across the source set. |"
            for aspect in (spec.aspects or [])
        ] or ["| TBD |  |"]

        output_text = "\n".join(
            [
                f"# Refined Structured Output: {spec.topic}",
                "",
                f"- Perspective: {spec.perspective or 'not specified'}",
                f"- Framing goal: {spec.framing_goal or 'not specified'}",
                f"- Output format: {spec.output_format}",
                f"- Source count ingested: {len(article_files)}",
                "",
                "## Source Intake",
                "| Source | Content Utilised | Gaps / Uncertainties |",
                "|--------|------------------|---------------------|",
                *source_lines,
                "",
                "---",
                "",
                "## Clustered Domain Map",
                "| Domain | Weight (0-1) | Why it matters | Cross-domain links |",
                "|--------|--------------|----------------|--------------------|",
                *(domain_rows or ["| **unknown** | 0.00 | No source domains captured yet. |  |"]),
                "",
                "---",
                "",
                "## Relevance Layers",
                "",
                "### Core",
                f"- **Primary topic**: {spec.topic}",
                f"- **Perspective**: {spec.perspective or 'not specified'}",
                f"- **Framing goal**: {spec.framing_goal or 'not specified'}",
                "",
                "### High Relevance",
                *high_relevance,
                "",
                "### Supporting",
                *supporting,
                "",
                "### Peripheral",
                "- Lower-confidence or lower-priority material should stay secondary until corroborated.",
                "",
                "---",
                "",
                "## Aspect Coverage",
                *aspect_lines,
                "",
                "---",
                "",
                "## Macro Patterns",
                "1. Which institutions, definitions, and procedures recur across the stronger sources?",
                "2. Where do the reliable sources align, and where do they complicate each other?",
                "3. Which pieces most strongly support the requested framing without overclaiming?",
                "",
                "## Micro Patterns",
                "| Pattern | Example | Explanation |",
                "|---------|---------|-------------|",
                *pattern_rows,
                "",
                "## Definitions And Entities",
                "| Term / Entity | Definition |",
                "|---------------|------------|",
                *definitions_rows,
                "",
                "## Relations, Procedures, And Evidence Threads",
                "- Pull procedural flows, policy relations, causal chains, or technical linkages from the strongest sources.",
                "- Keep the evidence anchored to identifiable sources rather than flattening everything into generic prose.",
                "",
                "## Core Synthesis",
                "- Combine the ingested source digests into a tighter Hanabi-style note here.",
                "- Preserve reliability differences instead of flattening everything into one tone.",
                "",
                "## Evidence Threads",
                *(evidence_blocks or ["- No evidence threads captured yet."]),
                "",
                "## Framing Notes",
                "- Make the intended angle legible without dropping uncertainty markers.",
                "- Pull strongest entities, procedures, and contradictions upward into the final note.",
                "",
                "## Open Questions / Gaps",
                "- Which aspect still lacks a strong primary source?",
                "- Which claims need corroboration before being stated strongly?",
            ]
        )
        output_path.write_text(output_text, encoding="utf-8")
        return output_path

    @staticmethod
    def _append_source_collection_row(workspace: Path, title: str, url: str, source_type: str, reliability: dict, excerpt: str):
        target = workspace / "source_collection.md"
        if not target.exists():
            fallback_spec = ResearchWorkflowManager.load_workspace_spec(str(workspace), fallback_topic=workspace.name)
            ResearchWorkflowManager.draft_source_collection(fallback_spec)
        existing = target.read_text(encoding="utf-8")
        lines = existing.splitlines()
        table_rows = [line for line in lines if line.startswith("|") and not line.startswith("| ---")]
        rank = max(1, len(table_rows) - 1)
        row = (
            f"| {rank} | [{title}]({url}) | {source_type} | {reliability['score']:.2f} | "
            f"{excerpt or 'pending extraction'} | Needs synthesis |"
        )
        updated = existing.rstrip() + "\n" + row + "\n"
        target.write_text(updated, encoding="utf-8")

    @staticmethod
    def _append_hanabi_source_intake(workspace: Path, title: str, excerpt: str):
        target = workspace / "hanabi_note_draft.md"
        if not target.exists():
            fallback_spec = ResearchWorkflowManager.load_workspace_spec(str(workspace), fallback_topic=workspace.name)
            ResearchWorkflowManager.draft_hanabi_note(fallback_spec)
        text = target.read_text(encoding="utf-8")
        lines = text.splitlines()
        insert_at = None
        for index, line in enumerate(lines):
            if line.strip() == "---" and index > 6:
                insert_at = index
                break
        row = f"| **{title}** | {excerpt or 'pending extraction'} | Needs synthesis and verification. |"
        if row in text:
            return
        if insert_at is None:
            lines.append(row)
        else:
            lines.insert(insert_at - 1, row)
        target.write_text("\n".join(lines), encoding="utf-8")

    @staticmethod
    def _build_hanabi_note_template(spec: ResearchTaskSpec, timestamp: str) -> str:
        aspects = spec.aspects or ["derive during research"]
        aspect_rows = "\n".join(f"| **{aspect}** | 0.0 | To be filled during research. |  |" for aspect in aspects[:8])
        aspect_bullets = "\n".join(f"- **{aspect}**" for aspect in aspects)
        query_bullets = "\n".join(f"- `{query}`" for query in spec.queries[:8])
        return "\n".join(
            [
                f"# {spec.topic}",
                "",
                f"*(Generated by Alice on {timestamp}; Hanabi-style research draft)*",
                "",
                "---",
                "",
                "## Source Intake",
                "| Source | Content Utilised | Gaps / Uncertainties |",
                "|--------|------------------|---------------------|",
                "| **TBD source 1** |  |  |",
                "| **TBD source 2** |  |  |",
                "| **TBD source 3** |  |  |",
                "",
                f"*Current target*: Gather and rank up to **{spec.source_limit}** reliable sources. Default output shape: **{spec.output_format}**.",
                "",
                "---",
                "",
                "## Clustered Domain Map",
                "| Domain | Weight (0-1) | Why it matters | Cross-domain links |",
                "|--------|--------------|----------------|--------------------|",
                aspect_rows,
                "",
                "---",
                "",
                "## Relevance Layers",
                "",
                "### Core",
                f"- **Primary topic**: {spec.topic}",
                f"- **Perspective**: {spec.perspective or 'not specified'}",
                f"- **Framing goal**: {spec.framing_goal or 'not specified'}",
                "",
                "### High Relevance",
                aspect_bullets,
                "",
                "### Supporting",
                "- Supporting domains, institutions, or historical context to be filled during research.",
                "",
                "### Peripheral",
                "- Lower-priority adjacent material that may still sharpen the framing.",
                "",
                "---",
                "",
                "## Macro Patterns",
                "1. Primary structural patterns to derive from the source set.",
                "2. Cross-source narratives that recur across reliable material.",
                "3. Tensions, contradictions, or policy/technical trade-offs.",
                "",
                "---",
                "",
                "## Micro Patterns",
                "| Pattern | Example | Explanation |",
                "|---------|---------|-------------|",
                "| TBD |  |  |",
                "| TBD |  |  |",
                "",
                "---",
                "",
                "## Definitions And Entities",
                "| Term / Entity | Definition |",
                "|---------------|------------|",
                "| TBD |  |",
                "| TBD |  |",
                "",
                "---",
                "",
                "## Relations, Procedures, And Evidence Threads",
                "- Key relations, formulas, workflows, or policy procedures that should be preserved in the final note.",
                "- Evidence should be tied back to reliable sources, not left floating as generic claims.",
                "",
                "## Query Seeds",
                query_bullets or "- none generated",
                "",
                "---",
                "",
                "## Synthesis And Framing",
                f"- Shape the final material as **{spec.output_format}**.",
                f"- Keep the perspective anchored around: **{spec.perspective or 'not specified'}**.",
                f"- Desired framing: **{spec.framing_goal or 'not specified'}**.",
                "- Preserve nuance while still making the intended angle legible.",
                "",
                "## Open Questions / Gaps",
                "- What still needs direct evidence?",
                "- Which aspects remain under-sourced?",
                "- Where does the framing need caution to avoid overclaiming?",
            ]
        )
