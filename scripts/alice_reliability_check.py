from __future__ import annotations

import json
from pathlib import Path

from kaiserin_agent.productivity import ProductivityManager
from kaiserin_agent.research_workflow import ResearchWorkflowManager


ROOT = Path(__file__).resolve().parents[1]
RESEARCH_ROOT = ROOT / "kaiserin_agent" / "data" / "research"


def run_research_check() -> dict:
    command = (
        "research percy weasleys stance on the matter of voldemorts return "
        "based on harrys verdict and make it into structured content while "
        "looking for loyalty, denial, ministry influence and store it into "
        "percy-brief-live"
    )
    spec = ResearchWorkflowManager.parse(command)
    written = ResearchWorkflowManager.initialize_workspace(spec)
    steps = ResearchWorkflowManager.build_execution_steps(spec)
    return {
        "command": command,
        "topic": spec.topic,
        "workspace": spec.workspace_path,
        "tags": spec.context_tags,
        "query_count": len(spec.queries),
        "first_queries": spec.queries[:5],
        "step_count": len(steps),
        "first_steps": steps[:8],
        "files_written": [str(path) for path in written],
    }


def run_local_ingestion_check() -> dict:
    command = (
        "research percy weasleys stance on the matter of voldemorts return "
        "based on harrys verdict and make it into structured content while "
        "looking for loyalty, denial, ministry influence and store it into "
        "percy-brief-live"
    )
    spec = ResearchWorkflowManager.parse(command)
    ResearchWorkflowManager.initialize_workspace(spec)
    sample = Path(spec.workspace_path) / "articles" / "_local_source.txt"
    sample.write_text(
        (
            "Percy Weasley initially sides with the Ministry and treats Harry's "
            "account of Voldemort's return with denial shaped by institutional "
            "loyalty. His stance softens later as the Ministry position becomes "
            "indefensible and family loyalty reasserts itself."
        ),
        encoding="utf-8",
    )
    digest = ResearchWorkflowManager.ingest_article(
        spec,
        sample.resolve().as_uri(),
        "Local Percy Source",
        sample.read_text(encoding="utf-8"),
        source_type="local document",
    )
    synthesis = ResearchWorkflowManager.synthesize_workspace(spec)
    return {
        "workspace": spec.workspace_path,
        "digest": str(digest),
        "synthesis": str(synthesis),
        "source_queue_exists": (Path(spec.workspace_path) / "source_queue.md").exists(),
    }


def run_productivity_check() -> dict:
    productivity = ProductivityManager()
    todo_key = productivity.create_todo_list("alice-reliability-check")
    todo = productivity.add_todo("verify local research ingestion", todo_key)
    reminder = productivity.add_reminder("remind me to inspect alice reliability in 15 minutes")
    text_file = productivity.create_text_file(
        "alice-reliability-scratch",
        "Alice reliability check scratch file.",
    )
    md_note = productivity.create_text_file(
        "alice-reliability-note",
        "# Alice Reliability Note\n\nThis note was created by the local reliability check.\n",
        extension=".md",
    )
    return {
        "todo_list": todo_key,
        "todo_count": len(productivity.list_todos(todo_key)),
        "todo_item_id": todo["item"]["id"],
        "reminder_created": bool(reminder),
        "active_reminders": len(productivity.list_reminders()),
        "text_file": str(text_file),
        "markdown_note": str(md_note),
    }


def inspect_workspace(name: str) -> dict:
    path = RESEARCH_ROOT / name
    files = []
    if path.exists():
        for child in sorted(path.rglob("*")):
            files.append(
                {
                    "path": str(child),
                    "is_dir": child.is_dir(),
                    "size": child.stat().st_size if child.is_file() else None,
                }
            )
    return {"workspace": str(path), "exists": path.exists(), "files": files}


def main() -> None:
    checks = {
        "research": run_research_check(),
        "research_local_ingestion": run_local_ingestion_check(),
        "productivity": run_productivity_check(),
        "existing_percy_workspace": inspect_workspace("percy-brief-v3"),
        "live_percy_workspace": inspect_workspace("percy-brief-live"),
    }
    print(json.dumps(checks, indent=2))


if __name__ == "__main__":
    main()
