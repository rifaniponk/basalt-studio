"""Extract and classify renderable artifacts from assistant markdown responses."""
from __future__ import annotations

import re
from typing import Any

# Fenced code blocks: ```lang\n...\n```
_FENCE_RE = re.compile(r"```([a-zA-Z0-9_+-]*)[ \t]*(?:[^\n]*)\r?\n(.*?)```", re.DOTALL)

# Optional Claude-style <artifact title="..." type="...">...</artifact>
_TAG_RE = re.compile(
    r'<artifact\b([^>]*)>(.*?)</artifact>',
    re.DOTALL | re.IGNORECASE,
)

PREVIEWABLE_LANGS = {
    "html": "html",
    "htm": "html",
    "svg": "svg",
    "mermaid": "mermaid",
    "mmd": "mermaid",
    "jsx": "react",
    "tsx": "react",
    "react": "react",
}


def _infer_title(kind: str, code: str, idx: int) -> str:
    if kind == "html":
        m = re.search(r"<title[^>]*>(.*?)</title>", code, re.IGNORECASE | re.DOTALL)
        if m and m.group(1).strip():
            return m.group(1).strip()[:64]
        m = re.search(r"<h1[^>]*>(.*?)</h1>", code, re.IGNORECASE | re.DOTALL)
        if m:
            txt = re.sub(r"<[^>]+>", "", m.group(1)).strip()
            if txt:
                return txt[:64]
        return f"Web App Preview #{idx}"
    if kind == "svg":
        m = re.search(r"<title[^>]*>(.*?)</title>", code, re.IGNORECASE | re.DOTALL)
        if m and m.group(1).strip():
            return m.group(1).strip()[:64]
        return f"SVG Graphic #{idx}"
    if kind == "mermaid":
        first = next((ln.strip() for ln in code.splitlines() if ln.strip() and not ln.strip().startswith("%%")), "")
        if first.startswith(("flowchart", "graph")):
            return f"Flowchart #{idx}"
        if first.startswith("sequenceDiagram"):
            return f"Sequence Diagram #{idx}"
        if first.startswith("erDiagram"):
            return f"ER Diagram #{idx}"
        if first.startswith("stateDiagram"):
            return f"State Diagram #{idx}"
        return f"Mermaid Diagram #{idx}"
    if kind == "react":
        m = re.search(r"(?:export\s+default\s+)?function\s+([A-Z][A-Za-z0-9_]*)", code)
        if m:
            return f"{m.group(1)} (React)"
        return f"React Component #{idx}"
    if kind == "markdown":
        m = re.search(r"^#\s+(.+)$", code, re.MULTILINE)
        if m:
            return m.group(1).strip()[:64]
        return f"Document #{idx}"
    return f"Artifact #{idx}"


def extract_artifacts(markdown_text: str) -> list[dict[str, Any]]:
    """Return auto-detected previewable artifacts from an assistant message."""
    artifacts: list[dict[str, Any]] = []
    seen_hashes: set[int] = set()

    # 1. Explicit <artifact ...> tags
    for m in _TAG_RE.finditer(markdown_text):
        attrs = m.group(1)
        body = m.group(2).strip()
        if not body:
            continue
        title_m = re.search(r'title=["\']([^"\']+)["\']', attrs, re.IGNORECASE)
        type_m = re.search(r'type=["\']([^"\']+)["\']', attrs, re.IGNORECASE)
        raw_type = (type_m.group(1).lower() if type_m else "html").strip()
        kind = PREVIEWABLE_LANGS.get(raw_type, "html" if "html" in raw_type else "svg" if "svg" in raw_type else "mermaid" if "mermaid" in raw_type else "markdown" if "markdown" in raw_type else "code")
        h = hash((kind, body))
        if h in seen_hashes:
            continue
        seen_hashes.add(h)
        title = title_m.group(1).strip() if title_m else _infer_title(kind, body, len(artifacts) + 1)
        artifacts.append({
            "title": title,
            "kind": kind,
            "language": raw_type or kind,
            "content": body,
        })

    # 2. Fenced code blocks for previewable formats
    for m in _FENCE_RE.finditer(markdown_text):
        lang = (m.group(1) or "").strip().lower()
        body = m.group(2).strip()
        if not body:
            continue

        kind = PREVIEWABLE_LANGS.get(lang)
        # Also detect raw HTML or SVG inside unlabeled/xml blocks
        if kind is None and lang in ("", "xml"):
            if re.search(r"<!doctype\s+html|<html[\s>]", body, re.IGNORECASE):
                kind = "html"
            elif body.lstrip().startswith("<svg"):
                kind = "svg"
        if kind is None:
            continue

        # Skip tiny snippet fragments for html unless it actually looks renderable
        if kind == "html" and len(body) < 40 and "<" not in body:
            continue

        h = hash((kind, body))
        if h in seen_hashes:
            continue
        seen_hashes.add(h)
        title = _infer_title(kind, body, len(artifacts) + 1)
        artifacts.append({
            "title": title,
            "kind": kind,
            "language": lang or kind,
            "content": body,
        })

    return artifacts
