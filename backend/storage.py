"""Local SQLite + JSON storage for conversations, messages, and generated artifacts."""
from __future__ import annotations

import json
import re
import shutil
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from backend.config import CONVERSATIONS_JSON_DIR, DB_PATH, PREVIEWS_DIR, ensure_data_dirs


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _safe_filename(text: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "-", text).strip("-")
    return cleaned[:48] or "artifact"


class Storage:
    def __init__(self, db_path: Path = DB_PATH) -> None:
        ensure_data_dirs()
        self.db_path = db_path
        self._lock = threading.Lock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS conversations (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    model TEXT NOT NULL DEFAULT '',
                    system_prompt TEXT NOT NULL DEFAULT '',
                    pinned INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS messages (
                    id TEXT PRIMARY KEY,
                    conversation_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL DEFAULT '',
                    reasoning_content TEXT NOT NULL DEFAULT '',
                    attachments_json TEXT NOT NULL DEFAULT '[]',
                    stats_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (conversation_id) REFERENCES conversations(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS artifacts (
                    id TEXT PRIMARY KEY,
                    conversation_id TEXT NOT NULL,
                    message_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    language TEXT NOT NULL DEFAULT '',
                    content TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (conversation_id) REFERENCES conversations(id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_messages_conv ON messages(conversation_id, created_at);
                CREATE INDEX IF NOT EXISTS idx_artifacts_conv ON artifacts(conversation_id, created_at);
                """
            )

    # ---------- JSON Mirroring (human-readable local backup in data/conversations/) ----------
    def _mirror_conversation(self, conv_id: str) -> None:
        data = self.get_conversation_full(conv_id)
        if not data:
            return
        CONVERSATIONS_JSON_DIR.mkdir(parents=True, exist_ok=True)
        out_path = CONVERSATIONS_JSON_DIR / f"{conv_id}.json"
        tmp = out_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(out_path)

    def _delete_mirror(self, conv_id: str) -> None:
        p = CONVERSATIONS_JSON_DIR / f"{conv_id}.json"
        if p.exists():
            try:
                p.unlink()
            except Exception:
                pass

    # ---------- Conversations ----------
    def list_conversations(self, query: str = "") -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            if query.strip():
                like = f"%{query.strip()}%"
                rows = conn.execute(
                    """
                    SELECT DISTINCT c.*,
                        (SELECT COUNT(*) FROM messages m WHERE m.conversation_id = c.id) AS message_count,
                        (SELECT COUNT(*) FROM artifacts a WHERE a.conversation_id = c.id) AS artifact_count
                    FROM conversations c
                    LEFT JOIN messages m ON m.conversation_id = c.id
                    WHERE c.title LIKE ? OR m.content LIKE ?
                    ORDER BY c.pinned DESC, c.updated_at DESC
                    """,
                    (like, like),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT c.*,
                        (SELECT COUNT(*) FROM messages m WHERE m.conversation_id = c.id) AS message_count,
                        (SELECT COUNT(*) FROM artifacts a WHERE a.conversation_id = c.id) AS artifact_count
                    FROM conversations c
                    ORDER BY c.pinned DESC, c.updated_at DESC
                    """
                ).fetchall()
            return [dict(r) for r in rows]

    def create_conversation(
        self,
        title: str = "New Chat",
        model: str = "",
        system_prompt: str = "",
    ) -> dict[str, Any]:
        conv_id = f"conv_{uuid.uuid4().hex[:12]}"
        now = utc_now()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO conversations (id, title, model, system_prompt, pinned, created_at, updated_at)
                VALUES (?, ?, ?, ?, 0, ?, ?)
                """,
                (conv_id, title, model, system_prompt, now, now),
            )
        self._mirror_conversation(conv_id)
        return self.get_conversation_full(conv_id)  # type: ignore[return-value]

    def get_conversation_full(self, conv_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM conversations WHERE id = ?", (conv_id,)).fetchone()
            if not row:
                return None
            conv = dict(row)
            msg_rows = conn.execute(
                "SELECT * FROM messages WHERE conversation_id = ? ORDER BY rowid ASC",
                (conv_id,),
            ).fetchall()
            art_rows = conn.execute(
                "SELECT * FROM artifacts WHERE conversation_id = ? ORDER BY rowid ASC",
                (conv_id,),
            ).fetchall()

        messages = []
        for r in msg_rows:
            d = dict(r)
            try:
                d["attachments"] = json.loads(d.pop("attachments_json", "[]") or "[]")
            except Exception:
                d["attachments"] = []
            try:
                d["stats"] = json.loads(d.pop("stats_json", "{}") or "{}")
            except Exception:
                d["stats"] = {}
            messages.append(d)

        conv["messages"] = messages
        conv["artifacts"] = [dict(r) for r in art_rows]
        return conv

    def update_conversation(
        self,
        conv_id: str,
        *,
        title: str | None = None,
        model: str | None = None,
        system_prompt: str | None = None,
        pinned: bool | None = None,
    ) -> dict[str, Any] | None:
        updates = []
        params: list[Any] = []
        if title is not None:
            updates.append("title = ?")
            params.append(title)
        if model is not None:
            updates.append("model = ?")
            params.append(model)
        if system_prompt is not None:
            updates.append("system_prompt = ?")
            params.append(system_prompt)
        if pinned is not None:
            updates.append("pinned = ?")
            params.append(1 if pinned else 0)
        if not updates:
            return self.get_conversation_full(conv_id)
        updates.append("updated_at = ?")
        params.append(utc_now())
        params.append(conv_id)
        with self._lock, self._connect() as conn:
            conn.execute(f"UPDATE conversations SET {', '.join(updates)} WHERE id = ?", params)
        self._mirror_conversation(conv_id)
        return self.get_conversation_full(conv_id)

    def delete_conversation(self, conv_id: str) -> None:
        with self._lock, self._connect() as conn:
            art_ids = [
                r["id"]
                for r in conn.execute(
                    "SELECT id FROM artifacts WHERE conversation_id = ?", (conv_id,)
                ).fetchall()
            ]
            conn.execute("DELETE FROM conversations WHERE id = ?", (conv_id,))
        self._delete_mirror(conv_id)
        for aid in art_ids:
            pdir = PREVIEWS_DIR / aid
            if pdir.exists():
                shutil.rmtree(pdir, ignore_errors=True)

    # ---------- Messages ----------
    def add_message(
        self,
        conv_id: str,
        role: str,
        content: str,
        *,
        reasoning_content: str = "",
        attachments: list[dict[str, Any]] | None = None,
        stats: dict[str, Any] | None = None,
        message_id: str | None = None,
    ) -> dict[str, Any]:
        mid = message_id or f"msg_{uuid.uuid4().hex[:12]}"
        now = utc_now()
        att_json = json.dumps(attachments or [], ensure_ascii=False)
        stats_json = json.dumps(stats or {}, ensure_ascii=False)
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO messages (id, conversation_id, role, content, reasoning_content, attachments_json, stats_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (mid, conv_id, role, content, reasoning_content, att_json, stats_json, now),
            )
            conn.execute("UPDATE conversations SET updated_at = ? WHERE id = ?", (now, conv_id))
        self._mirror_conversation(conv_id)
        return {
            "id": mid,
            "conversation_id": conv_id,
            "role": role,
            "content": content,
            "reasoning_content": reasoning_content,
            "attachments": attachments or [],
            "stats": stats or {},
            "created_at": now,
        }

    def update_message(
        self,
        message_id: str,
        *,
        content: str | None = None,
        reasoning_content: str | None = None,
        stats: dict[str, Any] | None = None,
    ) -> None:
        updates = []
        params: list[Any] = []
        if content is not None:
            updates.append("content = ?")
            params.append(content)
        if reasoning_content is not None:
            updates.append("reasoning_content = ?")
            params.append(reasoning_content)
        if stats is not None:
            updates.append("stats_json = ?")
            params.append(json.dumps(stats, ensure_ascii=False))
        if not updates:
            return
        params.append(message_id)
        conv_id = None
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT conversation_id FROM messages WHERE id = ?", (message_id,)).fetchone()
            if row:
                conv_id = row["conversation_id"]
                conn.execute(f"UPDATE messages SET {', '.join(updates)} WHERE id = ?", params)
                conn.execute("UPDATE conversations SET updated_at = ? WHERE id = ?", (utc_now(), conv_id))
        if conv_id:
            self._mirror_conversation(conv_id)

    def delete_messages_from(self, conv_id: str, message_id: str) -> None:
        """Delete a message and all subsequent messages in a conversation (for edit/regenerate)."""
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT rowid FROM messages WHERE id = ? AND conversation_id = ?",
                (message_id, conv_id),
            ).fetchone()
            if not row:
                return
            rowid = row["rowid"]
            msg_ids = [
                r["id"]
                for r in conn.execute(
                    "SELECT id FROM messages WHERE conversation_id = ? AND rowid >= ?",
                    (conv_id, rowid),
                ).fetchall()
            ]
            if msg_ids:
                placeholders = ",".join("?" for _ in msg_ids)
                art_ids = [
                    r["id"]
                    for r in conn.execute(
                        f"SELECT id FROM artifacts WHERE message_id IN ({placeholders})",
                        msg_ids,
                    ).fetchall()
                ]
                conn.execute(f"DELETE FROM artifacts WHERE message_id IN ({placeholders})", msg_ids)
                conn.execute(
                    "DELETE FROM messages WHERE conversation_id = ? AND rowid >= ?",
                    (conv_id, rowid),
                )
                for aid in art_ids:
                    shutil.rmtree(PREVIEWS_DIR / aid, ignore_errors=True)
            conn.execute("UPDATE conversations SET updated_at = ? WHERE id = ?", (utc_now(), conv_id))
        self._mirror_conversation(conv_id)

    # ---------- Artifacts ----------
    def save_artifact(
        self,
        conv_id: str,
        message_id: str,
        *,
        title: str,
        kind: str,
        language: str,
        content: str,
        artifact_id: str | None = None,
    ) -> dict[str, Any]:
        aid = artifact_id or f"art_{uuid.uuid4().hex[:10]}"
        now = utc_now()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO artifacts (id, conversation_id, message_id, title, kind, language, content, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (aid, conv_id, message_id, title, kind, language, content, now),
            )
            conn.execute("UPDATE conversations SET updated_at = ? WHERE id = ?", (now, conv_id))
        self._write_preview_file(aid, title=title, kind=kind, language=language, content=content)
        self._mirror_conversation(conv_id)
        return {
            "id": aid,
            "conversation_id": conv_id,
            "message_id": message_id,
            "title": title,
            "kind": kind,
            "language": language,
            "content": content,
            "created_at": now,
        }

    def get_artifact(self, artifact_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM artifacts WHERE id = ?", (artifact_id,)).fetchone()
            return dict(row) if row else None

    def _write_preview_file(
        self,
        artifact_id: str,
        *,
        title: str,
        kind: str,
        language: str,
        content: str,
    ) -> Path:
        pdir = PREVIEWS_DIR / artifact_id
        pdir.mkdir(parents=True, exist_ok=True)
        html = build_preview_html(title=title, kind=kind, language=language, content=content)
        out = pdir / "index.html"
        out.write_text(html, encoding="utf-8")
        # Also write raw source alongside for easy export/inspection
        ext = {
            "html": "html",
            "svg": "svg",
            "mermaid": "mmd",
            "markdown": "md",
            "react": "jsx",
            "css": "css",
            "javascript": "js",
            "python": "py",
        }.get(kind, language or "txt")
        (pdir / f"{_safe_filename(title)}.{ext}").write_text(content, encoding="utf-8")
        return out


# Console bridge injected into rendered HTML previews so console.log/error show up in the preview panel.
_CONSOLE_BRIDGE = """<script>
(function(){
  const send = (level, args) => {
    try {
      const msg = Array.from(args).map(a => {
        if (typeof a === 'string') return a;
        try { return JSON.stringify(a); } catch { return String(a); }
      }).join(' ');
      window.parent.postMessage({ type: 'basalt-preview-console', level, msg }, '*');
    } catch {}
  };
  ['log','info','warn','error'].forEach(fn => {
    const orig = console[fn];
    console[fn] = function(...a){ send(fn, a); return orig.apply(console, a); };
  });
  window.addEventListener('error', e => send('error', [e.message + (e.lineno ? ' (line ' + e.lineno + ')' : '')]));
  window.addEventListener('unhandledrejection', e => send('error', ['Unhandled Promise Rejection: ' + (e.reason && e.reason.message ? e.reason.message : String(e.reason))]));
})();
</script>"""


def build_preview_html(*, title: str, kind: str, language: str, content: str) -> str:
    """Wrap any generated artifact into a clean, renderable HTML page served from local HTTP."""
    esc_title = title.replace("<", "&lt;").replace(">", "&gt;")

    if kind == "html":
        trimmed = content.strip()
        if re.search(r"<html[\s>]|<!doctype\s+html", trimmed, re.IGNORECASE):
            if re.search(r"<head[\s>]", trimmed, re.IGNORECASE):
                return re.sub(r"(<head[^>]*>)", r"\1\n" + _CONSOLE_BRIDGE, trimmed, count=1, flags=re.IGNORECASE)
            return _CONSOLE_BRIDGE + "\n" + trimmed
        return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>{esc_title}</title>
{_CONSOLE_BRIDGE}
<style>
  html, body {{ margin: 0; padding: 16px; font-family: system-ui, -apple-system, 'Segoe UI', sans-serif; background: #0f1117; color: #e6e8ef; }}
</style>
</head>
<body>
{content}
</body>
</html>"""

    if kind == "svg":
        return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<title>{esc_title}</title>
{_CONSOLE_BRIDGE}
<style>
  html, body {{
    margin: 0; width: 100%; height: 100vh; display: flex; align-items: center; justify-content: center;
    background-color: #12141a;
    background-image: linear-gradient(45deg, #191c24 25%, transparent 25%),
      linear-gradient(-45deg, #191c24 25%, transparent 25%),
      linear-gradient(45deg, transparent 75%, #191c24 75%),
      linear-gradient(-45deg, transparent 75%, #191c24 75%);
    background-size: 20px 20px;
    background-position: 0 0, 0 10px, 10px -10px, -10px 0px;
    overflow: auto; padding: 24px; box-sizing: border-box;
  }}
  svg {{ max-width: 100%; max-height: 92vh; height: auto; filter: drop-shadow(0 8px 24px rgba(0,0,0,0.45)); }}
</style>
</head>
<body>
{content}
</body>
</html>"""

    if kind == "mermaid":
        safe_code = content.replace("</script>", "<\\/script>")
        return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<title>{esc_title}</title>
{_CONSOLE_BRIDGE}
<script src="/vendor/mermaid.min.js"></script>
<style>
  html, body {{ margin: 0; min-height: 100vh; background: #101218; color: #e6e8ef; display: flex; align-items: center; justify-content: center; padding: 24px; box-sizing: border-box; font-family: system-ui, sans-serif; }}
  .mermaid {{ width: 100%; display: flex; justify-content: center; }}
  pre.err {{ color: #ff7b72; background: #1c1215; border: 1px solid #5a232a; padding: 16px; border-radius: 10px; max-width: 90%; overflow: auto; }}
</style>
</head>
<body>
<div class="mermaid" id="diagram"></div>
<script>
  const src = {json.dumps(safe_code)};
  try {{
    mermaid.initialize({{ startOnLoad: false, theme: 'dark', securityLevel: 'loose' }});
    mermaid.render('m_' + Date.now(), src).then(res => {{
      document.getElementById('diagram').innerHTML = res.svg;
    }}).catch(err => {{
      document.getElementById('diagram').innerHTML = '<pre class="err">' + String(err) + '</pre>';
      console.error(err);
    }});
  }} catch (err) {{
    document.getElementById('diagram').innerHTML = '<pre class="err">' + String(err) + '</pre>';
    console.error(err);
  }}
</script>
</body>
</html>"""

    if kind == "markdown":
        return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<title>{esc_title}</title>
{_CONSOLE_BRIDGE}
<link rel="stylesheet" href="/vendor/github-dark.min.css" />
<script src="/vendor/marked.min.js"></script>
<script src="/vendor/highlight.min.js"></script>
<style>
  body {{ margin: 0; padding: 32px 40px; max-width: 860px; margin-inline: auto; background: #101218; color: #e4e7ef; font-family: system-ui, -apple-system, 'Segoe UI', sans-serif; line-height: 1.7; }}
  h1, h2, h3 {{ color: #f6f7fb; border-bottom: 1px solid #252936; padding-bottom: 6px; }}
  pre {{ background: #161922; padding: 14px; border-radius: 10px; overflow-x: auto; border: 1px solid #262b38; }}
  code {{ font-family: 'Cascadia Code', Consolas, monospace; font-size: 0.9em; }}
  blockquote {{ border-left: 3px solid #6c8cff; margin-left: 0; padding-left: 16px; color: #aeb6cc; }}
  table {{ border-collapse: collapse; width: 100%; margin: 16px 0; }}
  th, td {{ border: 1px solid #2a3040; padding: 8px 12px; text-align: left; }}
  th {{ background: #181c26; }}
</style>
</head>
<body>
<article id="doc"></article>
<script>
  const md = {json.dumps(content)};
  marked.setOptions({{ breaks: true, gfm: true }});
  document.getElementById('doc').innerHTML = marked.parse(md);
  document.querySelectorAll('pre code').forEach(el => hljs.highlightElement(el));
</script>
</body>
</html>"""

    if kind == "react":
        # Lightweight self-contained JSX/React preview using Babel standalone + React UMD if online,
        # with clear fallback message if offline.
        return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>{esc_title}</title>
{_CONSOLE_BRIDGE}
<script crossorigin src="https://unpkg.com/react@18/umd/react.development.js"></script>
<script crossorigin src="https://unpkg.com/react-dom@18/umd/react-dom.development.js"></script>
<script src="https://unpkg.com/@babel/standalone/babel.min.js"></script>
<script src="https://cdn.tailwindcss.com"></script>
<style>
  html, body {{ margin: 0; min-height: 100vh; background: #0f1117; color: #e6e8ef; font-family: system-ui, sans-serif; }}
</style>
</head>
<body>
<div id="root"></div>
<script type="text/babel">
const {{ useState, useEffect, useRef, useMemo, useCallback }} = React;
{re.sub(r'^import\s+.*?;?\s*$', '', content, flags=re.MULTILINE).replace('export default ', 'const __DefaultExport__ = ')}
const __RootComp__ = typeof __DefaultExport__ !== 'undefined' ? __DefaultExport__ : (typeof App !== 'undefined' ? App : null);
if (__RootComp__) {{
  ReactDOM.createRoot(document.getElementById('root')).render(React.createElement(__RootComp__));
}} else {{
  document.getElementById('root').innerHTML = '<pre style="padding:20px;color:#ffb86c">Export a default React component or define App() to render.</pre>';
}}
</script>
</body>
</html>"""

    # Default: styled code viewer
    escaped = content.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    lang_cls = f"language-{language}" if language else ""
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<title>{esc_title}</title>
<link rel="stylesheet" href="/vendor/github-dark.min.css" />
<script src="/vendor/highlight.min.js"></script>
<style>
  html, body {{ margin: 0; background: #0d1117; color: #e6edf3; font-family: 'Cascadia Code', Consolas, monospace; }}
  pre {{ margin: 0; padding: 20px; font-size: 13px; line-height: 1.55; overflow: auto; }}
</style>
</head>
<body>
<pre><code class="{lang_cls}">{escaped}</code></pre>
<script>hljs.highlightAll();</script>
</body>
</html>"""
