"""
Optional bridge helpers that let Alice reuse parts of Hanabi's local tooling.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any, Callable, Optional


HANABI_ROOT = Path(r"C:\Users\madma\OneDrive\Desktop\New Folder")


def _load_module(module_name: str, relative_path: str):
    target = HANABI_ROOT / relative_path
    if not target.exists():
        return None
    spec = importlib.util.spec_from_file_location(module_name, target)
    if spec is None or spec.loader is None:
        return None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_hanabi_function(relative_path: str, function_name: str) -> Optional[Callable[..., Any]]:
    module = _load_module(f"hanabi_{target_stem(relative_path)}", relative_path)
    if module is None:
        return None
    return getattr(module, function_name, None)


def target_stem(relative_path: str) -> str:
    return Path(relative_path).stem.replace("-", "_")


def hanabi_read_file(path: str | Path) -> str:
    target = Path(path)
    try:
        read_file = load_hanabi_function("utils/ingest.py", "read_file")
        if read_file is not None:
            return read_file(target)
    except Exception:
        pass

    suffix = target.suffix.lower()
    if suffix in {".txt", ".md"}:
        return target.read_text(encoding="utf-8")
    if suffix == ".pdf":
        import PyPDF2

        reader = PyPDF2.PdfReader(str(target))
        pages = [page.extract_text() for page in reader.pages]
        return "\n\n".join(page for page in pages if page)
    if suffix == ".docx":
        from docx import Document as DocxDocument

        doc = DocxDocument(str(target))
        paragraphs = [p.text for p in doc.paragraphs if p.text.strip()]
        return "\n\n".join(paragraphs)
    raise RuntimeError(f"Unsupported file type for Hanabi bridge: {suffix}")


def hanabi_structured_web_search(query: str, limit: int = 5) -> dict:
    structured_web_search = load_hanabi_function("utils/web_search.py", "structured_web_search")
    if structured_web_search is None:
        return {"query": query, "results": [], "citations": [], "fallback_url": "", "error": "Hanabi web search unavailable"}
    return structured_web_search(query, limit=limit)
